"""HTTP layer: JSON API + the single static page."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol

import docker.errors
import requests
from fastapi import Depends, FastAPI, Header, Path as PathParam, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .autostop import AutoStopStore
from .config import Settings, SettingsError
from .controller import Controller
from .docker_client import ContainerInfo, ContainerRef, NapdockError, is_running
from .links import build_links
from .settings_store import SettingsStore
from .storage import Storage

log = logging.getLogger(__name__)

CSRF_HEADER = "X-Napdock"
EMBLEM_NAME = "napdock-emblem.png"
INDEX_HTML = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8").replace("__VERSION__", __version__)
CONTAINER_REF = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"  # container id or name
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


class Backend(Protocol):
    """What the API needs from DockerService (lets tests use a fake)."""

    def list_containers(self) -> list[ContainerInfo]: ...
    def resolve(self, ref: str) -> ContainerRef: ...
    def start(self, ref: str) -> ContainerRef: ...
    def stop(self, ref: str, timeout: int) -> ContainerRef: ...
    def remove(self, ref: str, confirm_name: str) -> ContainerRef: ...


def find_emblem() -> Path | None:
    """The page logo / favicon: assets/napdock-emblem.png (copied into the image at build time)."""
    here = Path(__file__).parent
    for candidate in (here / "static" / EMBLEM_NAME, here.parent / "assets" / EMBLEM_NAME):  # image, source checkout
        if candidate.is_file():
            return candidate
    return None


# --- pure helpers (unit-tested) ---------------------------------------------------
def check_csrf_header(value: str | None) -> bool:
    """State-changing requests must carry `X-Napdock: 1` (cross-site forms cannot set it)."""
    return value == "1"


def ui_for_state(state: str) -> dict[str, str]:
    """Docker state -> what the page shows. Two states only: running is UP, all else DOWN."""
    if is_running(state):
        return {"status": "UP", "colour": "green", "button": "Stop", "action": "stop"}
    return {"status": "DOWN", "colour": "red", "button": "Start", "action": "start"}


_DIGITS = re.compile(r"(\d+)")


def natural_key(name: str) -> list[object]:
    """Alphanumeric ordering that is case-insensitive and numeric-aware: web2 < web10."""
    return [int(part) if part.isdigit() else part for part in _DIGITS.split(name.lower())]


def display_order(containers: list[ContainerInfo]) -> list[ContainerInfo]:
    """Running containers first, then the others; each group in alphanumeric order of the name."""
    return sorted(containers, key=lambda c: (not c.running, natural_key(c.name), c.name))


def serialize(c: ContainerInfo, measures: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "name": c.name,
        "image": c.image,
        "state": c.state,
        "running": c.running,
        "is_self": c.is_self,
        "autostop": c.policy.autostop,
        "protected": c.policy.protect,
        "ui": ui_for_state(c.state),  # extra field: keeps all UP/DOWN logic server-side
        # extra field: "Open" links for running containers, Napdock itself included
        # ({host} is filled in by the browser)
        "links": build_links(c.ports, c.labels) if c.running else [],
        # extra field: last measured CPU / memory / I/O, or null when Napdock has no measurement for it
        "measures": (measures or {}).get(c.id),
    }


def require_csrf(x_napdock: str | None = Header(default=None)) -> None:
    if not check_csrf_header(x_napdock):
        raise NapdockError(403, f"Missing or invalid {CSRF_HEADER} header.")


# --- app ------------------------------------------------------------------------
def create_app(
    settings: Settings,
    service: Backend,
    storage: Storage,
    controller: Controller | None = None,
    store: SettingsStore | None = None,
    autostop: AutoStopStore | None = None,
) -> FastAPI:
    store = store or SettingsStore(settings, storage)
    autostop = autostop or AutoStopStore(storage)
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if controller is not None:
            await controller.start()
        try:
            yield
        finally:
            if controller is not None:
                await controller.stop()
            close = getattr(service, "close", None)
            if close:
                await asyncio.to_thread(close)
            storage.close()

    app = FastAPI(title="Napdock", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        return response

    # -- errors: always {"error": "..."} -------------------------------------------
    def error(status: int, message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    @app.exception_handler(NapdockError)
    async def _napdock_error(_: Request, exc: NapdockError) -> JSONResponse:
        return error(exc.status, exc.message)

    @app.exception_handler(docker.errors.APIError)
    async def _docker_api_error(_: Request, exc: docker.errors.APIError) -> JSONResponse:
        status = exc.status_code if exc.status_code and 400 <= exc.status_code < 500 else 502
        return error(status, exc.explanation or str(exc))

    @app.exception_handler(docker.errors.DockerException)
    async def _docker_error(_: Request, exc: docker.errors.DockerException) -> JSONResponse:
        return error(503, f"Cannot talk to Docker: {exc}")

    @app.exception_handler(requests.exceptions.RequestException)
    async def _requests_error(_: Request, exc: requests.exceptions.RequestException) -> JSONResponse:
        return error(503, f"Cannot talk to Docker: {exc}")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error(exc.status_code, str(exc.detail))

    @app.exception_handler(SettingsError)
    async def _settings_error(_: Request, exc: SettingsError) -> JSONResponse:
        return error(422, str(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error(422, "Invalid container id or name.")

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", exc_info=exc)
        return error(500, "Internal error.")

    # -- routes ---------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return INDEX_HTML

    @app.get("/napdock-emblem.png")
    async def emblem() -> FileResponse:
        path = find_emblem()
        if path is None:
            raise NapdockError(404, "assets/napdock-emblem.png was not found.")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/containers")
    async def list_containers() -> list[dict[str, Any]]:
        containers = await asyncio.to_thread(service.list_containers)
        snapshot = controller.measures_snapshot() if controller is not None else {}
        return [serialize(c, snapshot) for c in display_order(containers)]

    def perform(action: str, ref: str, confirm_name: str = "") -> ContainerRef:
        """Blocking: runs in a worker thread."""
        try:
            if action == "start":
                target = service.start(ref)
            elif action == "stop":
                target = service.stop(ref, timeout=0)  # manual stop: immediate
            else:
                target = service.remove(ref, confirm_name)
        except Exception as exc:
            _audit(storage, ref, ref, action, False, str(exc))
            raise
        _audit(storage, target.id, target.name, action, True, None)
        if controller is not None:
            if action == "start":
                controller.note_start(target.id, "ui")
            elif action == "delete":
                controller.forget(target.id)
        return target

    @app.post("/api/containers/{ref}/start", dependencies=[Depends(require_csrf)])
    async def start_container(ref: str = PathParam(pattern=CONTAINER_REF)) -> dict[str, Any]:
        target = await asyncio.to_thread(perform, "start", ref)
        return {"ok": True, "action": "start", "id": target.id, "name": target.name}

    @app.post("/api/containers/{ref}/stop", dependencies=[Depends(require_csrf)])
    async def stop_container(ref: str = PathParam(pattern=CONTAINER_REF)) -> dict[str, Any]:
        target = await asyncio.to_thread(perform, "stop", ref)
        return {"ok": True, "action": "stop", "id": target.id, "name": target.name}

    @app.post("/api/containers/{ref}/delete", dependencies=[Depends(require_csrf)])
    async def delete_container(request: Request, ref: str = PathParam(pattern=CONTAINER_REF)) -> dict[str, Any]:
        body = await read_json(request)
        confirm = body.get("confirm_name") if isinstance(body, dict) else None
        if not isinstance(confirm, str) or not confirm:
            raise NapdockError(400, "confirm_name (the container name) is required.")
        target = await asyncio.to_thread(perform, "delete", ref, confirm)
        return {"ok": True, "action": "delete", "id": target.id, "name": target.name}

    def set_autostop(ref: str, enabled: bool) -> ContainerRef:
        """Blocking: runs in a worker thread."""
        target = service.resolve(ref)
        if target.is_self:
            raise NapdockError(409, "Napdock does not monitor its own container.")
        if enabled and target.protected:
            raise NapdockError(409, "This container is protected (label napdock.protect=true), so it is never stopped automatically.")
        autostop.set(target.key, target.name, enabled)
        return target

    @app.post("/api/containers/{ref}/autostop", dependencies=[Depends(require_csrf)])
    async def autostop_container(request: Request, ref: str = PathParam(pattern=CONTAINER_REF)) -> dict[str, Any]:
        body = await read_json(request)
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            raise NapdockError(400, 'Expected a JSON body like {"enabled": true}.')
        target = await asyncio.to_thread(set_autostop, ref, enabled)
        return {"ok": True, "action": "autostop", "id": target.id, "name": target.name, "enabled": enabled}

    # -- settings ---------------------------------------------------------------
    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return store.describe()

    @app.post("/api/settings", dependencies=[Depends(require_csrf)])
    async def save_settings(request: Request) -> dict[str, Any]:
        body = await read_json(request)
        values = body.get("values") if isinstance(body, dict) else None
        if not isinstance(values, dict) or not values:
            raise NapdockError(400, 'Expected a JSON body like {"values": {"dry_run": false}}.')
        await asyncio.to_thread(store.update, values)
        return store.describe()

    @app.post("/api/settings/reset", dependencies=[Depends(require_csrf)])
    async def reset_settings() -> dict[str, Any]:
        await asyncio.to_thread(store.reset)
        return store.describe()

    return app


async def read_json(request: Request, limit: int = 16_384) -> Any:
    raw = await request.body()
    if len(raw) > limit:
        raise NapdockError(413, "Request body too large.")
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise NapdockError(400, "Invalid JSON body.") from None


def _audit(storage: Storage, cid: str, name: str, action: str, ok: bool, err: str | None) -> None:
    try:
        storage.log_action(cid, name, action, "ui", f"manual {action} from the web UI", ok=ok, error=err)
    except Exception:  # an audit failure must never block the user's action
        log.exception("audit log write failed")

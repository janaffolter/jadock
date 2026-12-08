"""Thin, synchronous wrapper around the official docker SDK (raw docker.sock)."""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import docker

from .autostop import AutoStopStore, autostop_key
from .config import LABEL_PROTECT, ContainerPolicy, PolicyDefaults, Settings, parse_bool, parse_policy
from .learning import container_key
from .links import PortMapping, parse_ports

log = logging.getLogger(__name__)

_HEX = re.compile(r"[0-9a-f]+")


class NapdockError(Exception):
    """An error we want to report to the client with a specific HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def is_running(state: str) -> bool:
    """Two states only: 'running' is UP, everything else is DOWN."""
    return state == "running"


@dataclass(frozen=True)
class ContainerRef:
    id: str
    name: str
    is_self: bool
    key: str = ""  # identity of the Auto-stop switch (see autostop_key)
    protected: bool = False  # label napdock.protect=true


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    name: str
    image: str
    state: str
    labels: Mapping[str, str]
    is_self: bool
    policy: ContainerPolicy
    ports: tuple[PortMapping, ...] = ()

    @property
    def running(self) -> bool:
        return is_running(self.state)

    @property
    def key(self) -> str:
        return container_key(self.labels, self.name, self.image)

    @property
    def autostop_key(self) -> str:
        return autostop_key(self.labels, self.name)


def make_client(settings: Settings) -> docker.DockerClient:
    return docker.DockerClient(base_url=settings.docker_host, timeout=settings.docker_timeout_s, max_pool_size=20)


def _pick_name(names: list[str] | None, fallback: str) -> str:
    # Names look like "/web"; legacy links add "/other/alias" entries, so prefer single-slash names.
    for n in names or []:
        if n.count("/") == 1:
            return n.lstrip("/")
    return (names[0].lstrip("/") if names else fallback)


def _short_image(image: str) -> str:
    return image[:19] if image.startswith("sha256:") else image


class DockerService:
    """All Docker access lives here. Methods block: call them from a worker thread."""

    def __init__(
        self,
        client_factory: Callable[[], docker.DockerClient],
        self_id: str | None,
        defaults_provider: Callable[[], PolicyDefaults] | None = None,
        autostop: AutoStopStore | None = None,
    ) -> None:
        self._autostop = autostop or AutoStopStore()
        self._factory = client_factory
        self._defaults = defaults_provider or PolicyDefaults
        self._client: docker.DockerClient | None = None
        self._client_lock = threading.Lock()
        self._self_id = (self_id or "").strip().lower() or None
        self._events: Any = None
        self._events_lock = threading.Lock()

    @property
    def client(self) -> docker.DockerClient:
        # Created lazily so Napdock starts (and shows an error banner) even if Docker is down.
        with self._client_lock:
            if self._client is None:
                self._client = self._factory()
            return self._client

    # -- identity ----------------------------------------------------------
    def is_self(self, container_id: str, name: str) -> bool:
        """True if this container is the one Napdock runs in (HOSTNAME = short container id)."""
        sid = self._self_id
        if not sid:
            return False
        if len(sid) >= 12 and _HEX.fullmatch(sid) and container_id.lower().startswith(sid):
            return True
        return name.lower() == sid

    # -- queries -----------------------------------------------------------
    def list_containers(self) -> list[ContainerInfo]:
        raw = self.client.api.containers(all=True)
        defaults = self._defaults()  # editable on the settings page
        infos = []
        for item in raw:
            cid = item["Id"]
            name = _pick_name(item.get("Names"), cid[:12])
            labels = item.get("Labels") or {}
            infos.append(
                ContainerInfo(
                    id=cid,
                    name=name,
                    image=_short_image(item.get("Image") or ""),
                    state=str(item.get("State") or "unknown").lower(),
                    labels=labels,
                    is_self=self.is_self(cid, name),
                    policy=parse_policy(labels, defaults, self._autostop.is_enabled(autostop_key(labels, name))),
                    ports=parse_ports(item.get("Ports")),
                )
            )
        return sorted(infos, key=lambda c: (c.name.lower(), c.name))

    def resolve(self, ref: str) -> ContainerRef:
        data = self.client.api.inspect_container(ref)
        cid = data["Id"]
        name = str(data.get("Name", "")).lstrip("/") or cid[:12]
        labels = (data.get("Config") or {}).get("Labels") or {}
        return ContainerRef(
            cid, name, self.is_self(cid, name), autostop_key(labels, name), parse_bool(labels.get(LABEL_PROTECT))
        )

    def stats(self, container_id: str) -> dict[str, Any]:
        """One stats sample (stream=False). Docker fills precpu_stats with a previous reading."""
        return self.client.api.stats(container_id, stream=False)

    # -- actions -----------------------------------------------------------
    def start(self, ref: str) -> ContainerRef:
        target = self.resolve(ref)
        self.client.api.start(target.id)
        return target

    def stop(self, ref: str, timeout: int) -> ContainerRef:
        target = self.resolve(ref)
        if target.is_self:
            raise NapdockError(409, "Napdock cannot stop its own container.")
        self.client.api.stop(target.id, timeout=timeout)
        return target

    def remove(self, ref: str, confirm_name: str) -> ContainerRef:
        """Delete a container. The caller must repeat the container's exact name as confirmation.

        Never forces: a running container must be stopped first (Docker refuses and says so).
        Volumes are kept.
        """
        target = self.resolve(ref)
        if target.is_self:
            raise NapdockError(409, "Napdock cannot delete its own container.")
        if confirm_name != target.name:
            raise NapdockError(400, "The confirmation text does not match the container name.")
        self.client.api.remove_container(target.id, v=False, force=False)
        return target

    # -- events ------------------------------------------------------------
    def watch_start_events(self, callback: Callable[[str], None], stop: threading.Event) -> None:
        """Blocking loop (run in a thread): call callback(container_id) on every start event."""
        while not stop.is_set():
            try:
                stream = self.client.events(decode=True, filters={"type": "container", "event": "start"})
                with self._events_lock:
                    self._events = stream
                for event in stream:
                    if stop.is_set():
                        break
                    cid = event.get("id") or (event.get("Actor") or {}).get("ID")
                    if cid:
                        callback(cid)
            except Exception as exc:  # daemon restarted, socket closed on shutdown, ...
                if stop.is_set():
                    break
                log.warning("docker event stream failed; retrying in 5s", extra={"error": str(exc)})
            finally:
                self.stop_watching()
            stop.wait(5.0)

    def stop_watching(self) -> None:
        with self._events_lock:
            stream, self._events = self._events, None
        if stream is not None:
            try:
                stream.close()
            except Exception:  # already closed
                pass

    def close(self) -> None:
        self.stop_watching()
        if self._client is not None:
            self._client.close()

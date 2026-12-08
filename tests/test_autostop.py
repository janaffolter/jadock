"""The Auto-stop checkbox: identity, persistence, API, and its effect on what is monitored."""
import pytest

from napdock.autostop import AutoStopStore, autostop_key
from napdock.config import parse_policy
from napdock.docker_client import DockerService, NapdockError
from napdock.storage import MIGRATIONS, Storage

H = {"X-Napdock": "1"}
COMPOSE = {"com.docker.compose.project": "shop", "com.docker.compose.service": "web"}


# --- identity: must survive recreating the container ---------------------------------------------
def test_key_is_compose_service_or_name():
    assert autostop_key(COMPOSE, "shop-web-1") == "compose:shop/web"
    assert autostop_key(COMPOSE, "shop-web-2") == "compose:shop/web"  # replicas share the switch
    assert autostop_key({}, "myapp") == "name:myapp"
    assert autostop_key({"com.docker.compose.project": "shop"}, "myapp") == "name:myapp"


# --- store ----------------------------------------------------------------------------------------------
def test_store_persists_across_restarts(tmp_path):
    path = tmp_path / "j.db"
    store = AutoStopStore(Storage(path))
    assert not store.is_enabled("name:web")
    store.set("name:web", "web", True)
    assert store.is_enabled("name:web")
    assert AutoStopStore(Storage(path)).is_enabled("name:web")  # "restart"
    store.set("name:web", "web", False)
    assert not AutoStopStore(Storage(path)).is_enabled("name:web")


def test_label_no_longer_enables_anything():
    # the old label is ignored: only the checkbox switches monitoring on
    assert parse_policy({"napdock.autostop": "true"}).autostop is False
    assert parse_policy({}, autostop=True).autostop is True


def test_migration_from_v2_adds_the_table_and_keeps_data(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    for v in (1, 2):
        c.executescript(MIGRATIONS[v]); c.execute("INSERT INTO schema_version VALUES (?)", (v,))
    c.execute("INSERT INTO audit_log (ts, container_id, container_name, action, source, reason) VALUES (1,'c','web','delete','ui','kept')")
    c.commit(); c.close()
    s = Storage(path)
    assert s.schema_version() == 3 and s.recent_actions()[0]["reason"] == "kept"
    s.set_autostop("name:web", "web", True)
    assert s.load_autostop() == {"name:web": "web"}


# --- DockerService applies the switch ---------------------------------------------------------------------------
class Api:
    def containers(self, all):
        return [
            {"Id": "a" * 64, "Names": ["/web"], "Image": "nginx", "State": "running", "Labels": {}},
            {"Id": "b" * 64, "Names": ["/shop-web-1"], "Image": "nginx", "State": "running", "Labels": COMPOSE},
            {"Id": "c" * 64, "Names": ["/db"], "Image": "pg", "State": "running", "Labels": {"napdock.autostop": "true"}},
        ]

    def inspect_container(self, ref):
        return {"Id": "b" * 64, "Name": "/shop-web-1", "Config": {"Labels": {**COMPOSE, "napdock.protect": "true"}}}


class Client:
    api = Api()


def test_list_marks_only_ticked_containers_and_ignores_the_old_label():
    store = AutoStopStore()
    store.set("name:web", "web", True)
    store.set("compose:shop/web", "shop-web-1", True)
    svc = DockerService(lambda: Client(), "x", autostop=store)
    by = {c.name: c.policy.autostop for c in svc.list_containers()}
    assert by == {"db": False, "shop-web-1": True, "web": True}  # db carries the old label: still off


def test_resolve_reports_switch_key_and_protection():
    ref = DockerService(lambda: Client(), "x").resolve("shop-web-1")
    assert ref.key == "compose:shop/web" and ref.protected is True


# --- API --------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def autostop_client(service, storage, controller):
    from fastapi.testclient import TestClient
    from napdock.api import create_app
    from napdock.config import Settings
    store = AutoStopStore(storage)
    app = create_app(Settings(db_path=":memory:"), service, storage, controller, autostop=store)
    return TestClient(app, raise_server_exceptions=False), store


def test_autostop_endpoint_needs_the_header(autostop_client):
    client, store = autostop_client
    assert client.post("/api/containers/db/autostop", json={"enabled": True}).status_code == 403
    assert not store.is_enabled("name:db")


def test_autostop_endpoint_toggles_and_persists(autostop_client, storage):
    client, store = autostop_client
    r = client.post("/api/containers/web/autostop", headers=H, json={"enabled": True})
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["name"] == "web"
    assert store.is_enabled("name:web") and storage.load_autostop() == {"name:web": "web"}
    client.post("/api/containers/web/autostop", headers=H, json={"enabled": False})
    assert not store.is_enabled("name:web") and storage.load_autostop() == {}


@pytest.mark.parametrize("body", [{}, {"enabled": "yes"}, {"enabled": 1}, [], None])
def test_autostop_endpoint_rejects_bad_bodies(autostop_client, body):
    client, store = autostop_client
    assert client.post("/api/containers/web/autostop", headers=H, json=body).status_code == 400
    assert store.enabled_keys() == frozenset()


def test_cannot_enable_for_napdock_itself_or_a_protected_container(autostop_client, service):
    client, store = autostop_client
    r = client.post("/api/containers/napdock/autostop", headers=H, json={"enabled": True})
    assert r.status_code == 409 and "own container" in r.json()["error"]
    # `db` is protected in the fake: enabling is refused, disabling is always allowed
    r = client.post("/api/containers/db/autostop", headers=H, json={"enabled": True})
    assert r.status_code == 409 and "protected" in r.json()["error"]
    assert client.post("/api/containers/db/autostop", headers=H, json={"enabled": False}).status_code == 200
    assert store.enabled_keys() == frozenset()


def test_unknown_container_is_a_404_and_get_is_not_allowed(autostop_client):
    client, _ = autostop_client
    assert client.post("/api/containers/nope/autostop", headers=H, json={"enabled": True}).status_code == 404
    assert client.get("/api/containers/db/autostop", headers=H).status_code == 405

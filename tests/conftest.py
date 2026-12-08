import pytest
from fastapi.testclient import TestClient

from napdock.api import create_app
from napdock.config import Settings, parse_policy
from napdock.docker_client import ContainerInfo, ContainerRef, NapdockError
from napdock.links import PortMapping
from napdock.storage import Storage

SELF_ID = "s" * 64


def info(cid, name, state, labels=None, is_self=False, ports=(), autostop=False):
    labels = labels or {}
    return ContainerInfo(cid, name, "img:1", state, labels, is_self, parse_policy(labels, autostop=autostop), tuple(ports))


class FakeService:
    def __init__(self):
        self.calls = []
        self.containers = [
            info("a" * 64, "web", "running", {}, ports=[PortMapping(80, 8081)], autostop=True),
            info("b" * 64, "db", "exited", {"napdock.protect": "true"}, ports=[PortMapping(80, 8082)]),
            info(SELF_ID, "napdock", "running", is_self=True, ports=[PortMapping(8080, 8080)]),
        ]

    def list_containers(self):
        return self.containers

    def resolve(self, ref):
        from napdock.autostop import autostop_key
        c = next((x for x in self.containers if ref in (x.name, x.id)), None)  # like Docker: id or name
        if c is None:
            raise NapdockError(404, "No such container")
        return ContainerRef(c.id, c.name, c.is_self, autostop_key(c.labels, c.name), c.policy.protect)

    def start(self, ref):
        self.calls.append(("start", ref))
        return ContainerRef("b" * 64, "db", False)

    def stop(self, ref, timeout):
        self.calls.append(("stop", ref, timeout))
        if ref == "napdock":
            raise NapdockError(409, "Napdock cannot stop its own container.")
        return ContainerRef("a" * 64, "web", False)

    def remove(self, ref, confirm_name):
        self.calls.append(("remove", ref, confirm_name))
        if ref == "napdock":
            raise NapdockError(409, "Napdock cannot delete its own container.")
        if confirm_name != ref:
            raise NapdockError(400, "The confirmation text does not match the container name.")
        return ContainerRef("b" * 64, ref, False)


class FakeController:
    """Stands in for Controller where the API only needs measures and notifications."""

    def __init__(self):
        self.forgotten = []

    def measures_snapshot(self):
        return {"a" * 64: {"cpu_percent": 3.5, "memory_bytes": 52_428_800, "memory_limit_bytes": 1_073_741_824,
                           "net_bps": 1200.0, "blk_bps": None, "age_s": 4.0}}

    def note_start(self, container_id, source):
        pass

    def forget(self, container_id):
        self.forgotten.append(container_id)


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def storage():
    return Storage(":memory:")


@pytest.fixture
def controller():
    return FakeController()


@pytest.fixture
def client(service, storage, controller):
    app = create_app(Settings(db_path=":memory:"), service, storage, controller)
    return TestClient(app, raise_server_exceptions=False)

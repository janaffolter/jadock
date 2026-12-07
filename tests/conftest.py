import pytest
from fastapi.testclient import TestClient

from jadock.api import create_app
from jadock.config import Settings, parse_policy
from jadock.docker_client import ContainerInfo, ContainerRef, JadockError
from jadock.links import PortMapping
from jadock.storage import Storage

SELF_ID = "s" * 64


def info(cid, name, state, labels=None, is_self=False, ports=()):
    labels = labels or {}
    return ContainerInfo(cid, name, "img:1", state, labels, is_self, parse_policy(labels), tuple(ports))


class FakeService:
    def __init__(self):
        self.calls = []
        self.containers = [
            info("a" * 64, "web", "running", {"jadock.autostop": "true"}, ports=[PortMapping(80, 8081)]),
            info("b" * 64, "db", "exited", {"jadock.protect": "true"}, ports=[PortMapping(80, 8082)]),
            info(SELF_ID, "jadock", "running", is_self=True, ports=[PortMapping(8080, 8080)]),
        ]

    def list_containers(self):
        return self.containers

    def start(self, ref):
        self.calls.append(("start", ref))
        return ContainerRef("b" * 64, "db", False)

    def stop(self, ref, timeout):
        self.calls.append(("stop", ref, timeout))
        if ref == "jadock":
            raise JadockError(409, "Jadock cannot stop its own container.")
        return ContainerRef("a" * 64, "web", False)

    def remove(self, ref, confirm_name):
        self.calls.append(("remove", ref, confirm_name))
        if ref == "jadock":
            raise JadockError(409, "Jadock cannot delete its own container.")
        if confirm_name != ref:
            raise JadockError(400, "The confirmation text does not match the container name.")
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

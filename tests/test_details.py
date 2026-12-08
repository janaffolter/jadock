"""Container pop-up: measured values and guarded deletion."""
import pytest

from napdock.docker_client import DockerService, NapdockError
from napdock.metrics import Measure, memory_usage

H = {"X-Napdock": "1"}
SELF_ID = "5e1f" * 16  # a realistic (hex) container id


# --- memory + measures -------------------------------------------------------------------------------------
def test_memory_usage_excludes_page_cache_like_docker_stats():
    v2 = {"memory_stats": {"usage": 100_000_000, "limit": 1_000_000_000, "stats": {"inactive_file": 20_000_000}}}
    v1 = {"memory_stats": {"usage": 100_000_000, "limit": 1_000_000_000, "stats": {"total_inactive_file": 30_000_000}}}
    old = {"memory_stats": {"usage": 100_000_000, "limit": 1_000_000_000, "stats": {"cache": 10_000_000}}}
    bare = {"memory_stats": {"usage": 5}}
    assert memory_usage(v2) == (80_000_000, 1_000_000_000)
    assert memory_usage(v1) == (70_000_000, 1_000_000_000)
    assert memory_usage(old) == (90_000_000, 1_000_000_000)
    assert memory_usage(bare) == (5, None)
    assert memory_usage({}) == (None, None)
    assert memory_usage({"memory_stats": {"usage": 10, "stats": {"inactive_file": 99}}})[0] == 0  # never negative


def test_measure_is_empty_only_when_nothing_is_known():
    assert Measure(ts=1.0).is_empty
    assert not Measure(ts=1.0, cpu_pct=0.0).is_empty
    d = Measure(ts=100.0, cpu_pct=2.0, net_bps=5.0).to_api(now=112.5)
    assert d["cpu_percent"] == 2.0 and d["memory_bytes"] is None and d["age_s"] == 12.5


def test_api_list_carries_measures_only_where_they_exist(client):
    by_name = {c["name"]: c for c in client.get("/api/containers").json()}
    assert by_name["web"]["measures"]["cpu_percent"] == 3.5 and by_name["web"]["measures"]["blk_bps"] is None
    assert by_name["db"]["measures"] is None and by_name["napdock"]["measures"] is None


def test_api_list_without_a_controller_has_no_measures(service, storage):
    from fastapi.testclient import TestClient
    from napdock.api import create_app
    from napdock.config import Settings
    c = TestClient(create_app(Settings(db_path=":memory:"), service, storage, None))
    assert all(x["measures"] is None for x in c.get("/api/containers").json())


# --- DockerService.remove: the confirmation rule ------------------------------------------------------------------
class FakeApi:
    def __init__(self):
        self.removed = []

    def inspect_container(self, ref):
        return {"Id": ("b" * 64) if ref != "napdock" else SELF_ID, "Name": "/" + ref}

    def remove_container(self, cid, v=False, force=False):
        self.removed.append((cid, v, force))


class FakeClient:
    def __init__(self):
        self.api = FakeApi()


def service_with_fake():
    client = FakeClient()
    return DockerService(lambda: client, SELF_ID), client.api


def test_remove_requires_the_exact_container_name():
    svc, api = service_with_fake()
    for wrong in ("", "Web", "web ", "wеb", "w", "web2"):
        with pytest.raises(NapdockError) as e:
            svc.remove("web", wrong)
        assert e.value.status == 400
    assert api.removed == []  # nothing was deleted

    target = svc.remove("web", "web")
    assert target.name == "web"
    assert api.removed == [("b" * 64, False, False)]  # never forced, volumes kept


def test_remove_never_deletes_napdock_itself():
    svc, api = service_with_fake()
    with pytest.raises(NapdockError) as e:
        svc.remove("napdock", "napdock")
    assert e.value.status == 409 and api.removed == []


# --- delete endpoint -------------------------------------------------------------------------------------------------------
def test_delete_endpoint_needs_the_header(client, service):
    r = client.post("/api/containers/db/delete", json={"confirm_name": "db"})
    assert r.status_code == 403 and service.calls == []


def test_delete_with_matching_name_deletes_audits_and_cleans_up(client, service, storage, controller):
    r = client.post("/api/containers/db/delete", headers=H, json={"confirm_name": "db"})
    assert r.status_code == 200 and r.json()["action"] == "delete" and r.json()["name"] == "db"
    assert service.calls[-1] == ("remove", "db", "db")
    row = storage.recent_actions()[0]
    assert (row["action"], row["source"], row["ok"]) == ("delete", "ui", 1)
    assert controller.forgotten == ["b" * 64]


def test_delete_with_wrong_name_is_refused_and_audited_as_failed(client, storage, controller):
    r = client.post("/api/containers/db/delete", headers=H, json={"confirm_name": "DB"})
    assert r.status_code == 400 and "does not match" in r.json()["error"]
    assert storage.recent_actions()[0]["ok"] == 0 and controller.forgotten == []


@pytest.mark.parametrize("body", [{}, {"confirm_name": ""}, {"confirm_name": 5}, [], None])
def test_delete_without_confirmation_text_is_a_400(client, service, body):
    assert client.post("/api/containers/db/delete", headers=H, json=body).status_code == 400
    assert all(c[0] != "remove" for c in service.calls)


def test_delete_napdock_is_refused(client):
    r = client.post("/api/containers/napdock/delete", headers=H, json={"confirm_name": "napdock"})
    assert r.status_code == 409 and "own container" in r.json()["error"]


def test_delete_is_post_only(client):
    assert client.get("/api/containers/db/delete", headers=H).status_code == 405
    assert client.delete("/api/containers/db", headers=H).status_code in (404, 405)


def test_docker_refusal_of_a_running_container_is_shown_as_is(client, service):
    import docker.errors

    class Resp:
        status_code = 409
        reason = "Conflict"
        url = "http://docker/containers/web"
        content = b""

    def refuse(ref, confirm):
        raise docker.errors.APIError("409", response=Resp(),
                                     explanation="cannot remove a running container: stop the container before removing it")

    service.remove = refuse
    r = client.post("/api/containers/web/delete", headers=H, json={"confirm_name": "web"})
    assert r.status_code == 409 and "stop the container" in r.json()["error"]

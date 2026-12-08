import pytest

from napdock.api import check_csrf_header, ui_for_state

H = {"X-Napdock": "1"}


# --- state -> colour/button mapping -----------------------------------------------------
def test_running_is_up_green_stop():
    ui = ui_for_state("running")
    assert (ui["status"], ui["colour"], ui["button"], ui["action"]) == ("UP", "green", "Stop", "stop")


@pytest.mark.parametrize("state", ["exited", "created", "paused", "restarting", "dead", "removing", "weird", ""])
def test_everything_else_is_down_red_start(state):
    ui = ui_for_state(state)
    assert (ui["status"], ui["colour"], ui["button"], ui["action"]) == ("DOWN", "red", "Start", "start")


def test_static_page_uses_the_same_button_words_and_polls_every_3s():
    from napdock.api import INDEX_HTML
    assert "POLL_MS = 3000" in INDEX_HTML and "c.ui.button" in INDEX_HTML and "X-Napdock" in INDEX_HTML


# --- X-Napdock header ----------------------------------------------------------------------
@pytest.mark.parametrize("value,ok", [("1", True), (None, False), ("", False), ("0", False), ("true", False)])
def test_check_csrf_header(value, ok):
    assert check_csrf_header(value) is ok


@pytest.mark.parametrize("action", ["start", "stop"])
def test_post_without_header_is_403_and_touches_nothing(client, service, action):
    r = client.post(f"/api/containers/web/{action}")
    assert r.status_code == 403 and "X-Napdock" in r.json()["error"]
    assert client.post(f"/api/containers/web/{action}", headers={"X-Napdock": "0"}).status_code == 403
    assert service.calls == []


def test_post_with_header_works_and_manual_stop_is_immediate(client, service):
    assert client.post("/api/containers/web/stop", headers=H).json()["ok"] is True
    assert service.calls[-1] == ("stop", "web", 0)  # timeout=0
    assert client.post("/api/containers/db/start", headers=H).status_code == 200
    assert service.calls[-1] == ("start", "db")


def test_state_changing_endpoints_are_post_only(client):
    r = client.get("/api/containers/web/stop", headers=H)
    assert r.status_code == 405 and "error" in r.json()


def test_stopping_napdock_itself_is_refused(client):
    r = client.post("/api/containers/napdock/stop", headers=H)
    assert r.status_code == 409 and "own container" in r.json()["error"]


# --- read endpoints -------------------------------------------------------------------------
def test_list_has_the_documented_fields(client):
    data = client.get("/api/containers").json()
    by_name = {c["name"]: c for c in data}
    web, db, me = by_name["web"], by_name["db"], by_name["napdock"]
    assert {"id", "name", "image", "state", "running", "is_self", "autostop", "protected"} <= web.keys()
    assert web["running"] is True and web["autostop"] is True and web["protected"] is False
    assert db["running"] is False and db["protected"] is True
    assert me["is_self"] is True


def test_healthz_and_index(client):
    from napdock import __version__
    assert client.get("/healthz").json() == {"status": "ok", "version": __version__}
    r = client.get("/")
    assert r.status_code == 200 and "Napdock" in r.text
    from napdock import __version__
    assert f"Napdock {__version__}" in r.text and "__VERSION__" not in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_invalid_container_ref_is_a_json_error(client):
    r = client.post("/api/containers/bad%20name/stop", headers=H)
    assert r.status_code == 422 and "error" in r.json()


def test_docker_error_message_is_passed_through(client, service):
    import docker.errors

    class Resp:
        status_code = 409
        reason = "Conflict"
        url = "http://docker/containers/db/start"
        content = b""
        def json(self): return {"message": "container is paused"}

    def boom(ref):
        raise docker.errors.APIError("409 Client Error", response=Resp(), explanation="container is paused")

    service.start = boom
    r = client.post("/api/containers/db/start", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "container is paused"}


# --- ordering: running first, then stopped; each alphanumeric -----------------------------------
def test_running_first_then_stopped_each_in_alphanumeric_order(client, service):
    from tests.conftest import info
    service.containers = [
        info("1" * 64, "zeta", "running"), info("2" * 64, "Beta", "exited"),
        info("3" * 64, "web10", "running"), info("4" * 64, "web2", "running"),
        info("5" * 64, "alpha", "created"), info("6" * 64, "db", "paused"), info("7" * 64, "Alpha-run", "running"),
    ]
    names = [c["name"] for c in client.get("/api/containers").json()]
    assert names == ["Alpha-run", "web2", "web10", "zeta", "alpha", "Beta", "db"]


def test_natural_key_is_case_insensitive_and_numeric_aware():
    from napdock.api import natural_key
    assert natural_key("web2") < natural_key("web10") < natural_key("Xylo")
    assert natural_key("Apple") < natural_key("banana")
    assert natural_key("1app") < natural_key("app")  # digits-first names do not crash the comparison


# --- page: sidebar layout with the Napdock logo ----------------------------------------------
def test_page_has_logo_sidebar_filters_search_and_theme_toggle():
    from napdock.api import INDEX_HTML
    assert INDEX_HTML.count("data:image/png;base64,") >= 2  # embedded emblem + favicon (CSP allows img-src data:)
    for marker in ('data-filter="all"', 'data-filter="running"', 'data-filter="stopped"', 'data-filter="autostop"',
                   'id="search"', 'id="theme-btn"', "Mini Docker Admin / Idle Optimizer"):
        assert marker in INDEX_HTML, marker
    assert "http://" not in INDEX_HTML.replace("http://www.w3.org/2000/svg", "")  # no external resources
    assert "https://" not in INDEX_HTML


def test_page_has_settings_gear_container_pop_up_and_delete_guard():
    from napdock.api import INDEX_HTML
    for marker in ('id="settings-btn"', 'id="settings-view"', 'id="detail-dialog"', "Last measured values",
                   'id="delete-input"', 'id="delete-btn"', "confirm_name", 'class="name-link"' if False else "name-link",
                   "/api/settings", "#settings"):
        assert marker in INDEX_HTML, marker
    # the gear sits right after the theme button
    assert INDEX_HTML.index('id="theme-btn"') < INDEX_HTML.index('id="settings-btn"')


def test_page_has_the_auto_stop_checkbox_column_right_after_status():
    from napdock.api import INDEX_HTML
    assert "<span>Status</span><span>Auto-stop</span><span>Name</span>" in INDEX_HTML  # header order
    assert INDEX_HTML.index("c-autostop") < INDEX_HTML.index('"c-name"')
    assert "item.append(status, autoCell, nameCell" in INDEX_HTML  # cell order: status, auto-stop, name, ...
    assert '/autostop", "POST", { enabled }' in INDEX_HTML and 'autoBox.type = "checkbox"' in INDEX_HTML

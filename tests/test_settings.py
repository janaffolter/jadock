import sqlite3

import pytest

from napdock.config import (FIELDS, FIELDS_BY_NAME, PolicyDefaults, Settings, SettingsError, coerce, parse_policy)
from napdock.settings_store import SettingsStore
from napdock.storage import SCHEMA_VERSION, MIGRATIONS, Storage

H = {"X-Napdock": "1"}


# --- one table drives env, validation and the page ---------------------------------------------
def test_settings_dataclass_defaults_match_the_field_table():
    s = Settings()
    assert [f.name for f in FIELDS if getattr(s, f.name) != f.default] == []


def test_env_values_are_parsed_and_validated_with_the_same_ranges():
    s = Settings.from_env({"NAPDOCK_DRY_RUN": "false", "NAPDOCK_SAMPLE_INTERVAL": "30", "NAPDOCK_DEFAULT_STOP_TIMEOUT": "20"})
    assert (s.dry_run, s.sample_interval_s, s.default_stop_timeout) == (False, 30.0, 20)
    for bad in ({"NAPDOCK_DRY_RUN": "ture"}, {"NAPDOCK_SAMPLE_INTERVAL": "1"}, {"NAPDOCK_LEARN_PERCENTILE": "99"},
                {"NAPDOCK_DEFAULT_STOP_TIMEOUT": "2.5"}, {"NAPDOCK_NET_IDLE_BPS": "lots"}):
        with pytest.raises(ValueError):
            Settings.from_env(bad)


@pytest.mark.parametrize("name,value", [
    ("dry_run", "false"), ("dry_run", 1), ("sample_interval_s", True), ("sample_interval_s", 4.9),
    ("sample_interval_s", 301), ("sample_interval_s", float("nan")), ("default_stop_timeout", 1.5),
    ("learn_percentile", 89), ("learn_percentile", 96), ("learn_min_samples", 0), ("default_cpu_ceiling", "10"),
])
def test_coerce_rejects_bad_values(name, value):
    with pytest.raises(SettingsError):
        coerce(FIELDS_BY_NAME[name], value)


def test_coerce_normalises_types():
    assert coerce(FIELDS_BY_NAME["default_stop_timeout"], 20.0) == 20 and isinstance(coerce(FIELDS_BY_NAME["default_stop_timeout"], 20.0), int)
    assert isinstance(coerce(FIELDS_BY_NAME["sample_interval_s"], 25), float)


# --- label defaults are editable -------------------------------------------------------------------
def test_policy_uses_editable_defaults_but_labels_still_win():
    d = PolicyDefaults(idle_minutes=30, stop_timeout=20, cpu_ceiling=5)
    p = parse_policy({}, d)
    assert (p.idle_minutes, p.stop_timeout, p.cpu_ceiling) == (30, 20, 5)
    p = parse_policy({"napdock.idle_minutes": "2", "napdock.stop_timeout": "1", "napdock.cpu_ceiling": "50"}, d)
    assert (p.idle_minutes, p.stop_timeout, p.cpu_ceiling) == (2, 1, 50)
    assert parse_policy({"napdock.idle_minutes": "junk"}, d).idle_minutes == 30  # invalid label -> the default


# --- SettingsStore ------------------------------------------------------------------------------------
def test_store_applies_persists_and_only_keeps_differences(tmp_path):
    path = tmp_path / "j.db"
    store = SettingsStore(Settings(db_path=str(path)), Storage(path))
    seen = []
    store.subscribe(seen.append)
    cur = store.update({"dry_run": False, "grace_minutes": 3})
    assert cur.dry_run is False and cur.grace_minutes == 3.0 and seen[-1] is cur
    assert store.describe()["overridden"] == ["dry_run", "grace_minutes"]

    store.update({"grace_minutes": 10})  # equals the default again: override dropped
    assert store.describe()["overridden"] == ["dry_run"]

    again = SettingsStore(Settings(db_path=str(path)), Storage(path))  # "restart": the override is still there
    assert again.current.dry_run is False and again.current.grace_minutes == 10.0


def test_store_update_is_all_or_nothing_and_rejects_unknown_keys():
    store = SettingsStore.static(Settings())
    with pytest.raises(SettingsError):
        store.update({"dry_run": False, "sample_interval_s": 1})
    assert store.current.dry_run is True  # nothing applied
    with pytest.raises(SettingsError, match="Unknown setting"):
        store.update({"db_path": "/etc/passwd"})  # only editable fields can be changed


def test_store_reset_goes_back_to_environment_defaults(tmp_path):
    store = SettingsStore(Settings(), Storage(tmp_path / "j.db"))
    store.update({"dry_run": False, "learning": False})
    cur = store.reset()
    assert cur == Settings() and store.describe()["overridden"] == []


def test_store_ignores_invalid_or_unknown_stored_values():
    storage = Storage(":memory:")
    storage.apply_settings({"sample_interval_s": 1, "nope": 5, "grace_minutes": 7}, [])
    assert SettingsStore(Settings(), storage).current.grace_minutes == 7.0
    assert SettingsStore(Settings(), storage).current.sample_interval_s == 20.0


# --- schema migration v1 -> v2 keeps the audit log ----------------------------------------------------------
def test_migration_from_v1_keeps_rows_and_allows_delete_actions(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    conn.executescript(MIGRATIONS[1])
    conn.execute("INSERT INTO schema_version VALUES (1)")
    conn.execute("INSERT INTO audit_log (ts, container_id, container_name, action, source, reason) VALUES (1, 'c', 'web', 'stop', 'ui', 'old row')")
    conn.commit(); conn.close()

    storage = Storage(path)
    assert storage.schema_version() == SCHEMA_VERSION
    storage.log_action("c", "web", "delete", "ui", "manual delete from the web UI")
    actions = storage.recent_actions()
    assert [a["action"] for a in actions] == ["delete", "stop"] and actions[1]["reason"] == "old row"
    storage.apply_settings({"dry_run": False}, [])
    assert storage.load_settings() == {"dry_run": False}


# --- settings API ----------------------------------------------------------------------------------------------
def test_settings_api_roundtrip(client):
    data = client.get("/api/settings").json()
    assert data["values"]["dry_run"] is True and data["overridden"] == []
    assert {f["group"] for f in data["fields"]} == {"Auto-stop", "Container defaults", "Network and disk I/O", "Learning"}
    assert all({"name", "label", "help", "kind", "min", "max", "unit"} <= f.keys() for f in data["fields"])

    r = client.post("/api/settings", headers=H, json={"values": {"dry_run": False, "default_idle_minutes": 45}})
    assert r.status_code == 200
    assert r.json()["values"]["dry_run"] is False and r.json()["overridden"] == ["default_idle_minutes", "dry_run"]
    assert client.get("/api/settings").json()["values"]["default_idle_minutes"] == 45.0

    r = client.post("/api/settings/reset", headers=H)
    assert r.json()["overridden"] == [] and r.json()["values"]["dry_run"] is True


def test_settings_api_needs_the_header_and_validates(client):
    assert client.post("/api/settings", json={"values": {"dry_run": False}}).status_code == 403
    assert client.post("/api/settings/reset").status_code == 403
    r = client.post("/api/settings", headers=H, json={"values": {"sample_interval_s": 1}})
    assert r.status_code == 422 and "Sampling interval" in r.json()["error"]
    assert client.post("/api/settings", headers=H, json={"values": {"bogus": 1}}).status_code == 422
    assert client.post("/api/settings", headers=H, json={}).status_code == 400
    assert client.post("/api/settings", headers=H, content=b"{nope").status_code == 400
    assert client.get("/api/settings").json()["overridden"] == []  # nothing was applied

"""Upgrading from the former name (Jadock) keeps the data and flags old settings."""
import sqlite3

from napdock.__main__ import legacy_env_names
from napdock.storage import Storage


def test_database_of_the_former_name_is_adopted(tmp_path):
    old = tmp_path / "jadock.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    c.close()
    s = Storage(tmp_path / "napdock.db")  # the app now opens napdock.db: the old file is renamed, not lost
    assert (tmp_path / "napdock.db").exists() and not old.exists()
    assert s.schema_version() == 3  # and it was migrated like any older database


def test_existing_new_database_is_never_replaced_by_the_old_one(tmp_path):
    Storage(tmp_path / "napdock.db").set_autostop("name:web", "web", True)  # the new database exists already
    (tmp_path / "jadock.db").write_bytes(b"old leftovers")
    assert Storage(tmp_path / "napdock.db").load_autostop() == {"name:web": "web"}
    assert (tmp_path / "jadock.db").read_bytes() == b"old leftovers"  # untouched


def test_other_file_names_are_not_touched(tmp_path):
    (tmp_path / "jadock.db").write_bytes(b"x")
    Storage(tmp_path / "custom.db")
    assert (tmp_path / "jadock.db").exists()


def test_old_env_variables_are_reported():
    assert legacy_env_names({"JADOCK_DRY_RUN": "false", "NAPDOCK_LEARNING": "true", "PATH": "/bin"}) == ["JADOCK_DRY_RUN"]
    assert legacy_env_names({"NAPDOCK_DRY_RUN": "false"}) == []


def test_no_old_name_is_left_in_the_application():
    import pathlib, re
    root = pathlib.Path(__file__).resolve().parent.parent
    allowed = {"storage.py", "__main__.py", "test_rename.py"}  # they handle the former name on purpose
    for p in list((root / "napdock").rglob("*.py")) + [root / "napdock" / "static" / "index.html"]:
        if p.name in allowed:
            continue
        assert not re.search(r"jadock", p.read_text(encoding="utf-8"), re.I), p

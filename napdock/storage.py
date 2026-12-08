"""SQLite persistence: samples (aggregated), learned thresholds, audit log, feedback."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

log = logging.getLogger(__name__)

SCHEMA_VERSION = 3

# Add future migrations as MIGRATIONS[2] = "...", MIGRATIONS[3] = "..." and bump SCHEMA_VERSION.
MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE audit_log (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        ts             REAL    NOT NULL,
        container_id   TEXT    NOT NULL,
        container_name TEXT    NOT NULL,
        action         TEXT    NOT NULL CHECK (action IN ('start', 'stop')),
        source         TEXT    NOT NULL CHECK (source IN ('ui', 'controller', 'dry-run')),
        reason         TEXT    NOT NULL,
        ok             INTEGER NOT NULL DEFAULT 1,
        error          TEXT
    );
    CREATE INDEX idx_audit_ts ON audit_log (ts);

    -- One row = one gated, one-minute aggregate for a learning key.
    CREATE TABLE samples (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        key     TEXT    NOT NULL,
        ts      REAL    NOT NULL,
        n       INTEGER NOT NULL,
        cpu_avg REAL    NOT NULL,
        cpu_max REAL    NOT NULL,
        net_bps REAL    NOT NULL,
        blk_bps REAL    NOT NULL
    );
    CREATE INDEX idx_samples_key_ts ON samples (key, ts);

    CREATE TABLE learned (
        key              TEXT PRIMARY KEY,
        cpu              REAL,
        net_bps          REAL,
        blk_bps          REAL,
        threshold_scale  REAL    NOT NULL DEFAULT 1.0,
        idle_scale       REAL    NOT NULL DEFAULT 1.0,
        false_positives  INTEGER NOT NULL DEFAULT 0,
        learn_updated_ts REAL
    );

    CREATE TABLE feedback_events (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        ts                  REAL NOT NULL,
        key                 TEXT NOT NULL,
        container_name      TEXT NOT NULL,
        kind                TEXT NOT NULL,
        seconds_after_stop  REAL NOT NULL,
        idle_scale          REAL NOT NULL,
        threshold_scale     REAL NOT NULL
    );
    """,
    # v2: the audit log also records 'delete' (SQLite cannot alter a CHECK, so the table is rebuilt),
    #     and settings changed from the web page are stored in `settings`.
    2: """
    CREATE TABLE audit_log_v2 (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        ts             REAL    NOT NULL,
        container_id   TEXT    NOT NULL,
        container_name TEXT    NOT NULL,
        action         TEXT    NOT NULL CHECK (action IN ('start', 'stop', 'delete')),
        source         TEXT    NOT NULL CHECK (source IN ('ui', 'controller', 'dry-run')),
        reason         TEXT    NOT NULL,
        ok             INTEGER NOT NULL DEFAULT 1,
        error          TEXT
    );
    INSERT INTO audit_log_v2 (id, ts, container_id, container_name, action, source, reason, ok, error)
        SELECT id, ts, container_id, container_name, action, source, reason, ok, error FROM audit_log;
    DROP TABLE audit_log;
    ALTER TABLE audit_log_v2 RENAME TO audit_log;
    CREATE INDEX idx_audit_ts ON audit_log (ts);

    CREATE TABLE settings (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_ts REAL NOT NULL
    );
    """,
    # v3: containers with the "Auto-stop" checkbox ticked on the page (replaces the napdock.autostop label).
    3: """
    CREATE TABLE autostop (
        key        TEXT PRIMARY KEY,
        name       TEXT NOT NULL,
        updated_ts REAL NOT NULL
    );
    """,
}


@dataclass(frozen=True)
class SampleRow:
    ts: float
    n: int
    cpu_avg: float
    cpu_max: float
    net_bps: float
    blk_bps: float


@dataclass
class LearnedRow:
    key: str
    cpu: float | None = None
    net_bps: float | None = None
    blk_bps: float | None = None
    threshold_scale: float = 1.0
    idle_scale: float = 1.0
    false_positives: int = 0
    learn_updated_ts: float | None = None


def _adopt_legacy_db(path: Path) -> None:
    """Upgrading from the former name (Jadock): keep the data by renaming jadock.db to napdock.db."""
    legacy = path.with_name("jadock.db")
    if path.name != "napdock.db" or path.exists() or not legacy.exists():
        return
    for suffix in ("", "-wal", "-shm"):
        old = Path(str(legacy) + suffix)
        if old.exists():
            old.rename(Path(str(path) + suffix))
    log.info("adopted the database of the former name", extra={"from": str(legacy), "to": str(path)})


class Storage:
    """Thread-safe wrapper around one SQLite connection (the data volume is tiny)."""

    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            _adopt_legacy_db(Path(path))
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._migrate()

    # -- schema -----------------------------------------------------------
    def _migrate(self) -> None:
        self._conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        self._conn.commit()
        current = self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()["v"] or 0
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database schema v{current} is newer than this Napdock (v{SCHEMA_VERSION})")
        for version in range(current + 1, SCHEMA_VERSION + 1):
            self._conn.executescript(MIGRATIONS[version])
            self._conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            self._conn.commit()

    def schema_version(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()["v"]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- audit log --------------------------------------------------------
    def log_action(
        self,
        container_id: str,
        container_name: str,
        action: str,
        source: str,
        reason: str,
        ok: bool = True,
        error: str | None = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO audit_log (ts, container_id, container_name, action, source, reason, ok, error)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (time.time(), container_id, container_name, action, source, reason, int(ok), error),
            )

    def recent_actions(self, limit: int = 50) -> list[dict[str, object]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # -- samples ----------------------------------------------------------
    def add_sample(self, key: str, row: SampleRow) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO samples (key, ts, n, cpu_avg, cpu_max, net_bps, blk_bps) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, row.ts, row.n, row.cpu_avg, row.cpu_max, row.net_bps, row.blk_bps),
            )

    def gated_stats(self, key: str) -> tuple[int, float | None]:
        """(number of gated samples, timestamp of the oldest one)."""
        with self._lock:
            r = self._conn.execute("SELECT COUNT(*) AS c, MIN(ts) AS t FROM samples WHERE key = ?", (key,)).fetchone()
        return int(r["c"]), r["t"]

    def recent_samples(self, key: str, limit: int) -> list[SampleRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, n, cpu_avg, cpu_max, net_bps, blk_bps FROM samples WHERE key = ?"
                " ORDER BY ts DESC LIMIT ?",
                (key, limit),
            ).fetchall()
        return [SampleRow(**dict(r)) for r in rows]

    def prune_samples(self, key: str, keep: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM samples WHERE key = ? AND id NOT IN"
                " (SELECT id FROM samples WHERE key = ? ORDER BY ts DESC LIMIT ?)",
                (key, key, keep),
            )

    # -- learned thresholds -------------------------------------------------
    def get_learned(self, key: str) -> LearnedRow | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM learned WHERE key = ?", (key,)).fetchone()
        return LearnedRow(**dict(r)) if r else None

    def save_learned(self, row: LearnedRow) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO learned"
                " (key, cpu, net_bps, blk_bps, threshold_scale, idle_scale, false_positives, learn_updated_ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row.key, row.cpu, row.net_bps, row.blk_bps, row.threshold_scale,
                    row.idle_scale, row.false_positives, row.learn_updated_ts,
                ),
            )

    # -- settings overrides (JSON values) -----------------------------------
    def load_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        out: dict[str, Any] = {}
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value"])
            except ValueError:
                continue
        return out

    def apply_settings(self, upserts: Mapping[str, Any], deletes: Iterable[str]) -> None:
        with self._lock, self._conn:
            for key, value in upserts.items():
                self._conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value, updated_ts) VALUES (?, ?, ?)",
                    (key, json.dumps(value), time.time()),
                )
            for key in deletes:
                self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    def clear_settings(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM settings")

    # -- auto-stop switches ---------------------------------------------------
    def load_autostop(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, name FROM autostop").fetchall()
        return {r["key"]: r["name"] for r in rows}

    def set_autostop(self, key: str, name: str, enabled: bool) -> None:
        with self._lock, self._conn:
            if enabled:
                self._conn.execute(
                    "INSERT OR REPLACE INTO autostop (key, name, updated_ts) VALUES (?, ?, ?)", (key, name, time.time())
                )
            else:
                self._conn.execute("DELETE FROM autostop WHERE key = ?", (key,))

    # -- feedback -----------------------------------------------------------
    def add_feedback(
        self, key: str, container_name: str, kind: str, seconds_after_stop: float,
        idle_scale: float, threshold_scale: float,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO feedback_events"
                " (ts, key, container_name, kind, seconds_after_stop, idle_scale, threshold_scale)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (time.time(), key, container_name, kind, seconds_after_stop, idle_scale, threshold_scale),
            )

    def recent_feedback(self, limit: int = 50) -> list[dict[str, object]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM feedback_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

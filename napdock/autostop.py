"""Which containers are monitored and stopped when idle: the "Auto-stop" checkbox on the page."""
from __future__ import annotations

import logging
import threading
from typing import Mapping

from .config import COMPOSE_PROJECT_LABEL, COMPOSE_SERVICE_LABEL
from .storage import Storage

log = logging.getLogger(__name__)


def autostop_key(labels: Mapping[str, str], name: str) -> str:
    """Stable identity for the switch: it must survive the container being recreated.

    Compose containers are identified by project + service (all replicas of a service share
    the switch); any other container by its name.
    """
    project = labels.get(COMPOSE_PROJECT_LABEL)
    service = labels.get(COMPOSE_SERVICE_LABEL)
    if project and service:
        return f"compose:{project}/{service}"
    return f"name:{name}"


class AutoStopStore:
    """In-memory set of enabled keys, persisted in SQLite (only enabled containers are stored)."""

    def __init__(self, storage: Storage | None = None) -> None:
        self._storage = storage
        self._lock = threading.Lock()
        self._enabled: dict[str, str] = storage.load_autostop() if storage is not None else {}

    def is_enabled(self, key: str) -> bool:
        with self._lock:
            return key in self._enabled

    def set(self, key: str, name: str, enabled: bool) -> None:
        with self._lock:
            if self._storage is not None:
                self._storage.set_autostop(key, name, enabled)
            if enabled:
                self._enabled[key] = name
            else:
                self._enabled.pop(key, None)
        log.info("auto-stop switched", extra={"container": name, "key": key, "enabled": enabled})

    def enabled_keys(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._enabled)

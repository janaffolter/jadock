"""Runtime settings: environment values are the defaults, the settings page stores overrides."""
from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Any, Callable, Mapping

from .config import FIELDS, FIELDS_BY_NAME, Settings, SettingsError, coerce
from .storage import Storage

log = logging.getLogger(__name__)


class SettingsStore:
    """Holds the current Settings. Only values that differ from the defaults are persisted."""

    def __init__(self, base: Settings, storage: Storage | None = None) -> None:
        self._base = base
        self._storage = storage
        self._lock = threading.Lock()
        self._listeners: list[Callable[[Settings], None]] = []
        self._overrides: dict[str, Any] = {}
        if storage is not None:
            for key, value in storage.load_settings().items():
                field = FIELDS_BY_NAME.get(key)
                if field is None:
                    log.warning("ignoring unknown stored setting", extra={"setting": key})
                    continue
                try:
                    self._overrides[key] = coerce(field, value)
                except SettingsError as exc:
                    log.warning("ignoring invalid stored setting", extra={"setting": key, "error": str(exc)})
        self._current = replace(base, **self._overrides)

    @classmethod
    def static(cls, settings: Settings) -> "SettingsStore":
        """A store without persistence (tests, embedding)."""
        return cls(settings, None)

    @property
    def current(self) -> Settings:
        return self._current

    def subscribe(self, listener: Callable[[Settings], None]) -> None:
        self._listeners.append(listener)

    def update(self, changes: Mapping[str, Any]) -> Settings:
        """Validate and apply changes (all or nothing). Raises SettingsError."""
        clean: dict[str, Any] = {}
        for key, raw in changes.items():
            field = FIELDS_BY_NAME.get(key)
            if field is None:
                raise SettingsError(f"Unknown setting: {key}")
            clean[key] = coerce(field, raw)
        with self._lock:
            overrides = dict(self._overrides)
            upserts: dict[str, Any] = {}
            deletes: list[str] = []
            for key, value in clean.items():
                if value == getattr(self._base, key):  # back to the default: no override needed
                    overrides.pop(key, None)
                    deletes.append(key)
                else:
                    overrides[key] = value
                    upserts[key] = value
            if self._storage is not None:
                self._storage.apply_settings(upserts, deletes)
            self._overrides = overrides
            self._current = replace(self._base, **overrides)
            current = self._current
        log.info("settings changed", extra={"changed": sorted(clean), "values": clean})
        self._notify(current)
        return current

    def reset(self) -> Settings:
        """Drop every override: back to the environment defaults."""
        with self._lock:
            if self._storage is not None:
                self._storage.clear_settings()
            self._overrides = {}
            self._current = self._base
            current = self._current
        log.info("settings reset to defaults")
        self._notify(current)
        return current

    def _notify(self, settings: Settings) -> None:
        for listener in self._listeners:
            try:
                listener(settings)
            except Exception:
                log.exception("settings listener failed")

    def describe(self) -> dict[str, Any]:
        """Everything the settings page needs."""
        return {
            "values": {f.name: getattr(self._current, f.name) for f in FIELDS},
            "defaults": {f.name: getattr(self._base, f.name) for f in FIELDS},
            "overridden": sorted(self._overrides),
            "fields": [
                {"name": f.name, "label": f.label, "help": f.help, "group": f.group, "kind": f.kind,
                 "unit": f.unit, "min": f.lo, "max": f.hi}
                for f in FIELDS
            ],
        }

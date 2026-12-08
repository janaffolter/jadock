"""Auto-stop controller: samples opted-in containers and stops the idle ones."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .config import FALSE_POSITIVE_WINDOW_S, Settings
from .docker_client import ContainerInfo, DockerService
from .idle import ContainerTracker, IdleLimits, Observation
from .learning import LearningEngine, Thresholds
from .metrics import Measure, cpu_percent, extract_counters, memory_usage
from .settings_store import SettingsStore
from .storage import Storage

log = logging.getLogger(__name__)

StatsResult = tuple[ContainerInfo, dict[str, Any], float, float]


def _num(x: float) -> str:
    """10.0 -> '10', 2.14 -> '2.1', 0.5 -> '0.5'."""
    return f"{x:.1f}".rstrip("0").rstrip(".")


def format_reason(cpu_avg: float, limits: IdleLimits, window_minutes: float, source: str) -> str:
    text = f"CPU {_num(cpu_avg)}% < {_num(limits.cpu_pct)}% for {window_minutes:g} min"
    if limits.requires_io:
        text += f", net < {limits.net_bps:.0f} B/s, block I/O < {limits.blk_bps:.0f} B/s"
    if source == "learned":
        text += " (learned thresholds)"
    return text


class Controller:
    def __init__(
        self,
        settings: Settings | SettingsStore,
        service: DockerService,
        storage: Storage,
        learning: LearningEngine,
        *,
        mono: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        # Settings may change at any time from the settings page: always read them through the store.
        self._store = settings if isinstance(settings, SettingsStore) else SettingsStore.static(settings)
        self._service = service
        self._storage = storage
        self._learning = learning
        self._mono = mono
        self._wall = wall
        self._lock = threading.Lock()
        self._trackers: dict[str, ContainerTracker] = {}
        self._grace_until: dict[str, float] = {}
        self._last_auto_stop: dict[str, tuple[float, str, str]] = {}  # id -> (mono, key, name)
        self._measures: dict[str, Measure] = {}  # id -> last measured values
        self._shutdown = threading.Event()
        self._events_stop = threading.Event()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._events_thread: threading.Thread | None = None

    @property
    def _settings(self) -> Settings:
        return self._store.current

    # -- measurements shown in the container pop-up ---------------------------
    def measures_snapshot(self) -> dict[str, dict[str, Any]]:
        """Last measured values per container id (only containers Napdock actually samples)."""
        now = self._wall()
        with self._lock:
            items = dict(self._measures)
        return {cid: m.to_api(now) for cid, m in items.items()}

    def forget(self, container_id: str) -> None:
        """A container was deleted: drop everything held about it."""
        with self._lock:
            for table in (self._trackers, self._grace_until, self._last_auto_stop, self._measures):
                table.pop(container_id, None)
        self._learning.forget_missing(set(self._trackers))

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="napdock-controller")
        self._events_thread = threading.Thread(
            target=self._service.watch_start_events,
            args=(self._on_start_event, self._events_stop),
            name="napdock-events",
            daemon=True,
        )
        self._events_thread.start()
        log.info(
            "controller started",
            extra={
                "dry_run": self._settings.dry_run,
                "learning": self._learning.enabled,
                "interval_s": self._settings.sample_interval_s,
            },
        )

    async def stop(self) -> None:
        self._shutdown.set()
        self._events_stop.set()
        self._service.stop_watching()
        if self._wake:
            self._wake.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=20)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        log.info("controller stopped")

    async def _run(self) -> None:
        assert self._wake is not None
        while not self._shutdown.is_set():
            started = time.monotonic()
            try:
                await asyncio.to_thread(self.tick)  # Docker SDK calls block: keep them off the event loop
            except Exception:
                log.exception("controller tick failed")
            delay = max(0.0, self._settings.sample_interval_s - (time.monotonic() - started))
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # -- start events (UI starts and anything else) ----------------------------
    def _on_start_event(self, container_id: str) -> None:
        self.note_start(container_id, "event")

    def note_start(self, container_id: str, source: str) -> None:
        """A container was started: open the grace period and check for a false positive."""
        now = self._mono()
        with self._lock:
            self._grace_until[container_id] = now + self._settings.grace_seconds
            self._trackers.pop(container_id, None)  # fresh idle timer after any (re)start
            stopped = self._last_auto_stop.pop(container_id, None)  # popped => counted only once
        self._learning.reset(container_id)
        if stopped is None:
            return
        stopped_at, key, name = stopped
        since = now - stopped_at
        if since <= FALSE_POSITIVE_WINDOW_S:
            log.info("started after auto-stop", extra={"container": name, "source": source, "seconds": round(since)})
            self._learning.record_false_positive(key, name, since)

    # -- one sampling cycle ------------------------------------------------
    @staticmethod
    def _eligible(c: ContainerInfo) -> bool:
        return c.running and c.policy.autostop and not c.policy.protect and not c.is_self

    def tick(self) -> None:
        containers = self._service.list_containers()
        candidates = [c for c in containers if self._eligible(c)]
        self._prune({c.id for c in candidates})
        if not candidates:
            return
        for c, stats, mono, wall in self._collect(candidates):
            if self._shutdown.is_set():
                return
            try:
                self._process(c, stats, mono, wall)
            except Exception:
                log.exception("failed to process sample", extra={"container": c.name})
        now = self._wall()
        for c in candidates:
            self._learning.maybe_update(c.key, c.policy.cpu_ceiling, now)

    def _fetch(self, c: ContainerInfo) -> StatsResult | None:
        try:
            stats = self._service.stats(c.id)
        except Exception as exc:  # container vanished or stopped meanwhile
            log.warning("stats failed", extra={"container": c.name, "error": str(exc)})
            return None
        return c, stats, self._mono(), self._wall()

    def _collect(self, candidates: list[ContainerInfo]) -> list[StatsResult]:
        with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
            return [r for r in pool.map(self._fetch, candidates) if r is not None]

    def _prune(self, active_ids: set[str]) -> None:
        now = self._mono()
        with self._lock:
            for cid in set(self._trackers) - active_ids:
                del self._trackers[cid]  # stopped/removed/opted out: next run starts clean
            self._measures = {k: v for k, v in self._measures.items() if k in active_ids}
            self._grace_until = {k: v for k, v in self._grace_until.items() if v > now}
            self._last_auto_stop = {
                k: v for k, v in self._last_auto_stop.items() if now - v[0] <= FALSE_POSITIVE_WINDOW_S
            }
        self._learning.forget_missing(active_ids)

    def _process(self, c: ContainerInfo, stats: dict[str, Any], mono: float, wall: float) -> None:
        s, policy = self._settings, c.policy
        cpu = cpu_percent(stats)
        counters = extract_counters(stats)
        th = self._learning.effective(c.key, policy.cpu_ceiling)
        window_minutes = policy.idle_minutes * th.idle_scale
        limits = IdleLimits(
            cpu_pct=th.cpu,
            idle_seconds=window_minutes * 60.0,
            net_bps=th.net_bps if s.require_low_io else None,
            blk_bps=th.blk_bps if s.require_low_io else None,
        )
        with self._lock:
            tracker = self._trackers.setdefault(c.id, ContainerTracker(s.effective_max_gap_s))
        tracker.max_gap_s = s.effective_max_gap_s
        obs = tracker.observe(mono, wall, cpu, counters, limits)

        mem, mem_limit = memory_usage(stats)
        measure = Measure(
            ts=wall, cpu_pct=cpu, mem_bytes=mem, mem_limit_bytes=mem_limit,
            net_bps=obs.rates.net_bps if obs.rates else None,
            blk_bps=obs.rates.blk_bps if obs.rates else None,
        )
        if not measure.is_empty:
            with self._lock:
                self._measures[c.id] = measure

        if obs.gap:
            log.info("long gap between samples (sleep/resume?): timers reset", extra={"container": c.name})
        if obs.reset:
            self._learning.reset(c.id)
        if cpu is not None:
            self._learning.record(c.id, c.key, wall, mono, cpu, obs.rates, policy.cpu_ceiling)

        if obs.idle:
            self._on_idle(c, tracker, obs, limits, th, window_minutes, mono)

    def _on_idle(
        self, c: ContainerInfo, tracker: ContainerTracker, obs: Observation,
        limits: IdleLimits, th: Thresholds, window_minutes: float, mono: float,
    ) -> None:
        with self._lock:
            in_grace = mono < self._grace_until.get(c.id, 0.0)
        if in_grace:
            log.debug("idle but inside start grace period", extra={"container": c.name})
            return

        reason = format_reason(obs.quiet_cpu_avg or 0.0, limits, window_minutes, th.source)
        # Start a fresh window either way, so a dry run logs once per window, not every sample.
        tracker.reset_timer()

        if self._settings.dry_run:
            log.info("DRY-RUN: would stop container", extra={"container": c.name, "reason": reason})
            self._storage.log_action(c.id, c.name, "stop", "dry-run", reason)
            return

        try:
            self._service.stop(c.id, timeout=c.policy.stop_timeout)  # graceful, NOT zero
        except Exception as exc:
            log.error("auto-stop failed", extra={"container": c.name, "error": str(exc)})
            self._storage.log_action(c.id, c.name, "stop", "controller", reason, ok=False, error=str(exc))
            return

        log.info("stopped idle container", extra={"container": c.name, "reason": reason})
        self._storage.log_action(c.id, c.name, "stop", "controller", reason)
        with self._lock:
            self._last_auto_stop[c.id] = (self._mono(), c.key, c.name)
            self._trackers.pop(c.id, None)
        self._learning.reset(c.id)

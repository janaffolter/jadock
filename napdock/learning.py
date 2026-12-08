"""Learning function: per-container idle thresholds learned from quiet periods.

Pipeline
--------
raw sample -> QuietGate (CPU < ceiling for >= 5 consecutive minutes)
           -> Bucketizer (1-minute aggregates, persisted = "gated samples")
           -> hourly: percentile + margin, clamped to [floor, ceiling], EWMA-smoothed
           -> active only after min_hours of data AND min_samples gated samples.

The learned CPU threshold can only move DOWN from the ceiling, never above it.
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import Mapping, Sequence

from .config import COMPOSE_PROJECT_LABEL, COMPOSE_SERVICE_LABEL, Settings
from .metrics import IoRates
from .storage import LearnedRow, SampleRow, Storage

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LearnParams:
    percentile: float = 95.0
    margin_cpu: float = 0.5  # percentage points added on top of the percentile
    floor_cpu: float = 0.5  # learned CPU threshold never goes below this
    margin_io_bps: float = 1024.0
    floor_io_bps: float = 1024.0
    net_ceiling_bps: float = 10_240.0
    blk_ceiling_bps: float = 10_240.0
    min_hours: float = 24.0
    min_samples: int = 200
    window_samples: int = 2000  # rolling window of gated samples used for the percentile
    quiet_seconds: float = 300.0  # sustained-quiet requirement for the gate
    half_life_hours: float = 24.0  # EWMA: the threshold moves half-way to its target per day
    update_interval_s: float = 3600.0
    fp_idle_factor: float = 1.5  # false positive: idle window x1.5 ...
    fp_threshold_factor: float = 0.7  # ... and thresholds x0.7
    max_idle_scale: float = 4.0
    min_threshold_scale: float = 0.25

    @classmethod
    def from_settings(cls, s: Settings) -> "LearnParams":
        return cls(
            percentile=s.learn_percentile,
            min_hours=s.learn_min_hours,
            min_samples=s.learn_min_samples,
            net_ceiling_bps=s.net_idle_bps,
            blk_ceiling_bps=s.blk_idle_bps,
        )


@dataclass(frozen=True)
class Thresholds:
    cpu: float
    net_bps: float
    blk_bps: float
    idle_scale: float  # multiplies the idle window (1.0 = unchanged)
    source: str  # "fixed" or "learned"


# --- pure helpers -------------------------------------------------------------
def container_key(labels: Mapping[str, str], name: str, image: str) -> str:
    """Learning key: compose project + service if present, else container name + image."""
    project = labels.get(COMPOSE_PROJECT_LABEL)
    service = labels.get(COMPOSE_SERVICE_LABEL)
    if project and service:
        return f"compose:{project}/{service}"
    return f"container:{name}|{image}"


def clamp(value: float, lo: float, hi: float) -> float:
    lo = min(lo, hi)
    return max(lo, min(hi, value))


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (pct in 0..100)."""
    if not values:
        raise ValueError("percentile() of empty sequence")
    data = sorted(values)
    if len(data) == 1:
        return data[0]
    rank = (len(data) - 1) * pct / 100.0
    lo, hi = math.floor(rank), math.ceil(rank)
    return data[lo] + (data[hi] - data[lo]) * (rank - lo)


def compute_threshold(values: Sequence[float], pct: float, margin: float, floor: float, ceiling: float) -> float:
    """percentile + margin, clamped to [floor, ceiling]. No data => the ceiling."""
    if not values:
        return ceiling
    return clamp(percentile(values, pct) + margin, floor, ceiling)


def ewma_step(old: float, target: float, elapsed_s: float, half_life_s: float) -> float:
    """Move `old` towards `target`; half the distance is covered every `half_life_s`."""
    if elapsed_s <= 0 or half_life_s <= 0:
        return old
    alpha = 1.0 - 0.5 ** (elapsed_s / half_life_s)
    return old + alpha * (target - old)


def apply_false_positive(idle_scale: float, threshold_scale: float, p: LearnParams) -> tuple[float, float]:
    """More conservative: longer idle window, lower thresholds (both bounded)."""
    return (
        min(p.max_idle_scale, idle_scale * p.fp_idle_factor),
        max(p.min_threshold_scale, threshold_scale * p.fp_threshold_factor),
    )


# --- sample pipeline ----------------------------------------------------------
@dataclass(frozen=True)
class RawSample:
    ts: float  # wall clock
    cpu: float
    net_bps: float
    blk_bps: float


class QuietGate:
    """Releases samples only once the container has been below the ceiling for min_quiet_s.

    The first min_quiet_s of a quiet run are held back and released retroactively
    when the run proves long enough; any loud sample discards what was held.
    """

    def __init__(self, min_quiet_s: float) -> None:
        self.min_quiet_s = min_quiet_s
        self._start: float | None = None
        self._pending: list[RawSample] = []

    def reset(self) -> None:
        self._start = None
        self._pending = []

    def feed(self, mono: float, below_ceiling: bool, sample: RawSample) -> list[RawSample]:
        if not below_ceiling:
            self.reset()
            return []
        if self._start is None:
            self._start = mono
        if mono - self._start >= self.min_quiet_s:
            released, self._pending = [*self._pending, sample], []
            return released
        self._pending.append(sample)
        return []


class Bucketizer:
    """Aggregates raw samples into one-minute rows (mean CPU/net/blk, max CPU)."""

    def __init__(self, bucket_s: int = 60) -> None:
        self.bucket_s = bucket_s
        self._bid: int | None = None
        self._n = 0
        self._cpu = self._cpu_max = self._net = self._blk = 0.0

    def _emit(self) -> SampleRow | None:
        if self._bid is None or self._n == 0:
            return None
        n = self._n
        return SampleRow(self._bid * self.bucket_s, n, self._cpu / n, self._cpu_max, self._net / n, self._blk / n)

    def add(self, s: RawSample) -> SampleRow | None:
        bid = int(s.ts // self.bucket_s)
        out = None
        if self._bid is not None and bid != self._bid:
            out = self._emit()
            self._n = 0
            self._cpu = self._cpu_max = self._net = self._blk = 0.0
        self._bid = bid
        self._n += 1
        self._cpu += s.cpu
        self._cpu_max = max(self._cpu_max, s.cpu)
        self._net += s.net_bps
        self._blk += s.blk_bps
        return out


# --- engine -------------------------------------------------------------------
class LearningEngine:
    def __init__(self, storage: Storage, params: LearnParams, enabled: bool) -> None:
        self._storage = storage
        self.params = params
        self.enabled = enabled
        self._gates: dict[str, QuietGate] = {}
        self._buckets: dict[str, Bucketizer] = {}
        self._last_update: dict[str, float] = {}
        self._lock = threading.Lock()

    def configure(self, params: LearnParams, enabled: bool) -> None:
        """Apply changed settings (called from the settings page)."""
        self.params = params
        self.enabled = enabled

    # recording happens from day one, whether or not learning is enabled/active
    def record(
        self, container_id: str, key: str, wall: float, mono: float,
        cpu: float, rates: IoRates | None, ceiling_cpu: float,
    ) -> None:
        if rates is None:  # first sample after (re)start: no rate yet
            return
        sample = RawSample(wall, cpu, rates.net_bps, rates.blk_bps)
        with self._lock:
            gate = self._gates.setdefault(container_id, QuietGate(self.params.quiet_seconds))
            bucket = self._buckets.setdefault(container_id, Bucketizer())
            rows = [r for s in gate.feed(mono, cpu < ceiling_cpu, sample) if (r := bucket.add(s))]
        for row in rows:
            self._storage.add_sample(key, row)

    def reset(self, container_id: str) -> None:
        with self._lock:
            gate = self._gates.get(container_id)
            if gate:
                gate.reset()

    def forget_missing(self, active_ids: set[str]) -> None:
        with self._lock:
            for cid in set(self._gates) - active_ids:
                del self._gates[cid]
                self._buckets.pop(cid, None)

    def effective(self, key: str, ceiling_cpu: float) -> Thresholds:
        """Thresholds to use right now: fixed defaults until learned values are active."""
        p = self.params
        fixed = Thresholds(ceiling_cpu, p.net_ceiling_bps, p.blk_ceiling_bps, 1.0, "fixed")
        if not self.enabled:
            return fixed
        row = self._storage.get_learned(key)
        if row is None:
            return fixed
        k = row.threshold_scale
        cpu = row.cpu if row.cpu is not None else ceiling_cpu
        net = row.net_bps if row.net_bps is not None else p.net_ceiling_bps
        blk = row.blk_bps if row.blk_bps is not None else p.blk_ceiling_bps
        return Thresholds(
            cpu=clamp(cpu * k, p.floor_cpu, ceiling_cpu),
            net_bps=clamp(net * k, p.floor_io_bps, p.net_ceiling_bps),
            blk_bps=clamp(blk * k, p.floor_io_bps, p.blk_ceiling_bps),
            idle_scale=clamp(row.idle_scale, 1.0, p.max_idle_scale),
            source="learned" if row.cpu is not None else "fixed",
        )

    def maybe_update(self, key: str, ceiling_cpu: float, now: float) -> LearnedRow | None:
        """Recompute learned thresholds (at most once per update_interval per key)."""
        if not self.enabled:
            return None
        p = self.params
        with self._lock:
            last = self._last_update.get(key)
            if last is not None and now - last < p.update_interval_s:
                return None
            self._last_update[key] = now

        self._storage.prune_samples(key, p.window_samples * 2)
        count, first_ts = self._storage.gated_stats(key)
        if first_ts is None or count < p.min_samples or now - first_ts < p.min_hours * 3600:
            return None  # not enough data yet: keep using the fixed defaults

        rows = self._storage.recent_samples(key, p.window_samples)
        row = self._storage.get_learned(key) or LearnedRow(key=key)
        floor_cpu = min(p.floor_cpu, ceiling_cpu)
        target_cpu = compute_threshold([r.cpu_avg for r in rows], p.percentile, p.margin_cpu, floor_cpu, ceiling_cpu)
        target_net = compute_threshold(
            [r.net_bps for r in rows], p.percentile, p.margin_io_bps, p.floor_io_bps, p.net_ceiling_bps
        )
        target_blk = compute_threshold(
            [r.blk_bps for r in rows], p.percentile, p.margin_io_bps, p.floor_io_bps, p.blk_ceiling_bps
        )
        # First activation eases down from the ceiling; later updates continue from the stored value.
        elapsed = (now - row.learn_updated_ts) if row.learn_updated_ts else p.update_interval_s
        half_life = p.half_life_hours * 3600
        row.cpu = clamp(ewma_step(row.cpu if row.cpu is not None else ceiling_cpu, target_cpu, elapsed, half_life),
                        floor_cpu, ceiling_cpu)
        row.net_bps = clamp(
            ewma_step(row.net_bps if row.net_bps is not None else p.net_ceiling_bps, target_net, elapsed, half_life),
            p.floor_io_bps, p.net_ceiling_bps)
        row.blk_bps = clamp(
            ewma_step(row.blk_bps if row.blk_bps is not None else p.blk_ceiling_bps, target_blk, elapsed, half_life),
            p.floor_io_bps, p.blk_ceiling_bps)
        row.learn_updated_ts = now
        self._storage.save_learned(row)
        log.info(
            "learned thresholds updated",
            extra={"key": key, "cpu_threshold": round(row.cpu, 2), "cpu_target": round(target_cpu, 2),
                   "gated_samples": count},
        )
        return row

    def record_false_positive(self, key: str, container_name: str, seconds_after_stop: float) -> LearnedRow:
        """A container was started by hand shortly after an automatic stop."""
        row = self._storage.get_learned(key) or LearnedRow(key=key)
        row.false_positives += 1
        if self.enabled:
            row.idle_scale, row.threshold_scale = apply_false_positive(row.idle_scale, row.threshold_scale, self.params)
        self._storage.save_learned(row)
        self._storage.add_feedback(
            key, container_name, "false_positive", seconds_after_stop, row.idle_scale, row.threshold_scale
        )
        log.warning(
            "false positive: container started %.0fs after auto-stop",
            seconds_after_stop,
            extra={"container": container_name, "key": key, "idle_scale": row.idle_scale,
                   "threshold_scale": row.threshold_scale, "adjusted": self.enabled},
        )
        return row

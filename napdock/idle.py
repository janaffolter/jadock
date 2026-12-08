"""Idle detection for one container: pure logic, no Docker, no clock of its own."""
from __future__ import annotations

from dataclasses import dataclass

from .metrics import IoCounters, IoRates, io_rates


@dataclass(frozen=True)
class IdleLimits:
    """What 'quiet' means for one sample, and for how long it must stay quiet."""

    cpu_pct: float
    idle_seconds: float
    net_bps: float | None = None  # None => network/block I/O not required to be low
    blk_bps: float | None = None

    @property
    def requires_io(self) -> bool:
        return self.net_bps is not None and self.blk_bps is not None


@dataclass(frozen=True)
class Observation:
    idle: bool
    quiet_seconds: float
    quiet_cpu_avg: float | None
    rates: IoRates | None
    reset: bool  # this interval was discarded and the idle timer restarted
    gap: bool  # ... because of a long gap (sleep/resume or stall)


class ContainerTracker:
    """Feeds samples in, says whether the container has been idle long enough.

    * Idle timers use ``time.monotonic()`` values passed in as ``mono``.
    * On Linux the monotonic clock does not advance while the machine is
      suspended, so a gap is detected from whichever of the monotonic or wall
      clock jumped more (``wall`` = ``time.time()``).
    * After a gap, a counter reset or an unusable CPU reading, the interval is
      discarded and the quiet timer starts over.
    """

    def __init__(self, max_gap_s: float) -> None:
        self.max_gap_s = max_gap_s
        self._last_mono: float | None = None
        self._last_wall: float | None = None
        self._prev_counters: IoCounters | None = None
        self._quiet_since: float | None = None
        self._quiet_cpu_sum = 0.0
        self._quiet_n = 0

    def reset_timer(self) -> None:
        self._quiet_since = None
        self._quiet_cpu_sum = 0.0
        self._quiet_n = 0

    def observe(
        self,
        mono: float,
        wall: float,
        cpu: float | None,
        counters: IoCounters,
        limits: IdleLimits,
    ) -> Observation:
        gap = False
        elapsed = 0.0
        if self._last_mono is not None and self._last_wall is not None:
            elapsed = mono - self._last_mono
            gap = max(elapsed, wall - self._last_wall) > self.max_gap_s

        prev = None if gap or self._last_mono is None else self._prev_counters
        rates = io_rates(prev, counters, elapsed) if prev is not None else None
        counter_reset = prev is not None and rates is None

        self._last_mono, self._last_wall, self._prev_counters = mono, wall, counters

        if gap or counter_reset or cpu is None:
            self.reset_timer()
        if cpu is None:
            return Observation(False, 0.0, None, rates, True, gap)

        below = cpu < limits.cpu_pct  # strictly below the threshold
        if below and limits.requires_io:
            below = (
                rates is not None
                and rates.net_bps <= (limits.net_bps or 0.0)
                and rates.blk_bps <= (limits.blk_bps or 0.0)
            )

        if not below:
            self.reset_timer()
            return Observation(False, 0.0, None, rates, gap or counter_reset, gap)

        if self._quiet_since is None:
            self._quiet_since = mono
        self._quiet_cpu_sum += cpu
        self._quiet_n += 1
        quiet = mono - self._quiet_since
        return Observation(
            idle=quiet >= limits.idle_seconds,
            quiet_seconds=quiet,
            quiet_cpu_avg=self._quiet_cpu_sum / self._quiet_n,
            rates=rates,
            reset=gap or counter_reset,
            gap=gap,
        )

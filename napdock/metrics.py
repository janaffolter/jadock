"""Pure functions that turn Docker stats payloads into numbers.

Units
-----
* CPU is a percentage of ONE core: 100 % = one core fully busy. On a 4-core
  host a container can therefore reach 400 %. (Same convention as ``docker stats``.)
* Network and block I/O are byte *counters* in the payload; we convert them to
  bytes/second from the delta between two of our own samples.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


def cpu_percent(stats: Mapping[str, Any]) -> float | None:
    """CPU % of one core from the cpu_stats / precpu_stats deltas, or None if unusable.

    None is returned when Docker gave no previous sample (empty or zeroed
    precpu_stats), when the system counter did not advance, or when a counter went
    backwards (container restarted between the two readings).
    """
    cpu = stats.get("cpu_stats") or {}
    pre = stats.get("precpu_stats") or {}
    usage = cpu.get("cpu_usage") or {}
    total = usage.get("total_usage")
    pre_total = (pre.get("cpu_usage") or {}).get("total_usage")
    system = cpu.get("system_cpu_usage")
    pre_system = pre.get("system_cpu_usage")
    if total is None or pre_total is None or system is None or pre_system is None:
        return None
    if pre_system <= 0:
        return None
    cpu_delta = total - pre_total
    system_delta = system - pre_system
    if cpu_delta < 0 or system_delta <= 0:
        return None
    online = cpu.get("online_cpus") or len(usage.get("percpu_usage") or []) or 1
    return cpu_delta / system_delta * online * 100.0


@dataclass(frozen=True)
class IoCounters:
    """Cumulative byte counters, as reported by Docker."""

    rx: int = 0
    tx: int = 0
    blk_read: int = 0
    blk_write: int = 0


@dataclass(frozen=True)
class IoRates:
    """Bytes per second over one sampling interval (rx+tx, read+write)."""

    net_bps: float
    blk_bps: float


def extract_counters(stats: Mapping[str, Any]) -> IoCounters:
    rx = tx = 0
    for iface in (stats.get("networks") or {}).values():
        rx += int(iface.get("rx_bytes", 0) or 0)
        tx += int(iface.get("tx_bytes", 0) or 0)
    read = write = 0
    entries = (stats.get("blkio_stats") or {}).get("io_service_bytes_recursive") or []
    for entry in entries:
        op = str(entry.get("op", "")).lower()
        value = int(entry.get("value", 0) or 0)
        if op == "read":
            read += value
        elif op == "write":
            write += value
    return IoCounters(rx, tx, read, write)


def memory_usage(stats: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """(bytes in use, limit in bytes), like `docker stats`: the page cache is not counted as used."""
    mem = stats.get("memory_stats") or {}
    usage = mem.get("usage")
    if usage is None:
        return None, None
    detail = mem.get("stats") or {}
    cache = detail.get("inactive_file")  # cgroup v2
    if cache is None:
        cache = detail.get("total_inactive_file")  # cgroup v1
    if cache is None:
        cache = detail.get("cache", 0)  # older engines
    used = max(int(usage) - int(cache or 0), 0)
    limit = mem.get("limit")
    return used, (int(limit) if limit else None)


@dataclass(frozen=True)
class Measure:
    """The last values Napdock measured for one container. Any field may be unknown (None)."""

    ts: float  # wall clock
    cpu_pct: float | None = None  # percent of ONE core
    mem_bytes: int | None = None
    mem_limit_bytes: int | None = None
    net_bps: float | None = None  # rx + tx
    blk_bps: float | None = None  # read + write

    @property
    def is_empty(self) -> bool:
        return all(v is None for v in (self.cpu_pct, self.mem_bytes, self.net_bps, self.blk_bps))

    def to_api(self, now: float) -> dict[str, Any]:
        return {
            "cpu_percent": self.cpu_pct,
            "memory_bytes": self.mem_bytes,
            "memory_limit_bytes": self.mem_limit_bytes,
            "net_bps": self.net_bps,
            "blk_bps": self.blk_bps,
            "age_s": max(0.0, now - self.ts),
        }


def counter_delta(prev: int | None, cur: int) -> int | None:
    """Delta of a monotonic counter; None when unknown or after a reset (cur < prev)."""
    if prev is None or cur < prev:
        return None
    return cur - prev


def io_rates(prev: IoCounters | None, cur: IoCounters, elapsed_s: float) -> IoRates | None:
    """Rates between two counter readings; None if there is no usable interval."""
    if prev is None or elapsed_s <= 0:
        return None
    deltas = [
        counter_delta(prev.rx, cur.rx),
        counter_delta(prev.tx, cur.tx),
        counter_delta(prev.blk_read, cur.blk_read),
        counter_delta(prev.blk_write, cur.blk_write),
    ]
    if any(d is None for d in deltas):
        return None  # a counter was reset: the interval is meaningless
    rx, tx, rd, wr = (d for d in deltas if d is not None)
    return IoRates(net_bps=(rx + tx) / elapsed_s, blk_bps=(rd + wr) / elapsed_s)

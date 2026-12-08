from napdock.controller import format_reason
from napdock.idle import ContainerTracker, IdleLimits
from napdock.metrics import IoCounters

LIMITS = IdleLimits(cpu_pct=10.0, idle_seconds=900.0)
IO_LIMITS = IdleLimits(cpu_pct=10.0, idle_seconds=900.0, net_bps=1000.0, blk_bps=1000.0)
Z = IoCounters()


def run(tracker, trace, limits=LIMITS, counters=None):
    """trace: iterable of (mono, wall, cpu). Returns list of observations."""
    return [tracker.observe(m, w, c, counters(m) if counters else Z, limits) for m, w, c in trace]


def steady(start, end, cpu, step=20, wall_offset=0.0):
    return [(t, t + wall_offset, cpu) for t in range(start, end + 1, step)]


def test_idle_exactly_after_the_window():
    obs = run(ContainerTracker(60), steady(0, 900, 2.0))
    assert not obs[-2].idle  # t=880
    assert obs[-1].idle  # t=900
    assert abs(obs[-1].quiet_cpu_avg - 2.0) < 1e-9


def test_not_idle_before_window():
    assert not any(o.idle for o in run(ContainerTracker(60), steady(0, 880, 0.1)))


def test_cpu_spike_restarts_the_window():
    # quiet 0..800, spike at 820, quiet again from 840: idle only at 840 + 900 = 1740
    trace = steady(0, 800, 1.0) + [(820, 820, 55.0)] + steady(840, 1740, 1.0)
    obs = run(ContainerTracker(60), trace)
    assert not any(o.idle for o in obs[:-1])
    assert obs[-1].idle


def test_cpu_equal_to_ceiling_is_not_quiet():
    assert not any(o.idle for o in run(ContainerTracker(60), steady(0, 2000, 10.0)))


def test_sleep_resume_gap_discards_interval_and_resets_timer():
    t = ContainerTracker(max_gap_s=60)
    before = run(t, steady(0, 600, 1.0))
    assert not before[-1].idle
    # Laptop sleeps for an hour: wall clock jumps, CLOCK_MONOTONIC barely moves.
    after_resume = run(t, [(620, 620 + 3600, 1.0)])[0]
    assert after_resume.gap and after_resume.reset and not after_resume.idle
    assert after_resume.quiet_seconds == 0.0
    # The full window must elapse again after resume (not 300s remaining from before).
    rest = run(t, steady(640, 620 + 880, 1.0, wall_offset=3600))
    assert not any(o.idle for o in rest)
    assert run(t, [(620 + 900, 620 + 900 + 3600, 1.0)])[0].idle


def test_monotonic_gap_alone_also_counts():
    t = ContainerTracker(max_gap_s=60)
    run(t, steady(0, 400, 1.0))
    o = run(t, [(1000, 1000, 1.0)])[0]  # 600 s between samples (e.g. event loop stalled)
    assert o.gap and not o.idle


def test_unusable_cpu_reading_resets():
    t = ContainerTracker(60)
    run(t, steady(0, 600, 1.0))
    o = run(t, [(620, 620, None)])[0]
    assert o.reset and not o.idle
    assert run(t, [(640, 640, 1.0)])[0].quiet_seconds == 0.0


def test_counter_reset_after_container_restart_restarts_timer():
    t = ContainerTracker(60)
    counters = {0: IoCounters(rx=0)}
    seq = []
    for i, tm in enumerate(range(0, 601, 20)):
        seq.append(t.observe(tm, tm, 1.0, IoCounters(rx=i * 100), LIMITS))
    assert seq[-1].quiet_seconds == 600
    # restarted container: counters start from zero again
    o = t.observe(620, 620, 1.0, IoCounters(rx=5), LIMITS)
    assert o.reset and o.rates is None and o.quiet_seconds == 0.0


def test_io_required_blocks_idle_on_busy_network():
    t = ContainerTracker(60)
    obs = [t.observe(tm, tm, 1.0, IoCounters(rx=tm * 5000), IO_LIMITS) for tm in range(0, 1001, 20)]
    assert not any(o.idle for o in obs)  # ~5 kB/s > 1 kB/s limit


def test_io_required_allows_idle_when_quiet():
    t = ContainerTracker(60)
    obs = [t.observe(tm, tm, 1.0, IoCounters(rx=tm * 10, blk_write=tm * 10), IO_LIMITS) for tm in range(0, 1001, 20)]
    assert obs[0].rates is None and not obs[0].idle  # first sample: no rate yet
    assert obs[-1].idle


def test_io_ignored_when_not_required():
    t = ContainerTracker(60)
    obs = [t.observe(tm, tm, 1.0, IoCounters(rx=tm * 5_000_000), LIMITS) for tm in range(0, 1001, 20)]
    assert obs[-1].idle


def test_format_reason_matches_spec_example():
    assert format_reason(2.1, LIMITS, 15, "fixed") == "CPU 2.1% < 10% for 15 min"
    assert "learned" in format_reason(2.1, LIMITS, 15, "learned")
    assert "net <" in format_reason(2.1, IO_LIMITS, 15, "fixed")

import pytest

from napdock.learning import (
    Bucketizer, LearnParams, LearningEngine, QuietGate, RawSample, apply_false_positive,
    clamp, compute_threshold, container_key, ewma_step, percentile,
)
from napdock.metrics import IoRates
from napdock.storage import SCHEMA_VERSION, Storage

P = LearnParams()
RATES = IoRates(net_bps=100.0, blk_bps=100.0)


# --- pure functions ---------------------------------------------------------------
def test_percentile_interpolates():
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile([0, 10], 95) == 9.5
    assert percentile([7], 95) == 7
    with pytest.raises(ValueError):
        percentile([], 95)


def test_threshold_is_percentile_plus_margin():
    values = [1.0] * 95 + [2.0] * 5
    assert compute_threshold(values, 90, 0.5, 0.5, 10.0) == pytest.approx(1.5)


def test_threshold_is_clamped_to_floor():
    assert compute_threshold([0.0] * 50, 95, 0.0, 0.5, 10.0) == 0.5


def test_threshold_never_exceeds_ceiling():
    assert compute_threshold([9.9] * 50, 95, 0.5, 0.5, 10.0) == 10.0
    assert compute_threshold([50.0] * 50, 95, 0.5, 0.5, 10.0) == 10.0


def test_threshold_without_data_is_the_ceiling():
    assert compute_threshold([], 95, 0.5, 0.5, 10.0) == 10.0


def test_clamp_handles_floor_above_ceiling():
    assert clamp(5, 0.5, 0.2) == 0.2


def test_ewma_moves_half_way_per_half_life():
    day = 24 * 3600
    assert ewma_step(10.0, 2.0, day, day) == pytest.approx(6.0)
    assert ewma_step(10.0, 2.0, 0, day) == 10.0
    assert 6.0 < ewma_step(10.0, 2.0, day / 2, day) < 10.0


def test_false_positive_scaling_is_bounded():
    idle, thr = 1.0, 1.0
    for _ in range(20):
        idle, thr = apply_false_positive(idle, thr, P)
    assert idle == P.max_idle_scale and thr == P.min_threshold_scale
    assert apply_false_positive(1.0, 1.0, P) == (1.5, 0.7)


def test_container_key_prefers_compose_labels():
    labels = {"com.docker.compose.project": "shop", "com.docker.compose.service": "web"}
    assert container_key(labels, "shop-web-1", "nginx") == "compose:shop/web"
    assert container_key({}, "web", "nginx:1") == "container:web|nginx:1"
    assert container_key({"com.docker.compose.project": "shop"}, "web", "nginx") == "container:web|nginx"


# --- gate and buckets -----------------------------------------------------------------
def sample(t, cpu=1.0):
    return RawSample(ts=t, cpu=cpu, net_bps=1.0, blk_bps=1.0)


def test_quiet_gate_holds_first_five_minutes_then_releases_retroactively():
    gate = QuietGate(300)
    released = []
    for t in range(0, 281, 20):
        released += gate.feed(t, True, sample(t))
    assert released == []  # still inside the first 5 minutes
    out = gate.feed(300, True, sample(300))
    assert len(out) == 16  # everything held so far plus the current sample
    assert len(gate.feed(320, True, sample(320))) == 1  # now released immediately


def test_quiet_gate_loud_sample_discards_pending():
    gate = QuietGate(300)
    for t in range(0, 200, 20):
        gate.feed(t, True, sample(t))
    assert gate.feed(200, False, sample(200, cpu=50)) == []
    assert gate.feed(220, True, sample(220)) == []  # run restarted
    assert len(gate.feed(520, True, sample(520))) > 1


def test_quiet_gate_reset_after_gap():
    gate = QuietGate(300)
    for t in range(0, 400, 20):
        gate.feed(t, True, sample(t))
    gate.reset()
    assert gate.feed(400, True, sample(400)) == []


def test_bucketizer_aggregates_per_minute():
    b = Bucketizer(60)
    assert b.add(sample(0, 1.0)) is None
    assert b.add(sample(20, 3.0)) is None
    row = b.add(sample(65, 5.0))
    assert row.ts == 0 and row.n == 2 and row.cpu_avg == 2.0 and row.cpu_max == 3.0


# --- engine ------------------------------------------------------------------------------
def feed(engine, hours, cpu_of=lambda i: 1.0 + (i % 5) * 0.2, start=1_000_000.0, step=20, container="c1", key="k"):
    t = start
    for i in range(int(hours * 3600 / step)):
        engine.record(container, key, wall=t, mono=t, cpu=cpu_of(i), rates=RATES, ceiling_cpu=10.0)
        t += step
    return t


def test_fixed_defaults_before_minimum_data():
    engine = LearningEngine(Storage(":memory:"), P, enabled=True)
    end = feed(engine, hours=10)  # too little time (24 h required)
    assert engine.maybe_update("k", 10.0, end) is None
    th = engine.effective("k", 10.0)
    assert (th.cpu, th.source, th.idle_scale) == (10.0, "fixed", 1.0)


def test_requires_enough_samples_even_after_24h():
    engine = LearningEngine(Storage(":memory:"), LearnParams(min_samples=10_000), enabled=True)
    end = feed(engine, hours=26)
    assert engine.maybe_update("k", 10.0, end) is None


def test_learned_threshold_activates_and_stays_within_clamps():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=True)
    end = feed(engine, hours=26)
    count, _ = storage.gated_stats("k")
    assert count >= 200  # samples were recorded from day one
    row = engine.maybe_update("k", 10.0, end)
    assert row is not None and P.floor_cpu <= row.cpu < 10.0
    th = engine.effective("k", 10.0)
    assert th.source == "learned" and P.floor_cpu <= th.cpu <= 10.0


def test_ewma_limits_how_fast_the_threshold_drops_and_it_never_rises_above_ceiling():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=True)
    end = feed(engine, hours=26)
    values = []
    for hour in range(48):
        row = engine.maybe_update("k", 10.0, end + hour * 3600)
        values.append(row.cpu)
    assert all(a >= b for a, b in zip(values, values[1:]))  # converges downwards
    assert values[0] > 9.5  # first step is small: no sudden drop
    assert max(values) <= 10.0 and min(values) >= P.floor_cpu


def test_learning_disabled_keeps_fixed_thresholds_but_still_records():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=False)
    end = feed(engine, hours=26)
    assert storage.gated_stats("k")[0] > 200
    assert engine.maybe_update("k", 10.0, end) is None
    assert engine.effective("k", 10.0).source == "fixed"


def test_loud_samples_are_never_learned():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=True)
    feed(engine, hours=2, cpu_of=lambda i: 25.0)  # always above the 10 % ceiling
    assert storage.gated_stats("k")[0] == 0


def test_false_positive_makes_container_more_conservative_within_clamps():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=True)
    engine.record_false_positive("k", "web", 90.0)
    th = engine.effective("k", 10.0)
    assert th.idle_scale == 1.5 and th.cpu == pytest.approx(7.0)
    for _ in range(30):
        engine.record_false_positive("k", "web", 30.0)
    th = engine.effective("k", 10.0)
    assert th.idle_scale == P.max_idle_scale
    assert th.cpu == pytest.approx(10.0 * P.min_threshold_scale) and th.cpu >= P.floor_cpu
    assert storage.recent_feedback(1)[0]["kind"] == "false_positive"


def test_false_positive_is_recorded_but_not_applied_when_learning_is_off():
    storage = Storage(":memory:")
    engine = LearningEngine(storage, P, enabled=False)
    engine.record_false_positive("k", "web", 90.0)
    assert engine.effective("k", 10.0).idle_scale == 1.0
    assert storage.get_learned("k").false_positives == 1
    assert len(storage.recent_feedback()) == 1


def test_schema_version_table():
    assert Storage(":memory:").schema_version() == SCHEMA_VERSION

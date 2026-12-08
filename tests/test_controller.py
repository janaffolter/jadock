"""Controller wiring with a fake Docker and a fake clock (no real time passes)."""
import logging

from napdock.config import Settings, parse_policy
from napdock.controller import Controller
from napdock.docker_client import ContainerInfo
from napdock.learning import LearnParams, LearningEngine
from napdock.storage import Storage

CID = "a" * 64


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeDocker:
    def __init__(self, labels, autostop=True):
        self.info = ContainerInfo(CID, "web", "nginx", "running", labels, False, parse_policy(labels, autostop=autostop))
        self.cpu_pct = 1.0
        self.stopped = []
        self._sys = 1_000_000_000
        self._cpu = 0

    def list_containers(self):
        return [self.info]

    def stats(self, cid):
        step = 20_000_000_000  # 20 s of "system" CPU time on a 1-core host
        pre_cpu, pre_sys = self._cpu, self._sys
        self._sys += step
        self._cpu += int(self.cpu_pct / 100 * step)
        return {
            "cpu_stats": {"cpu_usage": {"total_usage": self._cpu}, "system_cpu_usage": self._sys, "online_cpus": 1},
            "precpu_stats": {"cpu_usage": {"total_usage": pre_cpu}, "system_cpu_usage": pre_sys},
        }

    def stop(self, cid, timeout):
        self.stopped.append((cid, timeout))


def make(dry_run, labels=None, clock=None, autostop=True):
    clock = clock or Clock()
    labels = labels if labels is not None else {"napdock.idle_minutes": "1", "napdock.stop_timeout": "7"}
    docker = FakeDocker(labels, autostop)
    storage = Storage(":memory:")
    settings = Settings(dry_run=dry_run, db_path=":memory:", grace_minutes=0)
    engine = LearningEngine(storage, LearnParams(), enabled=True)
    ctl = Controller(settings, docker, storage, engine, mono=clock, wall=clock)
    return ctl, docker, storage, clock


def run_ticks(ctl, clock, n, step=20):
    for _ in range(n):
        ctl.tick()
        clock.t += step


def test_dry_run_logs_but_never_stops():
    ctl, docker, storage, clock = make(dry_run=True)
    run_ticks(ctl, clock, 5)  # samples at t=0..80 s: idle after 60 s of quiet
    assert docker.stopped == []
    actions = storage.recent_actions()
    assert actions and actions[0]["source"] == "dry-run" and actions[0]["reason"].startswith("CPU ")
    assert len(actions) == 1
    run_ticks(ctl, clock, 6)  # a fresh window must pass before it is logged again
    assert len(storage.recent_actions()) == 2


def test_real_stop_is_graceful_and_audited():
    ctl, docker, storage, clock = make(dry_run=False)
    run_ticks(ctl, clock, 5)
    assert docker.stopped == [(CID, 7)]  # label stop_timeout, not 0
    row = storage.recent_actions()[0]
    assert (row["source"], row["action"], row["ok"]) == ("controller", "stop", 1)
    assert "< 10% for 1 min" in row["reason"]


def test_busy_container_is_never_stopped():
    ctl, docker, storage, clock = make(dry_run=False)
    docker.cpu_pct = 40.0
    run_ticks(ctl, clock, 30)
    assert docker.stopped == []


def test_not_opted_in_or_protected_is_never_touched():
    for labels, autostop in (({}, False), ({"napdock.protect": "true"}, True)):  # unticked / ticked but protected
        ctl, docker, storage, clock = make(dry_run=False, labels=labels, autostop=autostop)
        run_ticks(ctl, clock, 30)
        assert docker.stopped == []


def test_start_grace_period_blocks_auto_stop():
    ctl, docker, storage, clock = make(dry_run=False)
    ctl._store.update({"grace_minutes": 10})  # changed live, as from the settings page
    ctl.note_start(CID, "ui")
    run_ticks(ctl, clock, 12)  # idle after 1 min, but grace lasts 10 min
    assert docker.stopped == []
    run_ticks(ctl, clock, 40)  # grace over
    assert docker.stopped


def test_manual_start_within_5_min_of_auto_stop_is_a_false_positive(caplog):
    ctl, docker, storage, clock = make(dry_run=False)
    run_ticks(ctl, clock, 5)
    assert docker.stopped
    clock.t += 120
    with caplog.at_level(logging.WARNING):
        ctl.note_start(CID, "ui")
        ctl.note_start(CID, "event")  # the docker start event for the same start: not counted twice
    events = storage.recent_feedback()
    assert len(events) == 1 and events[0]["kind"] == "false_positive"
    th = ctl._learning.effective(docker.info.key, 10.0)
    assert th.idle_scale == 1.5 and th.cpu < 10.0


def test_start_after_the_window_is_not_a_false_positive():
    ctl, docker, storage, clock = make(dry_run=False)
    run_ticks(ctl, clock, 5)
    clock.t += 600
    ctl.note_start(CID, "ui")
    assert storage.recent_feedback() == []


# --- measures kept for the container pop-up -------------------------------------------------------------------
def test_controller_keeps_last_measured_values_only_for_sampled_containers():
    ctl, docker, storage, clock = make(dry_run=True)
    assert ctl.measures_snapshot() == {}  # nothing measured yet: nothing to show
    docker.cpu_pct = 4.0
    run_ticks(ctl, clock, 3)
    m = ctl.measures_snapshot()[CID]
    assert abs(m["cpu_percent"] - 4.0) < 0.01 and m["net_bps"] == 0.0 and m["blk_bps"] == 0.0
    assert m["memory_bytes"] is None  # this fake reports no memory: unknown stays unknown, not 0
    clock.t += 5
    assert abs(ctl.measures_snapshot()[CID]["age_s"] - 25) < 1  # 20 s left by run_ticks + 5 s
    docker.info = ContainerInfo(CID, "web", "nginx", "exited", docker.info.labels, False, docker.info.policy)
    ctl.tick()
    assert ctl.measures_snapshot() == {}  # stopped: the old numbers are dropped


def test_forget_drops_everything_about_a_deleted_container():
    ctl, docker, storage, clock = make(dry_run=True)
    run_ticks(ctl, clock, 3)
    ctl.forget(CID)
    assert ctl.measures_snapshot() == {}


def test_controller_follows_settings_changed_while_running():
    ctl, docker, storage, clock = make(dry_run=True)
    run_ticks(ctl, clock, 5)
    assert len(storage.recent_actions()) == 1  # dry-run
    ctl._store.update({"dry_run": False})
    run_ticks(ctl, clock, 6)
    assert docker.stopped  # the very next idle window really stops it

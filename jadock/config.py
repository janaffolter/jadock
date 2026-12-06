"""Configuration: environment settings and per-container label policy."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Mapping

# --- labels ---------------------------------------------------------------
LABEL_AUTOSTOP = "jadock.autostop"
LABEL_PROTECT = "jadock.protect"
LABEL_IDLE_MINUTES = "jadock.idle_minutes"
LABEL_STOP_TIMEOUT = "jadock.stop_timeout"
LABEL_CPU_CEILING = "jadock.cpu_ceiling"
LABEL_URL = "jadock.url"
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"

# --- fixed defaults (from the spec) -------------------------------------------
DEFAULT_IDLE_MINUTES = 15.0
DEFAULT_STOP_TIMEOUT = 10  # seconds, graceful
DEFAULT_CPU_CEILING = 10.0  # percent of ONE core
FALSE_POSITIVE_WINDOW_S = 300.0  # manual start within 5 min of an auto-stop

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})


def parse_bool(value: str | None, default: bool = False) -> bool:
    """Lenient boolean parsing, used for container labels."""
    if value is None:
        return default
    text = value.strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


# --- container policy (labels) ------------------------------------------------
@dataclass(frozen=True)
class ContainerPolicy:
    autostop: bool
    protect: bool
    idle_minutes: float
    stop_timeout: int
    cpu_ceiling: float


def _label_float(labels: Mapping[str, str], name: str, default: float, lo: float, hi: float) -> float:
    raw = labels.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or not lo <= value <= hi:
        return default
    return value


def parse_policy(labels: Mapping[str, str] | None) -> ContainerPolicy:
    """Read jadock.* labels. Invalid values silently fall back to the defaults."""
    labels = labels or {}
    return ContainerPolicy(
        autostop=parse_bool(labels.get(LABEL_AUTOSTOP)),
        protect=parse_bool(labels.get(LABEL_PROTECT)),
        idle_minutes=_label_float(labels, LABEL_IDLE_MINUTES, DEFAULT_IDLE_MINUTES, 0.5, 10_080),
        stop_timeout=int(_label_float(labels, LABEL_STOP_TIMEOUT, DEFAULT_STOP_TIMEOUT, 0, 600)),
        cpu_ceiling=_label_float(labels, LABEL_CPU_CEILING, DEFAULT_CPU_CEILING, 0.1, 100.0),
    )


# --- environment settings -----------------------------------------------------
def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    text = raw.strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def _env_float(env: Mapping[str, str], name: str, default: float, lo: float, hi: float) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    dry_run: bool = True
    learning: bool = True
    sample_interval_s: float = 20.0
    max_gap_s: float = 0.0  # 0 = derive from the sample interval
    grace_minutes: float = 10.0
    require_low_io: bool = False
    net_idle_bps: float = 10_240.0
    blk_idle_bps: float = 10_240.0
    learn_min_hours: float = 24.0
    learn_min_samples: int = 200
    learn_percentile: float = 95.0
    db_path: str = "/data/jadock.db"
    docker_host: str = "unix:///var/run/docker.sock"
    docker_timeout_s: float = 60.0
    self_id: str | None = None
    host: str = "0.0.0.0"  # inside the container; Compose publishes 127.0.0.1 only
    port: int = 8080
    log_level: str = "INFO"

    @property
    def effective_max_gap_s(self) -> float:
        """Longer than this between two samples = laptop sleep/resume (or a stall)."""
        return self.max_gap_s if self.max_gap_s > 0 else max(3 * self.sample_interval_s, 60.0)

    @property
    def grace_seconds(self) -> float:
        return self.grace_minutes * 60.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            dry_run=_env_bool(env, "JADOCK_DRY_RUN", True),
            learning=_env_bool(env, "JADOCK_LEARNING", True),
            sample_interval_s=_env_float(env, "JADOCK_SAMPLE_INTERVAL", 20.0, 5.0, 300.0),
            max_gap_s=_env_float(env, "JADOCK_MAX_GAP_SECONDS", 0.0, 0.0, 3600.0),
            grace_minutes=_env_float(env, "JADOCK_GRACE_MINUTES", 10.0, 0.0, 1440.0),
            require_low_io=_env_bool(env, "JADOCK_REQUIRE_LOW_IO", False),
            net_idle_bps=_env_float(env, "JADOCK_NET_IDLE_BPS", 10_240.0, 0.0, 1e12),
            blk_idle_bps=_env_float(env, "JADOCK_BLOCK_IDLE_BPS", 10_240.0, 0.0, 1e12),
            learn_min_hours=_env_float(env, "JADOCK_LEARN_MIN_HOURS", 24.0, 0.0, 24 * 365),
            learn_min_samples=int(_env_float(env, "JADOCK_LEARN_MIN_SAMPLES", 200, 1, 1e7)),
            learn_percentile=_env_float(env, "JADOCK_LEARN_PERCENTILE", 95.0, 90.0, 95.0),
            db_path=env.get("JADOCK_DB_PATH", "/data/jadock.db"),
            docker_host=env.get("JADOCK_DOCKER_HOST", "unix:///var/run/docker.sock"),
            self_id=(env.get("JADOCK_SELF_ID") or env.get("HOSTNAME") or None),
            host=env.get("JADOCK_HOST", "0.0.0.0"),
            port=int(_env_float(env, "JADOCK_PORT", 8080, 1, 65535)),
            log_level=env.get("JADOCK_LOG_LEVEL", "INFO"),
        )

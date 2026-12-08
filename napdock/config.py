"""Configuration: editable settings (environment defaults + runtime overrides) and per-container labels."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any, Mapping

# --- labels ---------------------------------------------------------------
LABEL_PROTECT = "napdock.protect"
LABEL_IDLE_MINUTES = "napdock.idle_minutes"
LABEL_STOP_TIMEOUT = "napdock.stop_timeout"
LABEL_CPU_CEILING = "napdock.cpu_ceiling"
LABEL_URL = "napdock.url"
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"

# --- built-in defaults for the container labels (editable at runtime, see FIELDS) ---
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


# --- editable settings: ONE table drives env parsing, validation and the settings page ---
class SettingsError(ValueError):
    """A setting value that is not acceptable."""


@dataclass(frozen=True)
class Field:
    name: str
    env: str
    kind: str  # "bool" | "int" | "float"
    default: Any
    group: str
    label: str
    help: str
    lo: float | None = None
    hi: float | None = None
    unit: str = ""


FIELDS: tuple[Field, ...] = (
    Field("dry_run", "NAPDOCK_DRY_RUN", "bool", True, "Auto-stop", "Dry run",
          "Only log what would be stopped. While this is on, nothing is ever stopped automatically."),
    Field("sample_interval_s", "NAPDOCK_SAMPLE_INTERVAL", "float", 20.0, "Auto-stop", "Sampling interval",
          "How often running containers with Auto-stop ticked are measured (15 to 30 s is recommended).", 5, 300, "s"),
    Field("grace_minutes", "NAPDOCK_GRACE_MINUTES", "float", 10.0, "Auto-stop", "Grace period after a start",
          "A container that was just started is not auto-stopped for this long.", 0, 1440, "min"),
    Field("default_idle_minutes", "NAPDOCK_DEFAULT_IDLE_MINUTES", "float", DEFAULT_IDLE_MINUTES,
          "Container defaults", "Idle time before stop",
          "Used for containers without a napdock.idle_minutes label.", 0.5, 10080, "min"),
    Field("default_stop_timeout", "NAPDOCK_DEFAULT_STOP_TIMEOUT", "int", DEFAULT_STOP_TIMEOUT,
          "Container defaults", "Graceful stop timeout",
          "Used for containers without a napdock.stop_timeout label: seconds before the container is killed.",
          0, 600, "s"),
    Field("default_cpu_ceiling", "NAPDOCK_DEFAULT_CPU_CEILING", "float", DEFAULT_CPU_CEILING,
          "Container defaults", "CPU ceiling",
          "Used for containers without a napdock.cpu_ceiling label: CPU % of one core below which a sample counts as quiet.",
          0.1, 100, "%"),
    Field("require_low_io", "NAPDOCK_REQUIRE_LOW_IO", "bool", False, "Network and disk I/O", "Also require low I/O",
          "A sample only counts as quiet if network and disk traffic are under the limits below as well."),
    Field("net_idle_bps", "NAPDOCK_NET_IDLE_BPS", "float", 10_240.0, "Network and disk I/O", "Network limit",
          "Network traffic (rx + tx) under which a container counts as quiet.", 0, 1e12, "B/s"),
    Field("blk_idle_bps", "NAPDOCK_BLOCK_IDLE_BPS", "float", 10_240.0, "Network and disk I/O", "Disk limit",
          "Block I/O (read + write) under which a container counts as quiet.", 0, 1e12, "B/s"),
    Field("learning", "NAPDOCK_LEARNING", "bool", True, "Learning", "Learn thresholds",
          "Learn per-container idle thresholds from quiet periods. Samples are recorded either way."),
    Field("learn_min_hours", "NAPDOCK_LEARN_MIN_HOURS", "float", 24.0, "Learning", "Minimum data age",
          "Learned thresholds become active only after this many hours of data.", 0, 8760, "h"),
    Field("learn_min_samples", "NAPDOCK_LEARN_MIN_SAMPLES", "int", 200, "Learning", "Minimum samples",
          "... and only after this many gated one-minute samples.", 1, 10_000_000),
    Field("learn_percentile", "NAPDOCK_LEARN_PERCENTILE", "float", 95.0, "Learning", "Percentile",
          "Percentile of quiet samples used for the learned threshold (90 to 95).", 90, 95, "th"),
)
FIELDS_BY_NAME: dict[str, Field] = {f.name: f for f in FIELDS}


def _fmt(x: float) -> str:
    return f"{x:g}"


def coerce(field: Field, value: Any) -> Any:
    """Validate a value from the settings page (JSON) and return it with the right Python type."""
    if field.kind == "bool":
        if isinstance(value, bool):
            return value
        raise SettingsError(f"{field.label} must be on or off.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"{field.label} must be a number.")
    if not math.isfinite(value):
        raise SettingsError(f"{field.label} must be a finite number.")
    if field.kind == "int":
        if value != int(value):
            raise SettingsError(f"{field.label} must be a whole number.")
        number: float = int(value)
    else:
        number = float(value)
    if (field.lo is not None and number < field.lo) or (field.hi is not None and number > field.hi):
        raise SettingsError(f"{field.label} must be between {_fmt(field.lo or 0)} and {_fmt(field.hi or 0)}.")
    return number


def parse_env(env: Mapping[str, str], field: Field) -> Any:
    raw = env.get(field.env)
    if raw is None or not raw.strip():
        return field.default
    text = raw.strip()
    if field.kind == "bool":
        low = text.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ValueError(f"{field.env} must be true or false, got {raw!r}")
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"{field.env} must be a number, got {raw!r}") from None
    try:
        return coerce(field, number)
    except SettingsError as exc:
        raise ValueError(f"{field.env}: {exc}") from None


# --- container policy (labels) ------------------------------------------------
@dataclass(frozen=True)
class PolicyDefaults:
    idle_minutes: float = DEFAULT_IDLE_MINUTES
    stop_timeout: int = DEFAULT_STOP_TIMEOUT
    cpu_ceiling: float = DEFAULT_CPU_CEILING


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


def parse_policy(
    labels: Mapping[str, str] | None,
    defaults: PolicyDefaults = PolicyDefaults(),
    autostop: bool = False,
) -> ContainerPolicy:
    """Read napdock.* labels. Missing or invalid values fall back to the (editable) defaults.

    `autostop` is NOT a label: it comes from the Auto-stop checkbox (see autostop.py).
    """
    labels = labels or {}
    return ContainerPolicy(
        autostop=autostop,
        protect=parse_bool(labels.get(LABEL_PROTECT)),
        idle_minutes=_label_float(labels, LABEL_IDLE_MINUTES, defaults.idle_minutes, 0.5, 10_080),
        stop_timeout=int(_label_float(labels, LABEL_STOP_TIMEOUT, defaults.stop_timeout, 0, 600)),
        cpu_ceiling=_label_float(labels, LABEL_CPU_CEILING, defaults.cpu_ceiling, 0.1, 100.0),
    )


# --- environment settings -----------------------------------------------------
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
    # --- editable at runtime from the settings page (defaults must match FIELDS) ---
    dry_run: bool = True
    learning: bool = True
    sample_interval_s: float = 20.0
    grace_minutes: float = 10.0
    require_low_io: bool = False
    net_idle_bps: float = 10_240.0
    blk_idle_bps: float = 10_240.0
    learn_min_hours: float = 24.0
    learn_min_samples: int = 200
    learn_percentile: float = 95.0
    default_idle_minutes: float = DEFAULT_IDLE_MINUTES
    default_stop_timeout: int = DEFAULT_STOP_TIMEOUT
    default_cpu_ceiling: float = DEFAULT_CPU_CEILING
    # --- environment only ---
    max_gap_s: float = 0.0  # 0 = derive from the sample interval
    db_path: str = "/data/napdock.db"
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

    @property
    def policy_defaults(self) -> PolicyDefaults:
        return PolicyDefaults(self.default_idle_minutes, self.default_stop_timeout, self.default_cpu_ceiling)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        editable = {f.name: parse_env(env, f) for f in FIELDS}
        return cls(
            **editable,
            max_gap_s=_env_float(env, "NAPDOCK_MAX_GAP_SECONDS", 0.0, 0.0, 3600.0),
            db_path=env.get("NAPDOCK_DB_PATH", "/data/napdock.db"),
            docker_host=env.get("NAPDOCK_DOCKER_HOST", "unix:///var/run/docker.sock"),
            self_id=(env.get("NAPDOCK_SELF_ID") or env.get("HOSTNAME") or None),
            host=env.get("NAPDOCK_HOST", "0.0.0.0"),
            port=int(_env_float(env, "NAPDOCK_PORT", 8080, 1, 65535)),
            log_level=env.get("NAPDOCK_LOG_LEVEL", "INFO"),
        )

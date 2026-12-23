"""Load config.toml into plain dataclasses.

Dataclasses instead of a dict so a typo in a key name fails at load time,
not halfway through a run.
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass(frozen=True)
class HealthConfig:
    min_episodes: int
    cadence_window: int
    cadence_floor_days: float
    stale_multiplier: float
    dead_multiplier: float
    dead_min_days: float
    break_multiplier: float
    recent_window_days: float


@dataclass(frozen=True)
class DecideConfig:
    max_quarantined_episodes: int


@dataclass(frozen=True)
class QuarantineConfig:
    structure_missing_share: float


@dataclass(frozen=True)
class PollerConfig:
    timeout_seconds: float
    request_time_limit_seconds: float
    max_response_bytes: int
    max_retries: int
    backoff_seconds: float
    max_retry_after_seconds: float
    user_agent: str


@dataclass(frozen=True)
class LiveConfig:
    seed: int
    active_days: float
    active_future_days: float
    active_count: int
    dormant_count: int
    start_local: str
    interval_hours: float
    rounds: int
    launch_check_seconds: int
    late_tolerance_hours: float
    min_complete_rounds: int
    data_dir: str


@dataclass(frozen=True)
class Config:
    health: HealthConfig
    decide: DecideConfig
    quarantine: QuarantineConfig
    poller: PollerConfig
    live: LiveConfig
    host_delay_seconds: dict  # pacing mode name -> seconds between requests to one host


def load_config(path=DEFAULT_PATH):
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return Config(
        health=HealthConfig(**raw["health"]),
        decide=DecideConfig(**raw["decide"]),
        quarantine=QuarantineConfig(**raw["quarantine"]),
        poller=PollerConfig(**raw["poller"]),
        live=LiveConfig(**raw["live"]),
        host_delay_seconds={
            mode: values["host_delay_seconds"] for mode, values in raw["pacing"].items()
        },
    )

from datetime import datetime, timedelta, timezone

import pytest

from fh import db
from fh.config import load_config


def test_schema_creates_and_is_rerunnable(tmp_path):
    path = tmp_path / "t.duckdb"
    con = db.connect(path)
    con.close()
    # Running the schema a second time must not fail or wipe anything.
    con = db.connect(path)
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert {"feeds", "poll_log", "episodes", "episode_guids", "quarantine", "health"} <= tables


def test_times_round_trip_as_utc():
    eastern = timezone(timedelta(hours=-5))
    dt = datetime(2026, 12, 1, 7, 0, tzinfo=eastern)
    stored = db.to_db(dt)
    assert stored == datetime(2026, 12, 1, 12, 0)
    assert db.from_db(stored) == dt


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError):
        db.to_db(datetime(2026, 12, 1))


def test_parse_utc():
    assert db.parse_utc("2026-12-01T12:00:00Z") == datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def test_config_loads():
    cfg = load_config()
    assert cfg.health.stale_multiplier < cfg.health.dead_multiplier
    assert cfg.host_delay_seconds["demo"] == 0.0

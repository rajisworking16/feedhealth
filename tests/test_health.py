"""Health checks: one test per check, every threshold boundary, and the fixtures."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from fh import health
from fh.config import load_config
from fh.demo import run_demo

CFG = load_config().health
AS_OF = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parent.parent
SECOND = timedelta(seconds=1)


def weekly(n, last=AS_OF - timedelta(days=1)):
    return [last - timedelta(days=7 * i) for i in range(n)]


# ---- cadence ----

def test_cadence_is_the_median_gap():
    dates = [AS_OF - timedelta(days=d) for d in (0, 7, 14, 21, 60)]  # gaps 7, 7, 7, 39
    assert health.learn_cadence(dates, 12, 1.0) == 7.0


def test_cadence_uses_only_the_most_recent_window():
    old_monthly = [AS_OF - timedelta(days=100 + 30 * i) for i in range(10)]
    recent_weekly = weekly(5)
    assert health.learn_cadence(old_monthly + recent_weekly, 5, 1.0) == 7.0


def test_cadence_floor_handles_batch_releases():
    same_day = [AS_OF - timedelta(minutes=m) for m in range(5)]
    assert health.learn_cadence(same_day, 12, 1.0) == 1.0


def test_cadence_needs_two_episodes():
    assert health.learn_cadence([AS_OF], 12, 1.0) is None


# ---- freshness: open gap ----

def test_freshness_stale_boundary():
    limit = CFG.stale_multiplier * 7
    at = health.freshness(AS_OF - timedelta(days=limit), AS_OF, 7.0, CFG)
    past = health.freshness(AS_OF - timedelta(days=limit) - SECOND, AS_OF, 7.0, CFG)
    assert at["freshness"] == "FRESH"
    assert past["freshness"] == "STALE"


def test_freshness_dead_boundary_uses_multiplier_when_larger():
    cadence = 30.0  # 6 x 30 = 180 > 45
    limit = CFG.dead_multiplier * cadence
    assert health.freshness(AS_OF - timedelta(days=limit), AS_OF, cadence, CFG)["freshness"] == "STALE"
    assert health.freshness(AS_OF - timedelta(days=limit) - SECOND, AS_OF, cadence, CFG)["freshness"] == "DEAD"


def test_freshness_dead_boundary_uses_floor_for_frequent_shows():
    # Daily show: 6 x 1 day = 6 days, but the floor keeps it from being "dead" in a week.
    assert health.freshness(AS_OF - timedelta(days=10), AS_OF, 1.0, CFG)["freshness"] == "STALE"
    at_floor = AS_OF - timedelta(days=CFG.dead_min_days)
    assert health.freshness(at_floor, AS_OF, 1.0, CFG)["freshness"] == "STALE"
    assert health.freshness(at_floor - SECOND, AS_OF, 1.0, CFG)["freshness"] == "DEAD"


def test_freshness_reports_its_evidence():
    f = health.freshness(AS_OF - timedelta(days=3), AS_OF, 7.0, CFG)
    assert f == {"freshness": "FRESH", "open_gap_days": 3.0, "stale_limit_days": 14.0, "dead_limit_days": 45.0}


# ---- cadence breaks: closed gaps ----

def episodes_with_gap(gap_days, gap_ends_days_ago=20):
    end = AS_OF - timedelta(days=gap_ends_days_ago)
    after = [(end + timedelta(days=7 * i), None) for i in range(3)]
    before = [(end - timedelta(days=gap_days) - timedelta(days=7 * i), None) for i in range(5)]
    return before + after


def test_break_boundary():
    limit = CFG.break_multiplier * 7
    at, _ = health.cadence_breaks(episodes_with_gap(limit), AS_OF, 7.0, CFG)
    past, _ = health.cadence_breaks(episodes_with_gap(limit + 1 / 86400), AS_OF, 7.0, CFG)
    assert at == []
    assert len(past) == 1


def test_break_window_boundary():
    window = CFG.recent_window_days
    inside, _ = health.cadence_breaks(episodes_with_gap(40, gap_ends_days_ago=window), AS_OF, 7.0, CFG)
    outside, _ = health.cadence_breaks(episodes_with_gap(40, gap_ends_days_ago=window + 1), AS_OF, 7.0, CFG)
    assert len(inside) == 1
    assert outside == []


def test_open_gap_is_never_a_break():
    eps = [(d, None) for d in weekly(6, last=AS_OF - timedelta(days=60))]
    breaks, _ = health.cadence_breaks(eps, AS_OF, 7.0, CFG)
    assert breaks == []


def test_season_change_at_a_gap_is_noted():
    end = AS_OF - timedelta(days=10)
    eps = [(end - timedelta(days=40), 1), (end - timedelta(days=47), 1), (end, 2)]
    breaks, _ = health.cadence_breaks(eps, AS_OF, 7.0, CFG)
    assert breaks[0]["note"] == "possible season break: season 1 to 2"


def test_same_timestamp_with_and_without_season_does_not_crash():
    eps = [(AS_OF - timedelta(days=1), None), (AS_OF - timedelta(days=1), 2)]
    health.cadence_breaks(eps, AS_OF, 7.0, CFG)


# ---- nothing reads the clock ----

def test_health_and_decide_never_read_the_clock():
    for name in ("health.py", "decide.py"):
        path = ROOT / "fh" / name
        if not path.exists():
            continue
        text = path.read_text()
        for banned in ("datetime.now", "utcnow", "date.today", "time.time", "time.monotonic"):
            assert banned not in text, f"{name} uses {banned}"


# ---- fixtures: each trips only its own check ----

@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    con, manifest = run_demo(tmp_path_factory.mktemp("demo") / "demo.duckdb")
    return con, manifest


def expected_tripped(spec):
    check = spec["expected_check"]
    if check == "none":
        return []
    return [check.split(":")[0]]


def test_each_fixture_trips_only_its_own_check(demo):
    con, manifest = demo
    last = manifest["rounds"][-1]["run_id"]
    got = dict(con.execute("SELECT feed_id, checks_tripped FROM health WHERE run_id = ?", [last]).fetchall())
    for feed_id, spec in manifest["feeds"].items():
        tripped = got[feed_id].split(",") if got[feed_id] else []
        assert tripped == expected_tripped(spec), feed_id


def test_quarantined_fixtures_have_the_expected_reason(demo):
    con, manifest = demo
    last = manifest["rounds"][-1]["run_id"]
    for feed_id, spec in manifest["feeds"].items():
        if spec["expected_check"].startswith("QUARANTINED:"):
            reason = con.execute("SELECT quarantine_reason FROM health WHERE run_id = ? AND feed_id = ?",
                                 [last, feed_id]).fetchone()[0]
            assert reason == spec["expected_check"].split(":")[1]


def test_bad_episodes_fixture_has_one_row_per_episode_reason(demo):
    con, _ = demo
    rows = con.execute("SELECT reason, COUNT(*) FROM quarantine WHERE feed_id = 'bad_episodes' "
                       "AND run_id = 'demo-r1' GROUP BY reason ORDER BY reason").fetchall()
    assert rows == [("BAD_DATE", 1), ("DUPLICATE_GUID", 2), ("MISSING_ENCLOSURE", 1), ("MISSING_GUID", 1)]


def test_guid_churn_fixture_creates_no_duplicate_episodes(demo):
    con, _ = demo
    assert con.execute("SELECT COUNT(*) FROM episodes WHERE feed_id = 'guid_churn'").fetchone()[0] == 12
    assert con.execute("SELECT COUNT(*), MIN(matched_by), MAX(matched_by) FROM guid_churn "
                       "WHERE feed_id = 'guid_churn'").fetchone() == (12, "enclosure", "enclosure")


def test_fetch_failure_is_never_rated_stale_or_dead(demo):
    con, manifest = demo
    for r in manifest["rounds"]:
        row = con.execute("SELECT freshness, fetch_error FROM health WHERE run_id = ? AND feed_id = 'fetch_fails'",
                          [r["run_id"]]).fetchone()
        assert row == (None, "HTTP_404")


def test_cadence_break_fixture_notes_the_season_change(demo):
    con, _ = demo
    breaks = json.loads(con.execute("SELECT breaks FROM health WHERE run_id = 'demo-r3' "
                                    "AND feed_id = 'cadence_break'").fetchone()[0])
    assert [(b["gap_days"], b["note"]) for b in breaks] == [(35.0, "possible season break: season 1 to 2")]


def test_short_history_boundary(demo):
    # Raising min_episodes by one turns a healthy 10-episode feed into SHORT_HISTORY.
    con, _ = demo
    base = load_config()
    h_at = health.evaluate_feed(con, replace(base, health=replace(base.health, min_episodes=10)),
                                "demo-r3", "completed", AS_OF)
    h_over = health.evaluate_feed(con, replace(base, health=replace(base.health, min_episodes=11)),
                                  "demo-r3", "completed", AS_OF)
    assert not h_at["short_history"]
    assert h_over["short_history"] and h_over["freshness"] is None


def test_churn_window_boundary(demo):
    con, _ = demo
    base = load_config()
    observed = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)  # round 2's as_of
    window = base.health.recent_window_days
    at_edge = health.evaluate_feed(con, base, "demo-r3", "guid_churn", observed + timedelta(days=window))
    past_edge = health.evaluate_feed(con, base, "demo-r3", "guid_churn", observed + timedelta(days=window) + SECOND)
    assert at_edge["churn_count"] == 12
    assert past_edge["churn_count"] == 0


def test_demo_twice_gives_identical_tables(tmp_path):
    tables = ["feeds", "catalogue_changes", "feed_state", "episodes", "episode_guids", "guid_churn",
              "quarantine", "health", "decisions"]

    def dump(con):
        return {t: con.execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall() for t in tables}

    first, _ = run_demo(tmp_path / "a.duckdb")
    second, _ = run_demo(tmp_path / "b.duckdb")
    assert dump(first) == dump(second)
    # poll_log has the server's random port in its url column, so compare everything else.
    cols = "run_id, feed_id, round, status, outcome, bytes_downloaded, got_etag, body_sha256, same_body"
    q = f"SELECT {cols} FROM poll_log ORDER BY ALL"
    assert first.execute(q).fetchall() == second.execute(q).fetchall()

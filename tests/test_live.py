"""The live run's schedule, rounds and metrics, against the local fixture server only."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from fh import live, poller
from fh.config import load_config
from fh.fixture_server import FixtureServer, Route
from helpers import weekly

BASE = load_config()
UTC = timezone.utc
HOUR = timedelta(hours=1)


# ---- schedule ----

def test_planned_times_follow_local_start_every_six_hours():
    tz = ZoneInfo("Europe/Berlin")  # any fixed zone; the run uses the machine's own
    planned = live.planned_times(BASE.live, tz)
    assert len(planned) == 12
    assert planned[0] == datetime(2026, 12, 23, 23, tzinfo=UTC)  # 2026-12-24 00:00 in UTC+1
    assert all(b - a == 6 * HOUR for a, b in zip(planned, planned[1:]))
    assert planned[-1].astimezone(tz) == datetime(2026, 12, 26, 18, tzinfo=tz)


PLANNED = [datetime(2027, 1, 11, tzinfo=UTC) + 6 * HOUR * i for i in range(12)]
TOL = 3 * HOUR


def test_nothing_before_round_one():
    assert live.resolve(PLANNED[0] - timedelta(seconds=1), PLANNED, {}, TOL) == ([], None, "before round 1")


def test_on_time_and_late_rounds_run():
    assert live.resolve(PLANNED[0], PLANNED, {}, TOL)[1] == 1
    assert live.resolve(PLANNED[0] + TOL, PLANNED, {}, TOL)[1] == 1  # the limit itself is still in time


def test_past_the_late_limit_is_missed_not_run():
    missed, run, _ = live.resolve(PLANNED[0] + TOL + timedelta(seconds=1), PLANNED, {}, TOL)
    assert (missed, run) == ([1], None)


def test_earlier_unrun_rounds_are_marked_missed_never_filled_in():
    # Asleep from before round 2 until just after round 4.
    missed, run, _ = live.resolve(PLANNED[3] + HOUR, PLANNED, {1: "done"}, TOL)
    assert (missed, run) == ([2, 3], 4)


def test_a_round_runs_once():
    assert live.resolve(PLANNED[0] + HOUR, PLANNED, {1: "done"}, TOL)[1] is None
    assert live.resolve(PLANNED[0] + HOUR, PLANNED, {1: "started"}, TOL)[1] is None


def test_nothing_after_the_last_round():
    statuses = {n: "done" for n in range(1, 13)}
    assert live.resolve(PLANNED[-1] + 30 * HOUR, PLANNED, statuses, TOL)[1] is None


# ---- rounds end to end, local server only ----

def write_sample(path, feeds):
    sample = {"dump": {"file": "test.db", "sha256": "0" * 64, "date": "2027-01-05"}, "seed": 1,
              "counts": {"active_pool": 3, "dormant_pool": 2}, "feeds": feeds}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sample))


@pytest.fixture
def run(tmp_path):
    cfg = replace(BASE, host_delay_seconds={"live": 0, "demo": 0},
                  live=replace(BASE.live, data_dir=str(tmp_path / "live"), start_local="2027-01-11T00:00",
                               rounds=6, min_complete_rounds=4))
    with FixtureServer() as server, poller.make_client(cfg.poller) as client:
        server.set_routes({
            "/a1": Route(body=weekly(8), etag='"a1"'),
            "/a2": Route(body=weekly(8)),
            "/a3": Route(body=b"<html>not a feed</html>"),
            "/d1": Route(body=weekly(8), etag='"d1"'),
            "/d2": Route(status=404),
        })
        feeds = [{"feed_id": f, "url": server.url(f"/{f}"), "group": "active" if f.startswith("a") else "dormant"}
                 for f in ("a1", "a2", "a3", "d1", "d2")]
        write_sample(tmp_path / "live" / "sample.json", feeds)

        def call(now):
            return live.poll_once(cfg, tmp_path, now, UTC, client=client, log=lambda *_: None)

        yield cfg, tmp_path, call


def db(cfg, root):
    return live.connect(live.paths(root, cfg.live)["db"])


def test_rounds_late_and_missed_end_to_end(run):
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    assert call(planned[0] - HOUR) == "before round 1"
    assert call(planned[0] + timedelta(minutes=1)) == "ran round 1"
    assert call(planned[0] + timedelta(minutes=2)) == "round 1 already done"
    assert call(planned[1] + 2 * HOUR) == "ran round 2"                       # late, inside the limit
    assert call(planned[2] + 4 * HOUR) == "round 3 is past the late limit"    # missed
    assert call(planned[4] + timedelta(minutes=5)) == "ran round 5"           # round 4 slept through
    con = db(cfg, root)
    rows = con.execute("SELECT round, status, first_arm FROM live_rounds ORDER BY round").fetchall()
    assert rows == [(1, "done", "conditional"), (2, "done", "naive"), (3, "missed", None),
                    (4, "missed", None), (5, "done", "conditional")]
    # Missed rounds sent nothing.
    assert con.execute("SELECT DISTINCT run_id FROM poll_log ORDER BY 1").fetchall() == [
        ("live-r01",), ("live-r02",), ("live-r05",)]
    # as_of is the real start time, not the planned one.
    as_of = con.execute("SELECT DISTINCT as_of FROM poll_log WHERE run_id = 'live-r02'").fetchone()[0]
    assert as_of == (planned[1] + 2 * HOUR).replace(tzinfo=None)


CHECK = timedelta(seconds=BASE.live.launch_check_seconds)


def test_a_check_every_five_minutes_runs_each_round_once():
    # launchd starts `fh poll --live` every launch_check_seconds. Across the
    # whole schedule, each round must be run by exactly one of those calls.
    statuses, ran = {}, []
    now = PLANNED[0] - HOUR
    while now <= PLANNED[-1] + 4 * HOUR:
        missed, to_run, _ = live.resolve(now, PLANNED, statuses, TOL)
        statuses.update({n: "missed" for n in missed})
        if to_run is not None:
            statuses[to_run] = "done"
            ran.append((to_run, now))
        now += CHECK
    assert [n for n, _ in ran] == list(range(1, 13))
    # Each ran within one check of its planned time.
    assert all(timedelta(0) <= at - PLANNED[n - 1] < CHECK for n, at in ran)


def test_repeated_checks_run_each_round_once_end_to_end(run):
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    now, results = planned[0] - timedelta(minutes=12), []
    while now <= planned[1] + 4 * HOUR:
        results.append(call(now))
        now += CHECK
    assert results.count("ran round 1") == 1
    assert results.count("ran round 2") == 1
    assert results[0] == "before round 1"
    assert "round 1 already done" in results and "round 2 already done" in results
    con = db(cfg, root)
    assert con.execute("SELECT round, status FROM live_rounds ORDER BY round").fetchall() == [
        (1, "done"), (2, "done")]
    assert con.execute("SELECT DISTINCT run_id FROM poll_log ORDER BY 1").fetchall() == [
        ("live-r01",), ("live-r02",)]


def test_a_check_after_a_restart_runs_a_round_under_three_hours_late(run):
    # Round 1 runs, then the Mac is shut down through round 2's planned time.
    # The first call after the restart is the one RunAtLoad makes at login.
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    assert call(planned[0] + timedelta(minutes=1)) == "ran round 1"
    back = planned[1] + 2 * HOUR + timedelta(minutes=55)
    assert call(back) == "ran round 2"
    assert call(back + CHECK) == "round 2 already done"
    con = db(cfg, root)
    assert con.execute("SELECT started_at FROM live_rounds WHERE round = 2").fetchone()[0] == back.replace(tzinfo=None)


def test_a_check_after_a_restart_past_the_late_limit_records_a_miss(run):
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    call(planned[0])
    assert call(planned[1] + 3 * HOUR + timedelta(minutes=1)) == "round 2 is past the late limit"
    con = db(cfg, root)
    assert con.execute("SELECT DISTINCT run_id FROM poll_log ORDER BY 1").fetchall() == [("live-r01",)]


def test_a_different_sample_is_refused(run):
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    call(planned[0])
    path = live.paths(root, cfg.live)["sample"]
    sample = json.loads(path.read_text())
    sample["feeds"][0]["url"] += "?other"
    path.write_text(json.dumps(sample))
    with pytest.raises(RuntimeError, match="different sample"):
        call(planned[1])


def end(cfg):
    """A time after the last round's late limit."""
    return live.planned_times(cfg.live, UTC)[-1] + 4 * HOUR


def finish(run, rounds):
    cfg, root, call = run
    planned = live.planned_times(cfg.live, UTC)
    for n in rounds:
        call(planned[n - 1] + timedelta(minutes=1))
    return db(cfg, root), cfg


def test_groups_are_measured_apart_and_never_pooled(run):
    con, cfg = finish(run, [1, 2, 3, 4])
    m = live.live_metrics(con, cfg, UTC, now=end(cfg))["live"]
    assert m["active"]["feeds_polled"] == 3 and m["dormant"]["feeds_polled"] == 2
    assert m["active"]["requests_conditional"] == 12 and m["dormant"]["requests_conditional"] == 8
    assert m["dormant"]["byte_pairs_excluded_by_reason"] == {"conditional HTTP_404": 4, "naive HTTP_404": 4}
    # a3 sends no validator, so each round's 200 is a new payload, quarantined again.
    assert m["active"]["quarantine_rows_by_reason"] == {"UNPARSEABLE": 4}
    assert "sla_breaches" in m["active"] and "sla_breaches_by_feed" not in m["active"]
    assert m["run"]["feeds_by_group"] == {"active": 3, "dormant": 2}


def test_headline_comes_from_the_active_group_only_when_enough_rounds_finish(run):
    con, cfg = finish(run, [1, 2, 3, 4])
    m = live.live_metrics(con, cfg, UTC, now=end(cfg))["live"]
    assert m["run"]["status"] == "complete"
    assert m["headline"]["group"] == "active"
    assert m["headline"]["bytes_saved_share"] == m["active"]["bytes_saved_share"]


def test_too_few_rounds_is_incomplete_with_no_headline(run):
    con, cfg = finish(run, [1, 2, 3])
    m = live.live_metrics(con, cfg, UTC, now=end(cfg))["live"]
    assert m["run"]["status"] == "incomplete" and not m["run"]["headline_allowed"]
    assert m["headline"] is None


def test_a_round_that_never_finished_is_left_out(run):
    con, cfg = finish(run, [1, 2])
    # Pretend round 2 crashed after its requests were logged.
    con.execute("UPDATE live_rounds SET status = 'started' WHERE round = 2")
    m = live.live_metrics(con, cfg, UTC, now=end(cfg))["live"]
    assert m["run"]["rounds_completed"] == 1 and m["run"]["rounds_started_not_finished"] == 1
    assert m["active"]["requests_conditional"] == 3


def test_rounds_never_recorded_count_as_missed_once_past_the_late_limit(run):
    cfg, root, call = run
    con, cfg = finish(run, [1, 2])
    planned = live.planned_times(cfg.live, UTC)
    # The Mac stayed asleep from round 3 on and no later call ran, so rounds 3
    # to 6 have no row in live_rounds.
    assert [r[0] for r in con.execute("SELECT round FROM live_rounds").fetchall()] == [1, 2]
    r = live.live_metrics(con, cfg, UTC, now=planned[-1] + 4 * HOUR)["live"]["run"]
    assert (r["rounds_completed"], r["rounds_missed"], r["missed_rounds"]) == (2, 4, [3, 4, 5, 6])
    assert r["rounds_not_yet_decided"] == 0
    assert r["status"] == "incomplete" and not r["headline_allowed"]


def test_a_round_still_inside_its_late_limit_is_not_missed_yet(run):
    con, cfg = finish(run, [1, 2])
    planned = live.planned_times(cfg.live, UTC)
    r = live.live_metrics(con, cfg, UTC, now=planned[2] + HOUR)["live"]["run"]
    assert r["missed_rounds"] == [] and r["rounds_not_yet_decided"] == 4
    assert r["status"] == "in progress" and not r["headline_allowed"]
    assert r["status_by_round"] == {"1": "done", "2": "done", "3": "due", "4": "not yet due",
                                    "5": "not yet due", "6": "not yet due"}


def test_first_arm_is_listed_for_every_round_with_its_local_time(run):
    con, cfg = finish(run, [1, 2])
    planned = live.planned_times(cfg.live, UTC)
    r = live.live_metrics(con, cfg, UTC, now=planned[-1] + 4 * HOUR)["live"]["run"]
    assert r["first_arm_by_round"] == {"1": "conditional", "2": "naive", "3": "conditional",
                                       "4": "naive", "5": "conditional", "6": "naive"}
    assert r["planned_local_time_by_round"] == {"1": "00:00", "2": "06:00", "3": "12:00", "4": "18:00",
                                                "5": "00:00", "6": "06:00"}


def test_live_metrics_name_no_feed(run):
    con, cfg = finish(run, [1, 2, 3, 4])
    data = live.live_metrics(con, cfg, UTC, now=end(cfg))
    live.check_no_feed_named(data, con)  # passes
    text = json.dumps(data)
    for feed_id, url in con.execute("SELECT feed_id, url FROM live_sample").fetchall():
        assert url not in text
    leaky = json.loads(text)
    leaky["live"]["active"]["oops"] = {"a1": 1}
    with pytest.raises(RuntimeError, match="name a sampled feed"):
        live.check_no_feed_named(leaky, con)


def test_run_dates_are_dates_only(run):
    con, cfg = finish(run, [1])
    r = live.live_metrics(con, cfg, UTC, now=end(cfg))["live"]["run"]
    assert (r["start_date"], r["end_date"]) == ("2027-01-11", "2027-01-12")
    assert "T" not in json.dumps({k: r[k] for k in ("start_date", "end_date", "dump_date")})


# ---- the sample record in LIVE_PLAN.md, and the check before publishing ----

PLAN = "# Live run plan\n\nRules.\n"


def plan_and_sample(run, tmp_path):
    cfg, root, _ = run
    plan = tmp_path / "LIVE_PLAN.md"
    plan.write_text(PLAN)
    return plan, live.paths(root, cfg.live)["sample"]


def test_record_holds_dump_date_hashes_and_counts_but_no_feed(run, tmp_path):
    import hashlib

    plan, sample_path = plan_and_sample(run, tmp_path)
    live.write_record(plan, sample_path)
    text = plan.read_text()
    assert text.startswith(PLAN)  # the rules above are left alone
    assert live.recorded_sample_sha256(plan) == hashlib.sha256(sample_path.read_bytes()).hexdigest()
    assert "2027-01-05" in text and "0" * 64 in text  # dump date and dump SHA-256
    assert "active_pool" in text and "dormant_pool" in text
    import re

    for f in json.loads(sample_path.read_text())["feeds"]:
        assert f["url"] not in text
        # Whole tokens only: a short id like a3 can turn up inside a hex hash.
        assert not re.search(rf"(?<![0-9A-Za-z]){re.escape(f['feed_id'])}(?![0-9A-Za-z])", text)


def test_record_is_written_once(run, tmp_path):
    plan, sample_path = plan_and_sample(run, tmp_path)
    live.write_record(plan, sample_path)
    with pytest.raises(RuntimeError, match="already"):
        live.write_record(plan, sample_path)


def test_metrics_are_not_written_unless_the_sample_matches_its_record(run, tmp_path):
    cfg, root, call = run
    plan, sample_path = plan_and_sample(run, tmp_path)
    con, cfg = finish(run, [1, 2, 3, 4])
    out = tmp_path / "metrics_live.json"

    with pytest.raises(RuntimeError, match="no sample record"):
        live.publish_metrics(con, cfg, plan, sample_path, UTC, end(cfg), out)
    live.write_record(plan, sample_path)
    sample_path.write_text(sample_path.read_text() + " ")  # changed after it was recorded
    with pytest.raises(RuntimeError, match="does not match"):
        live.publish_metrics(con, cfg, plan, sample_path, UTC, end(cfg), out)
    assert not out.exists()

    sample_path.write_text(sample_path.read_text()[:-1])  # back as recorded
    data = live.publish_metrics(con, cfg, plan, sample_path, UTC, end(cfg), out)
    assert json.loads(out.read_text()) == data


@pytest.mark.parametrize("change", [
    "UPDATE live_sample SET url = url || '?other' WHERE feed_id = 'a1'",
    "UPDATE live_sample SET grp = 'dormant' WHERE feed_id = 'a1'",
    "UPDATE live_sample SET feed_id = 'a9' WHERE feed_id = 'a1'",
    "DELETE FROM live_sample WHERE feed_id = 'd2'",
    "INSERT INTO live_sample VALUES ('x1', 'http://127.0.0.1:1/x1', 'active')",
])
def test_metrics_are_not_written_if_the_database_holds_a_different_sample(run, tmp_path, change):
    plan, sample_path = plan_and_sample(run, tmp_path)
    con, cfg = finish(run, [1, 2, 3, 4])
    live.write_record(plan, sample_path)
    con.execute(change)  # sample.json still matches its recorded hash; the database doesn't match it
    out = tmp_path / "metrics_live.json"
    with pytest.raises(RuntimeError, match="live database holds a different sample"):
        live.publish_metrics(con, cfg, plan, sample_path, UTC, end(cfg), out)
    assert not out.exists()

"""Decision rules: one test per outcome, each NOT_RATED reason, and the fixtures."""

import itertools
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from fh import decide
from fh.config import load_config
from fh.demo import run_demo

CFG = load_config()
AS_OF = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def healthy(**changes):
    """A health row that passes every check. Tests change one thing at a time."""
    h = {
        "run_id": "r1", "feed_id": "f", "as_of": AS_OF,
        "fetch_failed": False, "fetch_error": None, "quarantined": False, "quarantine_reason": None,
        "episodes_quarantined": 0, "complete": False, "episode_count": 12, "short_history": False,
        "last_episode_at": AS_OF - timedelta(days=3), "cadence_days": 7.0, "open_gap_days": 3.0,
        "stale_limit_days": 14.0, "dead_limit_days": 45.0, "freshness": "FRESH", "break_limit_days": 21.0,
        "breaks": [], "churn_count": 0, "churn_events": [],
        "last_accepted_at": AS_OF - timedelta(days=1), "history_basis": "current",
    }
    h.update(changes)
    return h


BREAK = {"from": "2026-10-01T00:00:00+00:00", "to": "2026-11-05T00:00:00+00:00", "gap_days": 35.0, "note": None}
CHURN = [{"episode_id": 1, "old_guid": "a", "new_guid": "b", "matched_by": "enclosure", "run_id": "r0",
          "observed_at": "2026-12-02T12:00:00+00:00"}]


def call(h, cfg=CFG):
    return decide.outcome_for(h, cfg)


# ---- one test per outcome ----

def test_promote_when_everything_passes():
    assert call(healthy()) == ("PROMOTE", [])


def test_drop_when_dead():
    assert call(healthy(freshness="DEAD", open_gap_days=93.0)) == ("DROP", ["DEAD"])


def test_stale_is_renew_with_watch_stale():
    assert call(healthy(freshness="STALE", open_gap_days=21.0)) == ("RENEW", ["STALE"])


def test_cadence_break_is_renew():
    assert call(healthy(breaks=[BREAK])) == ("RENEW", ["CADENCE_BREAK"])


def test_guid_churn_is_renew():
    assert call(healthy(churn_count=1, churn_events=CHURN)) == ("RENEW", ["GUID_CHURN"])


def test_quarantined_episodes_are_renew():
    assert call(healthy(episodes_quarantined=1)) == ("RENEW", ["EPISODES_QUARANTINED"])


def test_quarantined_episode_limit_comes_from_config():
    loose = replace(CFG, decide=replace(CFG.decide, max_quarantined_episodes=1))
    assert call(healthy(episodes_quarantined=1), loose) == ("PROMOTE", [])
    assert call(healthy(episodes_quarantined=2), loose) == ("RENEW", ["EPISODES_QUARANTINED"])


def test_renew_lists_every_watch_flag_in_order():
    h = healthy(freshness="STALE", breaks=[BREAK], churn_count=1, churn_events=CHURN, episodes_quarantined=3)
    assert call(h) == ("RENEW", ["STALE", "CADENCE_BREAK", "GUID_CHURN", "EPISODES_QUARANTINED"])


def test_renew_is_never_without_flags():
    # Every combination of the rated checks: a RENEW always names its problem.
    for fresh, brk, churn, bad in itertools.product(["FRESH", "STALE"], [[], [BREAK]], [0, 1], [0, 1]):
        outcome, flags = call(healthy(freshness=fresh, breaks=brk, churn_count=churn, episodes_quarantined=bad))
        assert outcome in ("PROMOTE", "RENEW")
        assert bool(flags) == (outcome == "RENEW")


# ---- NOT_RATED: one test per reason ----

def test_not_rated_fetch_failed():
    assert call(healthy(fetch_failed=True, fetch_error="HTTP_404")) == ("NOT_RATED", ["FETCH_FAILED"])


def test_not_rated_quarantined():
    assert call(healthy(quarantined=True, quarantine_reason="UNPARSEABLE")) == ("NOT_RATED", ["QUARANTINED"])


def test_not_rated_show_complete():
    assert call(healthy(complete=True)) == ("NOT_RATED", ["SHOW_COMPLETE"])


def test_not_rated_short_history():
    assert call(healthy(short_history=True, freshness=None)) == ("NOT_RATED", ["SHORT_HISTORY"])


def test_not_rated_lists_every_reason_in_order():
    h = healthy(short_history=True, complete=True, quarantined=True, fetch_failed=True, freshness=None)
    assert call(h) == ("NOT_RATED", ["FETCH_FAILED", "QUARANTINED", "SHOW_COMPLETE", "SHORT_HISTORY"])


def test_not_rated_wins_over_dead():
    # First match wins: a failed fetch never turns into a DROP.
    assert call(healthy(fetch_failed=True, freshness="DEAD")) == ("NOT_RATED", ["FETCH_FAILED"])


def test_missing_freshness_without_a_reason_is_an_error():
    with pytest.raises(ValueError):
        call(healthy(freshness=None))


# ---- labels and evidence ----

def test_labels():
    assert decide.label("PROMOTE", []) == "PROMOTE"
    assert decide.label("RENEW", ["STALE", "GUID_CHURN"]) == "RENEW, WATCH: STALE, GUID_CHURN"
    assert decide.label("DROP", ["DEAD"]) == "DROP: DEAD"
    assert decide.label("NOT_RATED", ["QUARANTINED"]) == "NOT_RATED: QUARANTINED"


def test_every_evidence_record_has_check_observed_threshold_dates():
    h = healthy(freshness="STALE", breaks=[BREAK], churn_count=1, churn_events=CHURN, episodes_quarantined=1)
    records = decide.evidence(h, CFG)
    assert [r["check"] for r in records] == [
        "SHORT_HISTORY", "FRESHNESS", "CADENCE_BREAK", "GUID_CHURN", "EPISODES_QUARANTINED"]
    for r in records:
        assert {"check", "observed", "threshold", "dates"} <= set(r)
    fresh = records[1]
    assert fresh["observed"] == {"state": "STALE", "open_gap_days": 3.0}
    assert fresh["threshold"]["stale_limit_days"] == 14.0
    assert fresh["dates"]["as_of"] == AS_OF.isoformat()
    churn = records[3]
    assert churn["dates"]["first_seen"] == "2026-12-02T12:00:00+00:00"


def test_history_after_quarantine_is_last_known_with_its_date():
    accepted = AS_OF - timedelta(days=2)
    h = healthy(quarantined=True, quarantine_reason="STRUCTURE_CHANGED", history_basis="last_known",
                last_accepted_at=accepted)
    fresh = next(r for r in decide.evidence(h, CFG) if r["check"] == "FRESHNESS")
    assert fresh["basis"] == "last known"
    assert fresh["payload_accepted_at"] == accepted.isoformat()


def test_previous_call_is_kept_only_for_not_rated():
    prev = ("PROMOTE", AS_OF - timedelta(days=2))
    rated = decide.decide(healthy(), CFG, previous=prev)
    assert rated["previous_label"] is None
    unrated = decide.decide(healthy(quarantined=True, quarantine_reason="UNPARSEABLE"), CFG, previous=prev)
    assert unrated["label"] == "NOT_RATED: QUARANTINED"
    assert (unrated["previous_label"], unrated["previous_as_of"]) == prev


# ---- the fixtures ----

@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return run_demo(tmp_path_factory.mktemp("demo") / "demo.duckdb")


def test_each_fixture_gets_its_expected_decision(demo):
    con, manifest = demo
    last = manifest["rounds"][-1]["run_id"]
    got = {f: (o, flags.split(",") if flags else [])
           for f, o, flags in con.execute("SELECT feed_id, outcome, flags FROM decisions WHERE run_id = ?",
                                          [last]).fetchall()}
    for feed_id, spec in manifest["feeds"].items():
        want = spec["expected_decision"]
        assert got[feed_id] == (want["outcome"], want["flags"]), feed_id


def test_structure_changed_shows_previous_promote_not_a_current_one(demo):
    con, _ = demo
    rows = con.execute("SELECT run_id, label, previous_label, previous_as_of, evidence FROM decisions "
                       "WHERE feed_id = 'structure_changed' ORDER BY run_id").fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [
        ("demo-r1", "PROMOTE", None),
        ("demo-r2", "NOT_RATED: QUARANTINED", "PROMOTE"),
        ("demo-r3", "NOT_RATED: QUARANTINED", "PROMOTE"),
    ]
    assert rows[2][3] == datetime(2026, 12, 1, 12)
    fresh = next(r for r in json.loads(rows[2][4]) if r["check"] == "FRESHNESS")
    assert fresh["basis"] == "last known" and fresh["payload_accepted_at"].startswith("2026-12-01")


def test_guid_churn_is_still_renew_after_a_304(demo):
    con, _ = demo
    rows = con.execute("SELECT p.outcome, d.label FROM decisions d JOIN poll_log p USING (run_id, feed_id) "
                       "WHERE feed_id = 'guid_churn' ORDER BY run_id").fetchall()
    assert rows == [("OK", "PROMOTE"), ("OK", "RENEW, WATCH: GUID_CHURN"),
                    ("NOT_MODIFIED", "RENEW, WATCH: GUID_CHURN")]


def test_no_renew_without_flags_in_the_demo(demo):
    con, _ = demo
    assert con.execute("SELECT COUNT(*) FROM decisions WHERE outcome = 'RENEW' "
                       "AND (flags IS NULL OR flags = '' OR label NOT LIKE 'RENEW, WATCH: %')").fetchone()[0] == 0


# ---- Gate 1 items 2 and 3 ----

def test_season_aligned_break_still_blocks_promote_and_keeps_its_note():
    season_break = dict(BREAK, note="possible season break: season 1 to 2")
    d = decide.decide(healthy(breaks=[season_break]), CFG)
    assert d["label"] == "RENEW, WATCH: CADENCE_BREAK"
    record = next(r for r in d["evidence"] if r["check"] == "CADENCE_BREAK")
    assert record["observed"]["gaps"][0]["note"] == "possible season break: season 1 to 2"


def test_cadence_break_fixture_decision_carries_the_season_note(demo):
    con, _ = demo
    label, evidence = con.execute("SELECT label, evidence FROM decisions WHERE run_id = 'demo-r3' "
                                  "AND feed_id = 'cadence_break'").fetchone()
    assert label == "RENEW, WATCH: CADENCE_BREAK"
    record = next(r for r in json.loads(evidence) if r["check"] == "CADENCE_BREAK")
    assert [g["note"] for g in record["observed"]["gaps"]] == ["possible season break: season 1 to 2"]


def test_failed_fetch_is_not_rated_for_that_round_and_shows_the_last_rated_call():
    from fh import health, poller
    from fh.fixture_server import FixtureServer
    from helpers import Harness, weekly

    with FixtureServer() as server, poller.make_client(CFG.poller) as client:
        hn = Harness(server, client, CFG)

        def round_call(body, status=200):
            hn.poll(body, status=status)
            health.evaluate_run(hn.con, CFG, f"r{hn.round}", hn.as_of, ["f"])
            return decide.decide_run(hn.con, CFG, f"r{hn.round}")[0]

        first = round_call(weekly(6))
        failed = round_call(b"", status=404)
        back = round_call(weekly(6))

    assert first["label"] == "PROMOTE"
    assert failed["label"] == "NOT_RATED: FETCH_FAILED"
    assert (failed["previous_label"], failed["previous_as_of"]) == ("PROMOTE", first["as_of"])
    # Only that round: the next good fetch is rated again, with no previous attached.
    assert back["label"] == "PROMOTE" and back["previous_label"] is None

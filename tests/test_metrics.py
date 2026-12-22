"""metrics.json: the numbers, derived by hand from the fixtures, and reruns."""

import json

import pytest

from fh import metrics


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return metrics.demo_metrics(tmp_path_factory.mktemp("m") / "demo.duckdb")["demo"]


def test_request_counts_and_hit_rates(demo):
    # 14 feeds x 3 rounds. Round 1 sends no validators. In rounds 2 and 3, 12
    # feeds send one (no_validators sends none, fetch_fails never got one).
    assert demo["requests_conditional"] == demo["requests_naive"] == 42
    assert demo["requests_with_validator"] == 24
    # 304s: the 24, minus healthy_daily and ignores_conditional in both rounds,
    # and guid_churn and structure_changed in round 2, which changed.
    assert demo["not_modified_304"] == 18
    assert demo["hit_rate_of_requests_with_validator"] == 0.75
    assert demo["hit_rate_of_all_requests"] == round(18 / 42, 4)
    assert demo["parses_skipped"] == 18
    assert demo["same_body_200_despite_validator"] == 2  # ignores_conditional, rounds 2 and 3
    assert demo["feeds_sending_no_validators"] == 1


def test_conditional_arm_downloads_fewer_bytes(demo):
    assert demo["bytes_conditional"] < demo["bytes_naive"]
    # Round 1 is identical in both arms, so the gap is all in later rounds.
    assert (demo["bytes_naive"] - demo["bytes_conditional"]
            == demo["bytes_naive_after_first_round"] - demo["bytes_conditional_after_first_round"])


def test_quarantine_breaches_and_decisions(demo):
    assert demo["quarantine_rows_by_reason"] == {"BAD_DATE": 1, "DUPLICATE_GUID": 2, "MISSING_ENCLOSURE": 1,
                                                 "MISSING_GUID": 1, "STRUCTURE_CHANGED": 1, "UNPARSEABLE": 1}
    assert demo["sla_breaches_by_feed"] == {"dead": {"DEAD": [1, 2, 3]}, "stale": {"STALE": [1, 2, 3]}}
    assert demo["decisions_by_outcome"] == {"PROMOTE": 4, "RENEW": 4, "DROP": 1, "NOT_RATED": 5}
    assert demo["kept_from_promote_only_by_quarantined_episodes"] == 1  # bad_episodes


def test_metrics_hold_no_timestamps_ports_or_durations(demo):
    text = json.dumps(demo)
    assert "127.0.0.1" not in text and "localhost" not in text
    assert not any(k.endswith(("_seconds", "_ms", "duration")) for k in demo)


def test_two_runs_write_identical_files(tmp_path):
    a = metrics.write_json(metrics.demo_metrics(tmp_path / "a.duckdb"), tmp_path / "a.json")
    b = metrics.write_json(metrics.demo_metrics(tmp_path / "b.duckdb"), tmp_path / "b.json")
    assert a.read_bytes() == b.read_bytes()


def test_fmt():
    assert metrics.fmt("demo.bytes_saved_share", 0.442) == "44.2%"
    assert metrics.fmt("demo.bytes_naive", 134888) == "134,888"
    assert metrics.fmt("demo.x", None) == "n/a"

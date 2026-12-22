"""Turn stored poll logs, health and decisions into the numbers the README reports.

Conditional GET saves bytes and parsing. It does not reduce the number of
requests: both arms send one request per feed per round. So nothing here
reports "request savings".

Every measure is taken over a scope of feeds. The demo uses all of them. The
live run measures its active and dormant groups separately and never pools
them.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_METRICS = ROOT / "reports" / "metrics.json"
LIVE_METRICS = ROOT / "reports" / "metrics_live.json"

IN_SCOPE = ("feed_id IN (SELECT feed_id FROM metric_scope) "
            "AND run_id IN (SELECT run_id FROM metric_runs)")

# A feed-round's bytes are compared only when both arms got a complete, valid
# response: 200 or 304 for the conditional arm, 200 for the naive arm.
VALID_CONDITIONAL = "p.status IN (200, 304) AND p.outcome <> 'FETCH_FAILED'"
VALID_NAIVE = "n.status = 200 AND n.outcome = 'OK'"


def _ratio(numerator, denominator):
    # Rounded so the same input always gives the same JSON text.
    return None if not denominator else round(numerator / denominator, 4)


def set_scope(con, feed_ids=None, run_ids=None):
    """Measure only these feeds and runs from now on. None means every one polled."""
    con.execute("CREATE OR REPLACE TEMP TABLE metric_scope (feed_id TEXT)")
    con.execute("CREATE OR REPLACE TEMP TABLE metric_runs (run_id TEXT)")
    if feed_ids is None:
        con.execute("INSERT INTO metric_scope SELECT DISTINCT feed_id FROM poll_log")
    else:
        con.executemany("INSERT INTO metric_scope VALUES (?)", [[f] for f in sorted(feed_ids)])
    if run_ids is None:
        con.execute("INSERT INTO metric_runs SELECT DISTINCT run_id FROM poll_log")
    else:
        con.executemany("INSERT INTO metric_runs VALUES (?)", [[r] for r in sorted(run_ids)])


def _ensure_scope(con):
    exists = con.execute("SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = 'metric_scope' "
                         "AND temporary").fetchone()[0]
    if not exists:
        set_scope(con)


def _failure(status, outcome, error):
    return error or (f"HTTP_{status}" if status is not None else outcome)


def paired_bytes(con):
    """Bytes for both arms over valid pairs, and what was left out and why.

    A pair where both arms failed counts once in excluded_pairs and once under
    each arm's reason.
    """
    rows = con.execute(f"""
        SELECT p.round, p.bytes_downloaded, n.bytes_downloaded,
               {VALID_CONDITIONAL} AS ok_c, {VALID_NAIVE} AS ok_n,
               p.status, p.outcome, p.error, n.status, n.outcome, n.error
        FROM poll_log p JOIN naive_poll_log n USING (run_id, feed_id)
        WHERE p.feed_id IN (SELECT feed_id FROM metric_scope) AND p.run_id IN (SELECT run_id FROM metric_runs)
        ORDER BY p.run_id, p.feed_id
    """).fetchall()
    first_round = min((r[0] for r in rows), default=None)
    totals = {"pairs": 0, "cond": 0, "naive": 0, "cond_later": 0, "naive_later": 0}
    excluded, reasons = 0, {}
    for (round_no, cond_bytes, naive_bytes, ok_c, ok_n, c_status, c_outcome, c_error,
         n_status, n_outcome, n_error) in rows:
        if ok_c and ok_n:
            totals["pairs"] += 1
            totals["cond"] += cond_bytes
            totals["naive"] += naive_bytes
            if round_no != first_round:
                totals["cond_later"] += cond_bytes
                totals["naive_later"] += naive_bytes
            continue
        excluded += 1
        if not ok_c:
            key = f"conditional {_failure(c_status, c_outcome, c_error)}"
            reasons[key] = reasons.get(key, 0) + 1
        if not ok_n:
            key = f"naive {_failure(n_status, n_outcome, n_error)}"
            reasons[key] = reasons.get(key, 0) + 1
    return {
        "byte_pairs_compared": totals["pairs"],
        "byte_pairs_excluded": excluded,
        "byte_pairs_excluded_by_reason": dict(sorted(reasons.items())),
        "bytes_conditional": totals["cond"],
        "bytes_naive": totals["naive"],
        "bytes_saved_share": _ratio(totals["naive"] - totals["cond"], totals["naive"]),
        "bytes_conditional_after_first_round": totals["cond_later"],
        "bytes_naive_after_first_round": totals["naive_later"],
        "bytes_saved_share_after_first_round": _ratio(totals["naive_later"] - totals["cond_later"],
                                                      totals["naive_later"]),
        "bytes_note": ("response body bytes on the wire, before decompression; headers excluded; "
                       "only feed-rounds where both arms got a complete, valid response"),
    }


def measure_savings(con):
    """Compare the conditional arm with the naive arm over the same feeds and rounds."""
    _ensure_scope(con)
    requests, with_validator, not_modified, failed, rechecked_304 = con.execute(f"""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE sent_etag IS NOT NULL OR sent_last_modified IS NOT NULL),
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED'),
               COUNT(*) FILTER (WHERE outcome = 'FETCH_FAILED'),
               -- a 304 whose stored payload was parsed again for a due date recheck
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED' AND rechecked)
        FROM poll_log WHERE {IN_SCOPE}
    """).fetchone()
    naive_requests = con.execute(f"SELECT COUNT(*) FROM naive_poll_log WHERE {IN_SCOPE}").fetchone()[0]

    feeds_without_validators = con.execute(f"""
        SELECT COUNT(*) FROM (
            SELECT feed_id FROM poll_log WHERE outcome = 'OK' AND {IN_SCOPE}
            GROUP BY feed_id
            HAVING COUNT(*) FILTER (WHERE got_etag IS NOT NULL OR got_last_modified IS NOT NULL) = 0
        )
    """).fetchone()[0]
    same_body = con.execute(f"SELECT COUNT(*) FROM poll_log WHERE same_body AND {IN_SCOPE}").fetchone()[0]

    return {
        "requests_conditional": requests,
        "requests_naive": naive_requests,
        "requests_with_validator": with_validator,
        "not_modified_304": not_modified,
        "fetch_failed": failed,
        "hit_rate_of_requests_with_validator": _ratio(not_modified, with_validator),
        "hit_rate_of_all_requests": _ratio(not_modified, requests),
        "parses_skipped": not_modified - rechecked_304,
        **paired_bytes(con),
        "feeds_sending_no_validators": feeds_without_validators,
        "same_body_200_despite_validator": same_body,
    }


def quarantine_counts(con):
    """Quarantine rows written over all rounds, by primary reason.

    A feed that stays quarantined through a 304 writes no new row, so this
    counts payloads and items sent to quarantine, not feeds or rounds.
    """
    rows = con.execute(f"SELECT reason, COUNT(*) FROM quarantine WHERE {IN_SCOPE} "
                       "GROUP BY reason ORDER BY reason").fetchall()
    return dict(rows)


def _breach_rows(con):
    # Only current history counts. A quarantined feed or a failed fetch is never
    # called stale or dead on data from before it.
    return con.execute(f"""
        SELECT h.feed_id, h.freshness, p.round FROM health h JOIN poll_log p USING (run_id, feed_id)
        WHERE h.freshness IN ('STALE', 'DEAD') AND h.history_basis = 'current'
          AND h.feed_id IN (SELECT feed_id FROM metric_scope) AND h.run_id IN (SELECT run_id FROM metric_runs)
        ORDER BY h.feed_id, p.round
    """).fetchall()


def sla_breaches_by_feed(con):
    """Demo only: feeds that were STALE or DEAD, with the rounds it happened in."""
    out = {}
    for feed_id, state, round_no in _breach_rows(con):
        out.setdefault(feed_id, {}).setdefault(state, []).append(round_no)
    return out


def sla_breach_counts(con, last_run_id):
    """Live: counts only, so no show is named. Feeds breaching in the last round, and feed-rounds overall."""
    feed_rounds = {"STALE": 0, "DEAD": 0}
    for _, state, _ in _breach_rows(con):
        feed_rounds[state] += 1
    last = dict(con.execute(f"""
        SELECT freshness, COUNT(*) FROM health
        WHERE run_id = ? AND freshness IN ('STALE', 'DEAD') AND history_basis = 'current' AND {IN_SCOPE}
        GROUP BY freshness
    """, [last_run_id]).fetchall())
    return {"feeds_in_last_round": {"STALE": last.get("STALE", 0), "DEAD": last.get("DEAD", 0)},
            "feed_rounds": feed_rounds}


def decision_counts(con, run_id):
    rows = con.execute(f"SELECT outcome, flags FROM decisions WHERE run_id = ? AND {IN_SCOPE}", [run_id]).fetchall()
    outcomes = {o: 0 for o in ("PROMOTE", "RENEW", "DROP", "NOT_RATED")}
    watch, not_rated = {}, {}
    only_quarantined = 0
    for outcome, flags in rows:
        outcomes[outcome] += 1
        flags = flags.split(",") if flags else []
        target = watch if outcome == "RENEW" else not_rated if outcome == "NOT_RATED" else None
        if target is not None:
            for flag in flags:
                target[flag] = target.get(flag, 0) + 1
        # Feeds that would be PROMOTE but for max_quarantined_episodes alone.
        if outcome == "RENEW" and flags == ["EPISODES_QUARANTINED"]:
            only_quarantined += 1
    return {
        "decisions_by_outcome": outcomes,
        "watch_flags": dict(sorted(watch.items())),
        "not_rated_reasons": dict(sorted(not_rated.items())),
        "kept_from_promote_only_by_quarantined_episodes": only_quarantined,
    }


def collect(con, last_run_id, feed_ids=None, per_feed=True, run_ids=None):
    """Every reported measure for one scope of feeds and runs."""
    set_scope(con, feed_ids, run_ids)
    data = {
        "feeds_polled": con.execute(f"SELECT COUNT(DISTINCT feed_id) FROM poll_log WHERE {IN_SCOPE}").fetchone()[0],
        **measure_savings(con),
        "quarantine_rows_by_reason": quarantine_counts(con),
        **decision_counts(con, last_run_id),
    }
    if per_feed:
        data["sla_breaches_by_feed"] = sla_breaches_by_feed(con)
    else:
        data["sla_breaches"] = sla_breach_counts(con, last_run_id)
    return data


def write_json(data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # sort_keys and a fixed indent: the same data always gives the same bytes.
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def demo_metrics(db_path=None):
    from fh.demo import DEMO_DB, run_demo

    con, manifest = run_demo(db_path or DEMO_DB)
    rounds = manifest["rounds"]
    data = {
        "label": "demo",
        "rounds": len(rounds),
        "first_as_of": rounds[0]["as_of"],
        "last_as_of": rounds[-1]["as_of"],
        "decisions_as_of": rounds[-1]["as_of"],
        **collect(con, rounds[-1]["run_id"]),
        "note": ("Synthetic fixtures. These numbers depend on which fixtures change between rounds, "
                 "so they show the pipeline working and are not a result."),
    }
    return {"demo": data}


def lookup(metrics, key):
    """metrics['demo']['feeds_polled'] for key 'demo.feeds_polled'."""
    value = metrics
    for part in key.split("."):
        value = value[part]
    return value


def fmt(key, value):
    """How a metric is written in the README. The README test uses this too."""
    if value is None:
        return "n/a"
    if isinstance(value, float) and ("share" in key or "hit_rate" in key):
        return f"{value * 100:.1f}%"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return str(value)

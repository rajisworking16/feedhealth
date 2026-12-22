"""Turn stored poll logs, health and decisions into the numbers the README reports.

Conditional GET saves bytes and parsing. It does not reduce the number of
requests: both arms send one request per feed per round. So nothing here
reports "request savings".
"""


import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_METRICS = ROOT / "reports" / "metrics.json"
LIVE_METRICS = ROOT / "reports" / "metrics_live.json"


def _ratio(numerator, denominator):
    # Rounded so the same input always gives the same JSON text.
    return None if not denominator else round(numerator / denominator, 4)


def _bytes(con, table, skip_round=None):
    where = "" if skip_round is None else f"WHERE round <> {int(skip_round)}"
    return con.execute(f"SELECT COALESCE(SUM(bytes_downloaded), 0) FROM {table} {where}").fetchone()[0]


def measure_savings(con):
    """Compare the conditional arm with the naive arm over the same feeds and rounds."""
    first_round = con.execute("SELECT MIN(round) FROM poll_log").fetchone()[0]
    requests, with_validator, not_modified, failed, rechecked_304 = con.execute("""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE sent_etag IS NOT NULL OR sent_last_modified IS NOT NULL),
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED'),
               COUNT(*) FILTER (WHERE outcome = 'FETCH_FAILED'),
               -- a 304 whose stored payload was parsed again for a due date recheck
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED' AND rechecked)
        FROM poll_log
    """).fetchone()
    naive_requests = con.execute("SELECT COUNT(*) FROM naive_poll_log").fetchone()[0]

    cond_all, naive_all = _bytes(con, "poll_log"), _bytes(con, "naive_poll_log")
    cond_later, naive_later = _bytes(con, "poll_log", first_round), _bytes(con, "naive_poll_log", first_round)

    feeds_without_validators = con.execute("""
        SELECT COUNT(*) FROM (
            SELECT feed_id FROM poll_log WHERE outcome = 'OK'
            GROUP BY feed_id
            HAVING COUNT(*) FILTER (WHERE got_etag IS NOT NULL OR got_last_modified IS NOT NULL) = 0
        )
    """).fetchone()[0]
    same_body = con.execute("SELECT COUNT(*) FROM poll_log WHERE same_body").fetchone()[0]

    return {
        "requests_conditional": requests,
        "requests_naive": naive_requests,
        "requests_with_validator": with_validator,
        "not_modified_304": not_modified,
        "fetch_failed": failed,
        "hit_rate_of_requests_with_validator": _ratio(not_modified, with_validator),
        "hit_rate_of_all_requests": _ratio(not_modified, requests),
        "parses_skipped": not_modified - rechecked_304,
        "bytes_conditional": cond_all,
        "bytes_naive": naive_all,
        "bytes_saved_share": _ratio(naive_all - cond_all, naive_all),
        "bytes_conditional_after_first_round": cond_later,
        "bytes_naive_after_first_round": naive_later,
        "bytes_saved_share_after_first_round": _ratio(naive_later - cond_later, naive_later),
        "feeds_sending_no_validators": feeds_without_validators,
        "same_body_200_despite_validator": same_body,
        "bytes_note": "response body bytes on the wire, before decompression; headers excluded",
    }


def quarantine_counts(con):
    """Quarantine rows written over all rounds, by primary reason.

    A feed that stays quarantined through a 304 writes no new row, so this
    counts payloads and items sent to quarantine, not feeds or rounds.
    """
    rows = con.execute("SELECT reason, COUNT(*) FROM quarantine GROUP BY reason ORDER BY reason").fetchall()
    return dict(rows)


def sla_breaches(con):
    """Feeds that were STALE or DEAD, with the rounds it happened in.

    Only current history counts. A quarantined feed or a failed fetch is never
    called stale or dead on data from before it.
    """
    rows = con.execute("""
        SELECT h.feed_id, h.freshness, p.round FROM health h JOIN poll_log p USING (run_id, feed_id)
        WHERE h.freshness IN ('STALE', 'DEAD') AND h.history_basis = 'current'
        ORDER BY h.feed_id, p.round
    """).fetchall()
    out = {}
    for feed_id, state, round_no in rows:
        out.setdefault(feed_id, {}).setdefault(state, []).append(round_no)
    return out


def decision_counts(con, run_id):
    rows = con.execute("SELECT outcome, flags FROM decisions WHERE run_id = ?", [run_id]).fetchall()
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


def collect(con, rounds, label):
    """Every reported measure for one database. rounds is [{round, run_id, as_of}]."""
    last = rounds[-1]
    feeds_polled = con.execute("SELECT COUNT(DISTINCT feed_id) FROM poll_log").fetchone()[0]
    return {
        "label": label,
        "rounds": len(rounds),
        "first_as_of": rounds[0]["as_of"],
        "last_as_of": last["as_of"],
        "feeds_polled": feeds_polled,
        **measure_savings(con),
        "quarantine_rows_by_reason": quarantine_counts(con),
        "sla_breaches_by_feed": sla_breaches(con),
        "decisions_as_of": last["as_of"],
        **decision_counts(con, last["run_id"]),
    }


def write_json(data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # sort_keys and a fixed indent: the same data always gives the same bytes.
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def demo_metrics(db_path=None):
    from fh.demo import DEMO_DB, run_demo

    con, manifest = run_demo(db_path or DEMO_DB)
    data = collect(con, manifest["rounds"], "demo")
    data["note"] = ("Synthetic fixtures. These numbers depend on which fixtures change between rounds, "
                    "so they show the pipeline working and are not a result.")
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

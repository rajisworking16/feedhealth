"""Run one polling round: fetch each feed, store what came back.

Two arms run over the same feeds in the same round:
- conditional: sends saved validators, stores results. This is the pipeline.
- naive: a plain GET every time. Only its bytes are logged, for comparison.
"""

import hashlib
import time

from fh import episodes, parse, poller, quarantine
from fh.db import to_db

STATE_COLUMNS = [
    "feed_id", "etag", "last_modified", "body_sha256", "has_accepted_payload", "accepted_format",
    "accepted_fields", "quarantined", "quarantine_reason", "complete", "episodes_quarantined",
]


def load_state(con, feed_id):
    row = con.execute(f"SELECT {', '.join(STATE_COLUMNS)} FROM feed_state WHERE feed_id = ?", [feed_id]).fetchone()
    if row is None:
        return {
            "feed_id": feed_id, "etag": None, "last_modified": None, "body_sha256": None,
            "has_accepted_payload": False, "accepted_format": None, "accepted_fields": None,
            "quarantined": False, "quarantine_reason": None, "complete": False, "episodes_quarantined": 0,
        }
    return dict(zip(STATE_COLUMNS, row))


def save_state(con, state):
    placeholders = ", ".join("?" for _ in STATE_COLUMNS)
    con.execute(f"INSERT OR REPLACE INTO feed_state ({', '.join(STATE_COLUMNS)}) VALUES ({placeholders})",
                [state[c] for c in STATE_COLUMNS])


def sha256(body):
    return hashlib.sha256(body).hexdigest()


def process_payload(con, cfg, run_id, as_of, feed_id, body, state):
    """Parse, validate and store one 200 payload. Returns the new feed state.

    Runs inside the caller's transaction, so either all of it lands or none.
    """
    state = dict(state)
    try:
        parsed = parse.parse_feed(body, cfg.poller.max_response_bytes)
    except parse.UnparseableFeed as e:
        quarantine.write_feed_row(con, run_id, feed_id, quarantine.UNPARSEABLE, str(e), body)
        state.update(quarantined=True, quarantine_reason=quarantine.UNPARSEABLE)
        return state

    accepted_fields = set(state["accepted_fields"].split(",")) if state["accepted_fields"] else set()
    problem = quarantine.check_structure(parsed, state["accepted_format"], accepted_fields,
                                         cfg.quarantine.structure_missing_share)
    if problem is not None:
        reason, detail = problem
        quarantine.write_feed_row(con, run_id, feed_id, reason, detail, body)
        # The accepted structure is left alone: the feed leaves quarantine only
        # when a later payload matches it again.
        state.update(quarantined=True, quarantine_reason=reason)
        return state

    problems = quarantine.episode_problems(parsed.items, as_of)
    repeats = quarantine.exact_repeats(parsed.items)
    for item in parsed.items:
        if item.index in problems:
            quarantine.write_episode_row(con, run_id, feed_id, item, problems[item.index])
    good = [i for i in parsed.items if i.index not in problems and i.index not in repeats]
    episodes.ingest(con, feed_id, good, run_id, as_of)

    fmt, fields = quarantine.structure_of(parsed)
    state.update(
        has_accepted_payload=True, accepted_format=fmt, accepted_fields=",".join(sorted(fields)),
        quarantined=False, quarantine_reason=None, complete=parsed.complete,
        episodes_quarantined=len(problems),
    )
    return state


def store_conditional(con, cfg, run_id, round_no, as_of, feed_id, result):
    """Store one conditional-arm result in a single transaction.

    Validators are saved in the same transaction as the payload's result. If
    they were saved and the payload was not, the next poll would get a 304 and
    that update would be lost for good.
    """
    state = load_state(con, feed_id)
    body_sha = sha256(result.body) if result.body is not None else None
    same_body = bool(result.outcome == "OK" and result.sent_validator and body_sha == state["body_sha256"])
    log_row = [run_id, feed_id, round_no, to_db(as_of), result.url, result.sent_etag, result.sent_last_modified,
               result.status, result.outcome, result.bytes_downloaded, result.etag, result.last_modified,
               body_sha, same_body, result.attempts, result.error]

    con.execute("BEGIN TRANSACTION")
    try:
        # Rerunning a run replaces its rows instead of adding to them.
        con.execute("DELETE FROM poll_log WHERE run_id = ? AND feed_id = ?", [run_id, feed_id])
        con.execute("DELETE FROM quarantine WHERE run_id = ? AND feed_id = ?", [run_id, feed_id])
        con.execute(f"INSERT INTO poll_log VALUES ({', '.join('?' for _ in log_row)})", log_row)
        if result.outcome == "OK":
            state = process_payload(con, cfg, run_id, as_of, feed_id, result.body, state)
            state["etag"] = result.etag
            state["last_modified"] = result.last_modified
            state["body_sha256"] = body_sha
            save_state(con, state)
        # A 304 changes nothing stored: no parse, validators stay, quarantine stays.
        # A failed fetch changes nothing either: there was no payload.
        con.execute("COMMIT")
    except Exception as e:
        con.execute("ROLLBACK")
        # Record that the store failed, outside the rolled-back transaction, so
        # the run is not silent about it. Validators were not saved.
        log_row[8] = "STORE_FAILED"
        log_row[15] = f"{type(e).__name__}: {e}"
        con.execute("DELETE FROM poll_log WHERE run_id = ? AND feed_id = ?", [run_id, feed_id])
        con.execute(f"INSERT INTO poll_log VALUES ({', '.join('?' for _ in log_row)})", log_row)
        return "STORE_FAILED"
    return result.outcome


def store_naive(con, run_id, round_no, feed_id, result):
    con.execute("DELETE FROM naive_poll_log WHERE run_id = ? AND feed_id = ?", [run_id, feed_id])
    con.execute("INSERT INTO naive_poll_log VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, feed_id, round_no, result.status, result.outcome, result.bytes_downloaded,
                 result.attempts, result.error])


def poll_round(con, cfg, feeds, run_id, round_no, as_of, client, pacer, sleep=time.sleep, naive_arm=True):
    """feeds is [(feed_id, url)]. Returns {feed_id: conditional outcome}."""
    outcomes = {}
    for feed_id, url in feeds:
        state = load_state(con, feed_id)
        pacer.wait(url)
        result = poller.fetch(client, url, state["etag"], state["last_modified"], cfg.poller, sleep)
        outcomes[feed_id] = store_conditional(con, cfg, run_id, round_no, as_of, feed_id, result)
        if naive_arm:
            pacer.wait(url)
            store_naive(con, run_id, round_no, feed_id, poller.fetch(client, url, None, None, cfg.poller, sleep))
    return outcomes

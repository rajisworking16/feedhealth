"""Feed health checks.

Every function here takes as_of. Nothing reads the system clock, so the same
data and the same as_of always give the same answer, and tests can pin time.

Three separate questions:
- Freshness: how long since the last episode (the open gap)? FRESH, STALE or DEAD.
- Cadence break: was there an unusually long gap between two past episodes
  (a closed gap) recently? Kept separate from staleness on purpose.
- GUID churn: did the same episodes come back with new GUIDs recently?
"""

import json
import statistics
from datetime import timedelta

from fh.db import from_db, to_db

DAY = 86400.0


def days_between(a, b):
    return (b - a).total_seconds() / DAY


def learn_cadence(pub_dates, window, floor_days):
    """Median gap in days between the `window` most recent episodes, floored.

    The floor matters when a show drops several episodes on one day: the median
    gap could be zero, and every show would then look stale a minute later.
    """
    dates = sorted(pub_dates)[-window:]
    if len(dates) < 2:
        return None
    gaps = [days_between(a, b) for a, b in zip(dates, dates[1:])]
    return max(statistics.median(gaps), floor_days)


def freshness(last_episode_at, as_of, cadence_days, cfg):
    """Exactly one of FRESH, STALE, DEAD, judged on the open gap.

    Limits are exclusive: an open gap exactly at the stale limit is still FRESH.
    """
    open_gap = days_between(last_episode_at, as_of)
    stale_limit = cfg.stale_multiplier * cadence_days
    dead_limit = max(cfg.dead_multiplier * cadence_days, cfg.dead_min_days)
    if open_gap > dead_limit:
        state = "DEAD"
    elif open_gap > stale_limit:
        state = "STALE"
    else:
        state = "FRESH"
    return {"freshness": state, "open_gap_days": open_gap,
            "stale_limit_days": stale_limit, "dead_limit_days": dead_limit}


def cadence_breaks(episodes, as_of, cadence_days, cfg):
    """Closed gaps over the break limit that ended inside the recent window.

    episodes is [(pub_date, season)]. A gap that started before the window
    but ended inside it still counts: it's the recent end that matters.
    """
    limit = cfg.break_multiplier * cadence_days
    window_start = as_of - timedelta(days=cfg.recent_window_days)
    # Sort on the date alone: two episodes at the same time would otherwise
    # compare their seasons, and None vs int raises.
    ordered = sorted((e for e in episodes if e[0] <= as_of), key=lambda e: e[0])
    breaks = []
    for (start, season_before), (end, season_after) in zip(ordered, ordered[1:]):
        gap = days_between(start, end)
        if end >= window_start and gap > limit:
            note = None
            if season_before is not None and season_after is not None and season_after != season_before:
                note = f"possible season break: season {season_before} to {season_after}"
            breaks.append({"from": start.isoformat(), "to": end.isoformat(),
                           "gap_days": round(gap, 3), "note": note})
    return breaks, limit


def recent_churn(con, feed_id, as_of, window_days):
    since = as_of - timedelta(days=window_days)
    rows = con.execute("""
        SELECT episode_id, old_guid, new_guid, matched_by, run_id, observed_at FROM guid_churn
        WHERE feed_id = ? AND observed_at >= ? AND observed_at <= ?
        ORDER BY observed_at, episode_id
    """, [feed_id, to_db(since), to_db(as_of)]).fetchall()
    return [{"episode_id": r[0], "old_guid": r[1], "new_guid": r[2], "matched_by": r[3], "run_id": r[4],
             "observed_at": from_db(r[5]).isoformat()} for r in rows]


def checks_tripped(h):
    """The named checks a health row trips, in a fixed order."""
    tripped = []
    if h["fetch_failed"]:
        tripped.append("FETCH_FAILED")
    if h["quarantined"]:
        tripped.append("QUARANTINED")
    if h["episodes_quarantined"]:
        tripped.append("EPISODES_QUARANTINED")
    if h["short_history"]:
        tripped.append("SHORT_HISTORY")
    if h["complete"]:
        tripped.append("SHOW_COMPLETE")
    if h["freshness"] in ("STALE", "DEAD"):
        tripped.append(h["freshness"])
    if h["breaks"]:
        tripped.append("CADENCE_BREAK")
    if h["churn_count"]:
        tripped.append("GUID_CHURN")
    return tripped


def evaluate_feed(con, cfg, run_id, feed_id, as_of):
    """Health for one feed as of one run. Reads stored data only."""
    hc = cfg.health
    poll = con.execute("SELECT outcome, error FROM poll_log WHERE run_id = ? AND feed_id = ?",
                       [run_id, feed_id]).fetchone()
    state = con.execute("""
        SELECT has_accepted_payload, quarantined, quarantine_reason, complete, episodes_quarantined, accepted_at
        FROM feed_state WHERE feed_id = ?
    """, [feed_id]).fetchone() or (False, False, None, False, 0, None)
    has_accepted, quarantined, quarantine_reason, complete, episodes_quarantined, accepted_at = state

    if poll is None:
        fetch_failed, fetch_error = True, "NOT_POLLED"
    elif poll[0] in ("FETCH_FAILED", "STORE_FAILED"):
        # Our fetch failing says nothing about the show. Never let it look stale.
        fetch_failed, fetch_error = True, poll[1] or poll[0]
    else:
        fetch_failed, fetch_error = False, None

    rows = con.execute("SELECT pub_date, season FROM episodes WHERE feed_id = ? AND pub_date <= ? ORDER BY pub_date",
                       [feed_id, to_db(as_of)]).fetchall()
    episodes = [(from_db(r[0]), r[1]) for r in rows]

    h = {
        "run_id": run_id, "feed_id": feed_id, "as_of": as_of,
        "fetch_failed": fetch_failed, "fetch_error": fetch_error,
        "quarantined": bool(quarantined), "quarantine_reason": quarantine_reason,
        "episodes_quarantined": episodes_quarantined or 0, "complete": bool(complete),
        "episode_count": len(episodes),
        # History checks only make sense once we have accepted at least one payload.
        "short_history": bool(has_accepted) and len(episodes) < hc.min_episodes,
        "last_episode_at": episodes[-1][0] if episodes else None,
        "cadence_days": None, "open_gap_days": None, "stale_limit_days": None, "dead_limit_days": None,
        "freshness": None, "break_limit_days": None, "breaks": [],
    }
    if episodes and not h["short_history"]:
        cadence = learn_cadence([e[0] for e in episodes], hc.cadence_window, hc.cadence_floor_days)
        h["cadence_days"] = cadence
        h.update(freshness(episodes[-1][0], as_of, cadence, hc))
        h["breaks"], h["break_limit_days"] = cadence_breaks(episodes, as_of, cadence, hc)

    churn = recent_churn(con, feed_id, as_of, hc.recent_window_days)
    h["churn_count"] = len(churn)
    h["churn_events"] = churn
    h["last_accepted_at"] = from_db(accepted_at)
    h["history_basis"] = history_basis(h, has_accepted)
    h["checks_tripped"] = checks_tripped(h)
    return h


def history_basis(h, has_accepted):
    """Is the stored history what the feed says now, or only what it last said?

    After a quarantined payload or a failed fetch, freshness, breaks and churn
    still come from the last accepted payload. They must read as "last known"
    with that payload's date, never as current. A 304 is current: the host
    told us nothing changed.
    """
    if not has_accepted:
        return None
    if h["quarantined"] or h["fetch_failed"]:
        return "last_known"
    return "current"


HEALTH_COLUMNS = [
    "run_id", "feed_id", "as_of", "fetch_failed", "fetch_error", "quarantined", "quarantine_reason",
    "episodes_quarantined", "complete", "episode_count", "short_history", "last_episode_at", "cadence_days",
    "open_gap_days", "stale_limit_days", "dead_limit_days", "freshness", "break_limit_days", "breaks",
    "churn_count", "churn_events", "last_accepted_at", "history_basis", "checks_tripped",
]


def _row(h):
    out = dict(h)
    out["as_of"] = to_db(h["as_of"])
    out["last_episode_at"] = to_db(h["last_episode_at"])
    out["last_accepted_at"] = to_db(h["last_accepted_at"])
    for key in ("cadence_days", "open_gap_days", "stale_limit_days", "dead_limit_days", "break_limit_days"):
        if out[key] is not None:
            out[key] = round(out[key], 4)  # stable text in reports, no float noise
    out["breaks"] = json.dumps(h["breaks"])
    out["churn_events"] = json.dumps(h["churn_events"])
    out["checks_tripped"] = ",".join(h["checks_tripped"])
    return [out[c] for c in HEALTH_COLUMNS]


def evaluate_run(con, cfg, run_id, as_of, feed_ids):
    """Health for every feed in a run. Rerunning replaces the run's rows."""
    results = [evaluate_feed(con, cfg, run_id, feed_id, as_of) for feed_id in sorted(feed_ids)]
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM health WHERE run_id = ?", [run_id])
        for h in results:
            con.execute(f"INSERT INTO health VALUES ({', '.join('?' for _ in HEALTH_COLUMNS)})", _row(h))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return results

"""Decision rules: one health row in, one call out, with the evidence behind it.

Rules agreed at Gate 1. First match wins:
1. NOT_RATED if the fetch failed, the feed is quarantined, the show is
   complete, or the history is too short. Every reason that applies is listed.
2. DROP if freshness is DEAD.
3. PROMOTE if freshness is FRESH, with no cadence break and no GUID churn in
   the recent window, and no more quarantined episodes in the last accepted
   payload than max_quarantined_episodes.
4. RENEW otherwise, always with WATCH flags naming every problem found.

What the words mean:
- PROMOTE: dependable enough to put promotion behind. Reliability, not audience.
- RENEW: no reliability reason to drop. Not an endorsement, so it is never
  shown without its flags.
- DROP: a candidate to drop. A person confirms with the producer first.
- NOT_RATED: what we have can't support a call. The last call that was made,
  if any, is shown as previous, never as current.

Nothing here reads the clock, and every threshold comes from config.toml.
"""

import json

from fh.db import from_db, to_db

# Fixed orders, so the same problems always read the same way.
NOT_RATED_ORDER = ("FETCH_FAILED", "QUARANTINED", "SHOW_COMPLETE", "SHORT_HISTORY")
WATCH_ORDER = ("STALE", "CADENCE_BREAK", "GUID_CHURN", "EPISODES_QUARANTINED")


def not_rated_reasons(h):
    applies = {
        "FETCH_FAILED": h["fetch_failed"],
        "QUARANTINED": h["quarantined"],
        "SHOW_COMPLETE": h["complete"],
        "SHORT_HISTORY": h["short_history"],
    }
    return [reason for reason in NOT_RATED_ORDER if applies[reason]]


def watch_flags(h, max_quarantined_episodes):
    applies = {
        "STALE": h["freshness"] == "STALE",
        "CADENCE_BREAK": bool(h["breaks"]),
        "GUID_CHURN": h["churn_count"] > 0,
        "EPISODES_QUARANTINED": h["episodes_quarantined"] > max_quarantined_episodes,
    }
    return [flag for flag in WATCH_ORDER if applies[flag]]


def label(outcome, flags):
    """How a call is written everywhere it is shown. RENEW always carries its flags."""
    if outcome == "PROMOTE":
        return "PROMOTE"
    if outcome == "RENEW":
        return f"RENEW, WATCH: {', '.join(flags)}"
    return f"{outcome}: {', '.join(flags)}"


def outcome_for(h, cfg):
    """(outcome, flags) for one health row. First matching rule wins."""
    reasons = not_rated_reasons(h)
    if reasons:
        return "NOT_RATED", reasons
    if h["freshness"] is None:
        # Every feed without freshness should have hit a NOT_RATED reason above.
        raise ValueError(f"{h['feed_id']}: no freshness and no NOT_RATED reason")
    if h["freshness"] == "DEAD":
        return "DROP", ["DEAD"]
    flags = watch_flags(h, cfg.decide.max_quarantined_episodes)
    if h["freshness"] == "FRESH" and not flags:
        return "PROMOTE", []
    if not flags:
        raise ValueError(f"{h['feed_id']}: RENEW with no WATCH flag")
    return "RENEW", flags


# ---- evidence ----

def _iso(dt):
    return dt.isoformat() if dt is not None else None


def _days(x):
    return None if x is None else round(x, 3)


def _basis(h):
    """Where history-based evidence comes from. 'last known' means not current."""
    basis = "last known" if h["history_basis"] == "last_known" else "current"
    return {"basis": basis, "payload_accepted_at": _iso(h["last_accepted_at"])}


def evidence(h, cfg):
    """One record per check that bears on the call: check, observed, threshold, dates.

    Feed-level problems are listed only when they apply. History checks are
    listed whenever they could be computed, so a PROMOTE shows what it passed.
    """
    hc, as_of = cfg.health, _iso(h["as_of"])
    records = []
    if h["fetch_failed"]:
        records.append({"check": "FETCH_FAILED", "observed": h["fetch_error"], "threshold": None,
                        "dates": {"as_of": as_of}})
    if h["quarantined"]:
        records.append({"check": "QUARANTINED", "observed": h["quarantine_reason"], "threshold": None,
                        "dates": {"as_of": as_of}})
    if h["history_basis"] is None:
        return records  # never accepted a payload: no history to show

    if h["complete"]:
        records.append({"check": "SHOW_COMPLETE", "observed": "itunes:complete is Yes", "threshold": None,
                        "dates": {"as_of": as_of}, **_basis(h)})
    records.append({"check": "SHORT_HISTORY", "observed": {"episodes": h["episode_count"]},
                    "threshold": {"min_episodes": hc.min_episodes}, "dates": {"as_of": as_of}, **_basis(h)})
    if h["freshness"] is not None:
        records.append({
            "check": "FRESHNESS",
            "observed": {"state": h["freshness"], "open_gap_days": _days(h["open_gap_days"])},
            "threshold": {"cadence_days": _days(h["cadence_days"]), "stale_limit_days": _days(h["stale_limit_days"]),
                          "dead_limit_days": _days(h["dead_limit_days"])},
            "dates": {"last_episode_at": _iso(h["last_episode_at"]), "as_of": as_of},
            **_basis(h),
        })
        records.append({
            "check": "CADENCE_BREAK",
            "observed": {"breaks": len(h["breaks"]), "gaps": h["breaks"]},
            "threshold": {"break_limit_days": _days(h["break_limit_days"]), "window_days": hc.recent_window_days},
            "dates": {"as_of": as_of},
            **_basis(h),
        })
    churn_dates = [e["observed_at"] for e in h["churn_events"]]
    records.append({
        "check": "GUID_CHURN",
        "observed": {"events": h["churn_count"]},
        "threshold": {"max_events": 0, "window_days": hc.recent_window_days},
        "dates": {"first_seen": min(churn_dates, default=None), "last_seen": max(churn_dates, default=None),
                  "as_of": as_of},
        **_basis(h),
    })
    records.append({
        "check": "EPISODES_QUARANTINED",
        "observed": {"episodes": h["episodes_quarantined"]},
        "threshold": {"max_quarantined_episodes": cfg.decide.max_quarantined_episodes},
        "dates": {"as_of": as_of},
        **_basis(h),
    })
    return records


def decide(h, cfg, previous=None):
    """The call for one health row. previous is the last rated call, used only for NOT_RATED."""
    outcome, flags = outcome_for(h, cfg)
    d = {"run_id": h["run_id"], "feed_id": h["feed_id"], "as_of": h["as_of"], "outcome": outcome,
         "flags": flags, "label": label(outcome, flags), "evidence": evidence(h, cfg),
         "previous_label": None, "previous_as_of": None}
    if outcome == "NOT_RATED" and previous is not None:
        d["previous_label"], d["previous_as_of"] = previous
    return d


# ---- storage ----

def load_health(con, run_id):
    cols = [c[0] for c in con.execute("SELECT * FROM health LIMIT 0").description]
    rows = con.execute("SELECT * FROM health WHERE run_id = ? ORDER BY feed_id", [run_id]).fetchall()
    out = []
    for row in rows:
        h = dict(zip(cols, row))
        for key in ("as_of", "last_episode_at", "last_accepted_at"):
            h[key] = from_db(h[key])
        h["breaks"] = json.loads(h["breaks"])
        h["churn_events"] = json.loads(h["churn_events"])
        out.append(h)
    return out


def previous_call(con, feed_id, as_of):
    """(label, as_of) of the latest rated call before as_of, or None."""
    row = con.execute("""
        SELECT label, as_of FROM decisions
        WHERE feed_id = ? AND as_of < ? AND outcome <> 'NOT_RATED'
        ORDER BY as_of DESC LIMIT 1
    """, [feed_id, to_db(as_of)]).fetchone()
    return None if row is None else (row[0], from_db(row[1]))


DECISION_COLUMNS = ["run_id", "feed_id", "as_of", "outcome", "flags", "label", "evidence",
                    "previous_label", "previous_as_of"]


def _row(d):
    out = dict(d)
    out["as_of"] = to_db(d["as_of"])
    out["previous_as_of"] = to_db(d["previous_as_of"])
    out["flags"] = ",".join(d["flags"])
    out["evidence"] = json.dumps(d["evidence"], sort_keys=True)
    return [out[c] for c in DECISION_COLUMNS]


def decide_run(con, cfg, run_id):
    """Decide every feed in a run from its stored health. Rerunning replaces the run's rows."""
    decisions = [decide(h, cfg, previous_call(con, h["feed_id"], h["as_of"])) for h in load_health(con, run_id)]
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM decisions WHERE run_id = ?", [run_id])
        for d in decisions:
            con.execute(f"INSERT INTO decisions VALUES ({', '.join('?' for _ in DECISION_COLUMNS)})", _row(d))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return decisions

"""The live run: one round per call, on a fixed schedule.

launchd starts `python -m fh poll --live` at each planned time. This module
decides what that call should do, from the schedule in config.toml and what
the live database says has already happened:

- before round 1: nothing;
- a planned time has passed and its round hasn't run: run it, if we are no
  more than late_tolerance_hours late; otherwise record it as missed;
- earlier rounds that never ran are recorded as missed, never filled in;
- after round 12: nothing.

This is the one place outside the CLI that reads the clock, and only to pass
`now` in. Health and decisions still get as_of, the round's real start time.

One run is one database. The sample is stored in it on the first round, and a
later call with a different sample is refused, so rounds from two runs can't
be combined.
"""

import fcntl
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fh import db, decide, health, metrics, pipeline, poller
from fh.db import from_db, to_db

LIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS live_sample (
    feed_id TEXT PRIMARY KEY,
    url     TEXT,
    grp     TEXT      -- active or dormant
);
CREATE TABLE IF NOT EXISTS live_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS live_rounds (
    round      INTEGER PRIMARY KEY,
    run_id     TEXT,
    planned_at TIMESTAMP,
    started_at TIMESTAMP,   -- NULL for a missed round
    status     TEXT,        -- started, done, missed
    first_arm  TEXT         -- conditional or naive
);
"""


def paths(root, live_cfg):
    data_dir = Path(live_cfg.data_dir)
    if not data_dir.is_absolute():
        data_dir = Path(root) / data_dir
    return {"dir": data_dir, "db": data_dir / "live.duckdb", "sample": data_dir / "sample.json",
            "lock": data_dir / "poll.lock", "dashboard": data_dir / "dashboard.html"}


def planned_times(live_cfg, tz):
    """Planned start of each round, as aware UTC. tz is the polling machine's local zone."""
    start = datetime.fromisoformat(live_cfg.start_local).replace(tzinfo=tz)
    step = timedelta(hours=live_cfg.interval_hours)
    return [(start + step * i).astimezone(timezone.utc) for i in range(live_cfg.rounds)]


def resolve(now, planned, statuses, tolerance):
    """What a call at `now` should do. Returns (rounds to mark missed, round to run or None, reason).

    planned is the list of planned times (round n is planned[n - 1]); statuses
    maps round number to its recorded status.
    """
    due = [n for n, at in enumerate(planned, start=1) if at <= now]
    if not due:
        return [], None, "before round 1"
    latest = due[-1]
    missed = [n for n in due[:-1] if n not in statuses]
    if latest in statuses:
        return missed, None, f"round {latest} already {statuses[latest]}"
    if now - planned[latest - 1] > tolerance:
        return missed + [latest], None, f"round {latest} is past the late limit"
    return missed, latest, f"run round {latest}"


def connect(db_path):
    con = db.connect(db_path)
    con.execute(LIVE_SCHEMA)
    return con


def load_sample_file(path):
    sample = json.loads(Path(path).read_text())
    groups = {f["group"] for f in sample["feeds"]}
    if not groups <= {"active", "dormant"}:
        raise ValueError(f"unknown group in sample: {groups}")
    return sample


def attach_sample(con, sample):
    """Store the sample on the first call; refuse a different one later."""
    feeds = sorted((f["feed_id"], f["url"], f["group"]) for f in sample["feeds"])
    stored = sorted(con.execute("SELECT feed_id, url, grp FROM live_sample").fetchall())
    if not stored:
        con.executemany("INSERT INTO live_sample VALUES (?, ?, ?)", [list(f) for f in feeds])
        meta = {"seed": sample["seed"], "dump_sha256": sample["dump"]["sha256"], "dump_date": sample["dump"]["date"],
                "counts": json.dumps(sample["counts"], sort_keys=True)}
        con.executemany("INSERT INTO live_meta VALUES (?, ?)", [[k, str(v)] for k, v in meta.items()])
        return
    if stored != feeds:
        raise RuntimeError("this live database holds a different sample; one run is one database")


def statuses(con):
    return dict(con.execute("SELECT round, status FROM live_rounds").fetchall())


def run_id_for(round_no):
    return f"live-r{round_no:02d}"


def record_missed(con, rounds, planned):
    for n in rounds:
        con.execute("INSERT OR REPLACE INTO live_rounds VALUES (?, ?, ?, NULL, 'missed', NULL)",
                    [n, run_id_for(n), to_db(planned[n - 1])])


def poll_once(cfg, root, now, tz, client=None, log=print):
    """One call from launchd. Returns what it did, as text."""
    p = paths(root, cfg.live)
    if not p["sample"].exists():
        log(f"no sample at {p['sample']}; run: python -m fh sample")
        return "no sample"
    with open(p["lock"], "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another poll is running; doing nothing")
            return "locked"
        con = connect(p["db"])
        try:
            return _poll_locked(con, cfg, p, now, tz, client, log)
        finally:
            con.close()


def _poll_locked(con, cfg, p, now, tz, client, log):
    attach_sample(con, load_sample_file(p["sample"]))
    planned = planned_times(cfg.live, tz)
    missed, to_run, reason = resolve(now, planned, statuses(con),
                                     timedelta(hours=cfg.live.late_tolerance_hours))
    record_missed(con, missed, planned)
    for n in missed:
        log(f"round {n} recorded as missed")
    log(reason)
    if to_run is None:
        return reason

    run_id, naive_first = run_id_for(to_run), pipeline.naive_first_for(to_run)
    con.execute("INSERT OR REPLACE INTO live_rounds VALUES (?, ?, ?, ?, 'started', ?)",
                [to_run, run_id, to_db(planned[to_run - 1]), to_db(now), "naive" if naive_first else "conditional"])
    feeds = con.execute("SELECT feed_id, url FROM live_sample ORDER BY feed_id").fetchall()
    pacer = poller.HostPacer(cfg.host_delay_seconds["live"])
    own_client = client is None
    client = client or poller.make_client(cfg.poller)
    try:
        pipeline.poll_round(con, cfg, feeds, run_id, to_run, now, client, pacer, naive_first=naive_first)
    finally:
        if own_client:
            client.close()
    health.evaluate_run(con, cfg, run_id, now, [f for f, _ in feeds])
    decide.decide_run(con, cfg, run_id)
    con.execute("UPDATE live_rounds SET status = 'done' WHERE round = ?", [to_run])
    log(f"round {to_run} done")
    return f"ran round {to_run}"


# ---- metrics_live.json ----

def round_statuses(con, cfg, planned, now):
    """Status of every planned round at `now`, recorded or not.

    A round with no row in live_rounds is missed once it is past its late
    limit, even if no later call ran to record it (the Mac slept through the
    rest of the run, say). Before that it is due or not yet due.
    """
    recorded = statuses(con)
    tolerance = timedelta(hours=cfg.live.late_tolerance_hours)
    out = {}
    for n, at in enumerate(planned, start=1):
        if n in recorded:
            out[n] = {"started": "started, not finished"}.get(recorded[n], recorded[n])
        elif now - at > tolerance:
            out[n] = "missed"
        elif at <= now:
            out[n] = "due"
        else:
            out[n] = "not yet due"
    return out


def run_summary(con, cfg, tz, now):
    rows = con.execute("SELECT round, planned_at, started_at, status, first_arm FROM live_rounds "
                       "ORDER BY round").fetchall()
    done = [r for r in rows if r[3] == "done"]
    meta = dict(con.execute("SELECT key, value FROM live_meta").fetchall())
    planned = planned_times(cfg.live, tz)
    by_round = round_statuses(con, cfg, planned, now)
    undecided = [n for n, st in by_round.items() if st in ("due", "not yet due")]
    for r in done:
        # The arm order is fixed by round number; a mismatch means the log is wrong.
        expected = "naive" if pipeline.naive_first_for(r[0]) else "conditional"
        if r[4] != expected:
            raise RuntimeError(f"round {r[0]} ran {r[4]} first, but the schedule says {expected}")
    if undecided:
        status = "in progress"
    else:
        status = "complete" if len(done) >= cfg.live.min_complete_rounds else "incomplete"
    return {
        "label": "live",
        "sample": "random sample of the Podcast Index, not a real network's catalogue",
        "status": status,
        "headline_allowed": status == "complete",
        "rounds_planned": cfg.live.rounds,
        "rounds_completed": len(done),
        "rounds_missed": sum(1 for st in by_round.values() if st == "missed"),
        "rounds_missed_not_recorded": sum(1 for n, st in by_round.items()
                                          if st == "missed" and n not in statuses(con)),
        "rounds_started_not_finished": sum(1 for st in by_round.values() if st == "started, not finished"),
        "rounds_not_yet_decided": len(undecided),
        "missed_rounds": [n for n, st in by_round.items() if st == "missed"],
        "status_by_round": {str(n): st for n, st in by_round.items()},
        "start_delay_minutes": {str(r[0]): round((from_db(r[2]) - from_db(r[1])).total_seconds() / 60, 1)
                                for r in done},
        # Fixed by round number: odd rounds conditional first. Odd rounds also
        # fall at the same local times of day, so arm order and time of day
        # can't be told apart.
        "first_arm_by_round": {str(n): "naive" if pipeline.naive_first_for(n) else "conditional"
                               for n in by_round},
        "planned_local_time_by_round": {str(n): at.astimezone(tz).strftime("%H:%M")
                                        for n, at in enumerate(planned, start=1)},
        "interval_hours": cfg.live.interval_hours,
        # Dates only, in the polling machine's local calendar; no times are published.
        "start_date": planned[0].astimezone(tz).date().isoformat(),
        "end_date": planned[-1].astimezone(tz).date().isoformat(),
        "seed": int(meta["seed"]) if "seed" in meta else None,
        "dump_date": meta.get("dump_date"),
        "dump_sha256": meta.get("dump_sha256"),
        "sample_counts": json.loads(meta["counts"]) if "counts" in meta else None,
        "feeds_by_group": dict(con.execute("SELECT grp, COUNT(*) FROM live_sample GROUP BY grp ORDER BY grp")
                               .fetchall()),
    }


def live_metrics(con, cfg, tz, now):
    """Run summary plus every measure for each group, never pooled. Counts only: no feed is named.

    now decides which unrecorded rounds are already missed.
    """
    run = run_summary(con, cfg, tz, now)
    last_done = con.execute("SELECT run_id FROM live_rounds WHERE status = 'done' ORDER BY round DESC LIMIT 1"
                            ).fetchone()
    out = {"run": run, "active": None, "dormant": None, "headline": None}
    if last_done is None:
        return {"live": out}
    # Rounds that started but never finished are left out of every measure.
    done_runs = [r[0] for r in con.execute("SELECT run_id FROM live_rounds WHERE status = 'done'").fetchall()]
    for group in ("active", "dormant"):
        feed_ids = [r[0] for r in con.execute("SELECT feed_id FROM live_sample WHERE grp = ?", [group]).fetchall()]
        out[group] = metrics.collect(con, last_done[0], feed_ids, per_feed=False, run_ids=done_runs)
    if run["headline_allowed"]:
        a = out["active"]
        out["headline"] = {"group": "active", "bytes_saved_share": a["bytes_saved_share"],
                           "bytes_saved_share_after_first_round": a["bytes_saved_share_after_first_round"],
                           "hit_rate_of_requests_with_validator": a["hit_rate_of_requests_with_validator"]}
    return {"live": out}



def check_no_feed_named(data, con):
    """Refuse to publish if any sampled feed's id or URL appears in the metrics."""
    text = json.dumps(data)
    keys_and_strings = set()

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                keys_and_strings.add(str(k))
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            keys_and_strings.add(v)

    walk(data)
    for feed_id, url in con.execute("SELECT feed_id, url FROM live_sample").fetchall():
        if url in text or feed_id in keys_and_strings:
            raise RuntimeError("live metrics would name a sampled feed; refusing to write them")

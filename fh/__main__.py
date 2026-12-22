"""Command line entry point: python -m fh <command>."""

import argparse
import sys
from datetime import date, datetime, timezone
from pathlib import Path


def cmd_demo(args):
    from fh.demo import run_demo, summary_table

    con, manifest = run_demo()
    last = manifest["rounds"][-1]
    print(f"Demo finished: {len(manifest['rounds'])} rounds. Calls as of {last['as_of']} ({last['run_id']}).")
    print("Demo data is synthetic. These calls show the rules working, not a result.\n")
    print(f"{'feed':20} {'call':38} {'freshness':24} {'open gap d':>10}")
    for feed_id, call, fresh, basis, gap, prev, prev_at in summary_table(con, last["run_id"]):
        if fresh and basis == "last_known":
            fresh = f"{fresh} (last known)"
        gap = "" if gap is None else f"{gap:.1f}"
        print(f"{feed_id:20} {call:38} {fresh or '':24} {gap:>10}")
        if prev:
            print(f"{'':20}   previous: {prev} as of {prev_at:%Y-%m-%d}")
    return 0


def _config(args):
    from fh.config import DEFAULT_PATH, load_config

    path = Path(args.config) if args.config else DEFAULT_PATH
    return load_config(path), path.resolve().parent


def _local_tz():
    # The polling machine's local zone, read only here. Nothing in health or
    # decide reads the clock or the zone.
    return datetime.now().astimezone().tzinfo


def cmd_dashboard(args):
    import duckdb

    from fh import dashboard, live
    from fh.demo import DEMO_DB, ROOT

    if args.live:
        cfg, root = _config(args)
        p = live.paths(root, cfg.live)
        if not p["db"].exists():
            print(f"No live database at {p['db']}.")
            return 1
        con = duckdb.connect(str(p["db"]), read_only=True)
        # Per-feed results stay on this machine, in the git-ignored live folder.
        path = dashboard.write(con, p["dashboard"], "Live run: a random sample of the Podcast Index.")
        print(f"Wrote {path}")
        return 0
    if not DEMO_DB.exists():
        print("No demo database yet. Run: python -m fh demo")
        return 1
    con = duckdb.connect(str(DEMO_DB), read_only=True)
    path = dashboard.write(con, ROOT / "reports" / "dashboard.html",
                           "Demo: synthetic feeds, so these calls show the rules working, not a result.")
    print(f"Wrote {path.relative_to(ROOT)}")
    return 0


def cmd_metrics(args):
    from fh import metrics

    if args.live:
        import duckdb

        from fh import live

        cfg, root = _config(args)
        p = live.paths(root, cfg.live)
        if not p["db"].exists():
            print(f"No live database at {p['db']}.")
            return 1
        con = duckdb.connect(str(p["db"]), read_only=True)
        out = Path(args.out) if args.out else metrics.LIVE_METRICS
        try:
            data = live.publish_metrics(con, cfg, root / "LIVE_PLAN.md", p["sample"], _local_tz(),
                                        datetime.now(timezone.utc), out)
        except RuntimeError as e:
            print(f"Not written: {e}")
            return 1
        run = data["live"]["run"]
        print(f"Wrote {out}: {run['rounds_completed']} of {run['rounds_planned']} rounds done, {run['status']}")
        if not run["headline_allowed"]:
            print("Run is incomplete: no headline. A full rerun is the owner's decision.")
        return 0
    path = metrics.write_json(metrics.demo_metrics(), metrics.DEMO_METRICS)
    print(f"Wrote {path.relative_to(metrics.ROOT)} (demo: synthetic feeds, not a result)")
    return 0


def cmd_poll(args):
    from fh import live

    cfg, root = _config(args)
    now = datetime.now(timezone.utc)
    print(f"fh poll --live at {now.isoformat(timespec='seconds')}")
    live.poll_once(cfg, root, now, _local_tz())
    return 0


def cmd_sample(args):
    from fh import live, sample

    cfg, root = _config(args)
    if args.schema:
        info = sample.describe(args.dump)
        for table, cols in info["tables"].items():
            print(f"table {table}: " + ", ".join(f"{name} {kind}" for name, kind in cols))
        print(f"\nmapping (table {info['table']}):")
        for rule, (col, ok) in info["mapping"].items():
            print(f"  {rule:18} -> {col:22} {'found' if ok else 'MISSING'}")
        return 0
    if not args.dump_date:
        print("--dump-date is required: the UTC date from the download's Last-Modified header.")
        return 2
    if args.counts:
        _, _, counts = sample.pools(args.dump, date.fromisoformat(args.dump_date), cfg.live)
        for key, value in counts.items():
            print(f"{key:40} {value:>10,}")
        print("counts only: nothing drawn, nothing written")
        return 0
    p = live.paths(root, cfg.live)
    if p["sample"].exists():
        print(f"{p['sample']} exists. One run, one sample: move it away to draw again.")
        return 1
    drawn = sample.make_sample(args.dump, date.fromisoformat(args.dump_date), cfg.live)
    sample.write_sample(drawn, p["sample"])
    for key, value in drawn["counts"].items():
        print(f"{key:40} {value:>10,}")
    print(f"drew {cfg.live.active_count} active and {cfg.live.dormant_count} dormant with seed {cfg.live.seed}")
    print(f"wrote {p['sample']}")
    return 0


def cmd_record_sample(args):
    from fh import live

    cfg, root = _config(args)
    p = live.paths(root, cfg.live)
    if not p["sample"].exists():
        print(f"No sample at {p['sample']}.")
        return 1
    try:
        record = live.write_record(root / "LIVE_PLAN.md", p["sample"])
    except RuntimeError as e:
        print(f"Not written: {e}")
        return 1
    print(f"Wrote the sample record to LIVE_PLAN.md: sample SHA-256 {record['sample_sha256']}")
    print("Review it, then commit LIVE_PLAN.md before loading the job.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fh", description="FeedHealth")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="full pipeline on the sample feeds; no keys, no internet").set_defaults(func=cmd_demo)
    dash = sub.add_parser("dashboard", help="write the HTML dashboard (demo, or --live for the live run)")
    dash.add_argument("--live", action="store_true", help="live run; written to the git-ignored live folder")
    dash.add_argument("--config", help="config file (default: config.toml)")
    dash.set_defaults(func=cmd_dashboard)
    poll = sub.add_parser("poll", help="one live round, if one is due (launchd runs this)")
    poll.add_argument("--live", action="store_true", required=True)
    poll.add_argument("--config", help="config file (default: config.toml)")
    poll.set_defaults(func=cmd_poll)
    metrics = sub.add_parser("metrics", help="write reports/metrics.json, or metrics_live.json with --live")
    metrics.add_argument("--live", action="store_true")
    metrics.add_argument("--config", help="config file (default: config.toml)")
    metrics.add_argument("--out", help="where to write live metrics (default: reports/metrics_live.json)")
    metrics.set_defaults(func=cmd_metrics)
    rec = sub.add_parser("record-sample", help="write the dump date, hashes and pool counts to LIVE_PLAN.md")
    rec.add_argument("--config", help="config file (default: config.toml)")
    rec.set_defaults(func=cmd_record_sample)
    smp = sub.add_parser("sample", help="draw the live sample from the Podcast Index dump")
    smp.add_argument("--dump", required=True, help="path to the dump's SQLite file")
    smp.add_argument("--dump-date", help="UTC date of the dump, YYYY-MM-DD")
    smp.add_argument("--schema", action="store_true", help="only print the dump's columns and the mapping")
    smp.add_argument("--counts", action="store_true", help="only print the count left after each step; no draw")
    smp.add_argument("--config", help="config file (default: config.toml)")
    smp.set_defaults(func=cmd_sample)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

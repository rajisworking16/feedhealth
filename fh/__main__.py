"""Command line entry point: python -m fh <command>."""

import argparse
import sys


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


def cmd_dashboard(args):
    import duckdb

    from fh import dashboard
    from fh.demo import DEMO_DB, ROOT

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
        print("Live metrics come from the live run, which is not built yet (Gate 3).")
        return 2
    path = metrics.write_json(metrics.demo_metrics(), metrics.DEMO_METRICS)
    print(f"Wrote {path.relative_to(metrics.ROOT)} (demo: synthetic feeds, not a result)")
    return 0


def not_built(args):
    print(f"'{args.command}' is not built yet.")
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fh", description="FeedHealth")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="full pipeline on the sample feeds; no keys, no internet").set_defaults(func=cmd_demo)
    sub.add_parser("dashboard", help="write reports/dashboard.html from the demo database").set_defaults(
        func=cmd_dashboard)
    poll = sub.add_parser("poll", help="one live polling round (optional)")
    poll.add_argument("--live", action="store_true", required=True)
    poll.set_defaults(func=not_built)
    metrics = sub.add_parser("metrics", help="write the metrics files")
    metrics.add_argument("--live", action="store_true")
    metrics.set_defaults(func=cmd_metrics)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

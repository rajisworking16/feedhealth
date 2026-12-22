"""Command line entry point: python -m fh <command>."""

import argparse
import sys


def cmd_demo(args):
    from fh.demo import health_table, run_demo

    con, manifest = run_demo()
    last = manifest["rounds"][-1]
    print(f"Demo finished: {len(manifest['rounds'])} rounds. Health as of {last['as_of']} ({last['run_id']}):\n")
    print(f"{'feed':22} {'checks tripped':32} {'freshness':9} {'cadence d':>9} {'open gap d':>10} {'eps':>4}")
    for feed_id, tripped, fresh, cadence, gap, count in health_table(con, last["run_id"]):
        cadence = "" if cadence is None else f"{cadence:.1f}"
        gap = "" if gap is None else f"{gap:.1f}"
        print(f"{feed_id:22} {tripped or '-':32} {fresh or '':9} {cadence:>9} {gap:>10} {count:>4}")
    return 0


def not_built(args):
    print(f"'{args.command}' is not built yet.")
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fh", description="FeedHealth")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="full pipeline on the sample feeds; no keys, no internet").set_defaults(func=cmd_demo)
    sub.add_parser("dashboard", help="write reports/dashboard.html").set_defaults(func=not_built)
    poll = sub.add_parser("poll", help="one live polling round (optional)")
    poll.add_argument("--live", action="store_true", required=True)
    poll.set_defaults(func=not_built)
    metrics = sub.add_parser("metrics", help="write the metrics files")
    metrics.add_argument("--live", action="store_true")
    metrics.set_defaults(func=not_built)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

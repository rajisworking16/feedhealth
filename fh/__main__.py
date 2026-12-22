"""Command line entry point: python -m fh <command>."""

import argparse
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fh", description="FeedHealth")
    parser.add_argument("command", choices=["demo", "dashboard", "poll", "metrics"])
    parser.parse_args(argv)
    print("Not built yet.")
    return 2


if __name__ == "__main__":
    sys.exit(main())

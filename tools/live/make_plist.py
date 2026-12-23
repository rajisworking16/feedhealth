"""Print the launchd job for the live run.

Paths are filled in on the polling machine and never committed. Usage:

    python tools/live/make_plist.py > ~/Library/LaunchAgents/local.feedhealth.poll.plist

The job starts `fh poll --live` every `launch_check_seconds` (config.toml) and
once as soon as it is loaded, which after a restart is at login. Each call
works out from the schedule and the live database which round, if any, is
due, so a round runs once whether the Mac was awake, asleep or restarted, as
long as a call comes within the late limit.

--every SECONDS replaces the check interval. It is only for rehearsing
against the local fixture server with a short schedule.
"""

import argparse
import tomllib
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="local.feedhealth.poll")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--python", default=str(ROOT / ".venv" / "bin" / "python"))
    ap.add_argument("--every", type=int, help="rehearsal only: check every N seconds")
    args = ap.parse_args()

    config = Path(args.config).resolve()
    live = tomllib.loads(config.read_text())["live"]
    data_dir = Path(live["data_dir"])
    if not data_dir.is_absolute():
        data_dir = config.parent / data_dir
    log = data_dir / "launchd.log"
    every = args.every or live["launch_check_seconds"]

    # -u: stdout is a file here, so unbuffered keeps every line even if a round is killed.
    argv = [args.python, "-u", "-m", "fh", "poll", "--live", "--config", str(config)]
    print(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{escape(args.label)}</string>
  <key>ProgramArguments</key><array>{"".join(f"<string>{escape(a)}</string>" for a in argv)}</array>
  <key>WorkingDirectory</key><string>{escape(str(ROOT))}</string>
  <key>StartInterval</key><integer>{int(every)}</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>""")


if __name__ == "__main__":
    main()

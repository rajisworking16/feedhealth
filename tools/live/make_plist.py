"""Print the launchd job that runs one live round at each planned time.

Paths are filled in on the polling machine and never committed. Usage:

    python tools/live/make_plist.py > ~/Library/LaunchAgents/local.feedhealth.poll.plist

--every SECONDS replaces the calendar schedule with a fixed interval. It is
only for rehearsing against the local fixture server with a short schedule.
"""

import argparse
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]


def calendar_hours(live):
    start = datetime.fromisoformat(live["start_local"])
    step = live["interval_hours"]
    if step % 1 or 24 % step:
        sys.exit("interval_hours must divide 24 for a daily calendar schedule")
    return sorted({(start.hour + int(step) * k) % 24 for k in range(24 // int(step))}), start.minute


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="local.feedhealth.poll")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--python", default=str(ROOT / ".venv" / "bin" / "python"))
    ap.add_argument("--every", type=int, help="rehearsal only: run every N seconds")
    args = ap.parse_args()

    config = Path(args.config).resolve()
    live = tomllib.loads(config.read_text())["live"]
    data_dir = Path(live["data_dir"])
    if not data_dir.is_absolute():
        data_dir = config.parent / data_dir
    log = data_dir / "launchd.log"

    if args.every:
        schedule = f"  <key>StartInterval</key><integer>{args.every}</integer>"
    else:
        hours, minute = calendar_hours(live)
        entries = "".join(f"<dict><key>Hour</key><integer>{h}</integer><key>Minute</key>"
                          f"<integer>{minute}</integer></dict>" for h in hours)
        # If the Mac is asleep at one of these times, launchd runs the job on
        # wake; `fh poll --live` then decides whether that round is late or missed.
        schedule = f"  <key>StartCalendarInterval</key><array>{entries}</array>"

    # -u: stdout is a file here, so unbuffered keeps every line even if a round is killed.
    argv = [args.python, "-u", "-m", "fh", "poll", "--live", "--config", str(config)]
    print(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{escape(args.label)}</string>
  <key>ProgramArguments</key><array>{"".join(f"<string>{escape(a)}</string>" for a in argv)}</array>
  <key>WorkingDirectory</key><string>{escape(str(ROOT))}</string>
{schedule}
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>""")


if __name__ == "__main__":
    main()

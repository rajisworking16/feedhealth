"""The launchd job the live run uses, generated from config.toml."""

import plistlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def plist(*args):
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "live" / "make_plist.py"), *args],
                         capture_output=True, check=True).stdout
    return plistlib.loads(out)


def test_calendar_schedule_matches_the_plan():
    job = plist()
    assert job["Label"] == "local.feedhealth.poll"
    assert sorted(e["Hour"] for e in job["StartCalendarInterval"]) == [0, 6, 12, 18]
    assert {e["Minute"] for e in job["StartCalendarInterval"]} == {0}
    assert "StartInterval" not in job


def test_job_runs_one_live_poll_unbuffered_and_logs_to_the_live_folder():
    job = plist()
    argv = job["ProgramArguments"]
    # -u: with stdout going to a file, Python would otherwise buffer it, and a
    # round killed partway (a shutdown, say) would leave nothing in the log.
    assert argv[1:6] == ["-u", "-m", "fh", "poll", "--live"]
    assert job["StandardOutPath"] == job["StandardErrorPath"]
    assert job["StandardOutPath"].endswith("data/live/launchd.log")

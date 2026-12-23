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


def test_job_checks_every_five_minutes_and_at_load():
    # A calendar trigger fires once per planned time: if the Mac is off then,
    # or the job isn't loaded, that round is lost even though it could still
    # run within the late limit. A check every 300 s, and one as soon as the
    # job is loaded (at login after a restart), lets `fh poll --live` run the
    # due round whenever the Mac is back inside that limit.
    job = plist()
    assert job["Label"] == "local.feedhealth.poll"
    assert job["StartInterval"] == 300
    assert job["RunAtLoad"] is True
    assert "StartCalendarInterval" not in job


def test_rehearsal_interval_overrides_the_check_interval():
    job = plist("--every", "20")
    assert job["StartInterval"] == 20
    assert job["RunAtLoad"] is True


def test_job_runs_one_live_poll_unbuffered_and_logs_to_the_live_folder():
    job = plist()
    argv = job["ProgramArguments"]
    # -u: with stdout going to a file, Python would otherwise buffer it, and a
    # round killed partway (a shutdown, say) would leave nothing in the log.
    assert argv[1:6] == ["-u", "-m", "fh", "poll", "--live"]
    assert job["StandardOutPath"] == job["StandardErrorPath"]
    assert job["StandardOutPath"].endswith("data/live/launchd.log")

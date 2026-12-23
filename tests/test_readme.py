"""The README may only state numbers that come from the metrics files or config.toml.

Numbers sit between markers that name their source:
  <!-- m:demo.feeds_polled -->14<!-- /m -->        from reports/metrics.json
  <!-- m:live.feeds_polled -->...<!-- /m -->       from reports/metrics_live.json
  <!-- c:health.stale_multiplier -->2.0<!-- /c --> from config.toml
"""

import contextlib
import io
import json
import re
import tomllib
from pathlib import Path

from fh import metrics
from fh.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
METRIC = re.compile(r"<!-- m:([\w.]+) -->(.*?)<!-- /m -->")
CONFIG = re.compile(r"<!-- c:([\w.]+) -->(.*?)<!-- /c -->")


def metric_markers(text):
    return METRIC.findall(text)


def check_metrics(text, demo, live):
    """Returns a list of mismatches; empty means the README agrees with the files."""
    problems = []
    for key, shown in metric_markers(text):
        source = key.split(".")[0]
        data = {"demo": demo, "live": live}.get(source)
        if data is None:
            problems.append(f"{key}: no metrics file for '{source}'")
            continue
        want = metrics.fmt(key, metrics.lookup(data, key))
        if shown != want:
            problems.append(f"{key}: README says {shown}, metrics file says {want}")
    return problems


def load(path):
    return json.loads(path.read_text()) if path.exists() else None


def test_readme_numbers_match_metrics_files():
    markers = metric_markers(README)
    assert any(k.startswith("demo.") for k, _ in markers)
    assert check_metrics(README, load(metrics.DEMO_METRICS), load(metrics.LIVE_METRICS)) == []


def test_a_changed_number_is_caught():
    demo = load(metrics.DEMO_METRICS)
    tampered = README.replace("<!-- m:demo.feeds_polled -->14<!-- /m -->",
                              "<!-- m:demo.feeds_polled -->15<!-- /m -->")
    assert tampered != README
    assert check_metrics(tampered, demo, None) == ["demo.feeds_polled: README says 15, metrics file says 14"]


def test_no_live_numbers_without_metrics_live_json():
    if metrics.LIVE_METRICS.exists():
        return
    live = [k for k, _ in metric_markers(README) if k.startswith("live.")]
    assert live == [], "README shows live numbers but reports/metrics_live.json is missing"


def headline_problems(text, live):
    """An incomplete live run may show only its run summary, never a measure."""
    if live is None or live["live"]["run"]["headline_allowed"]:
        return []
    return [k for k, _ in metric_markers(text) if k.startswith("live.") and not k.startswith("live.run.")]


def test_incomplete_live_run_shows_no_measures():
    assert headline_problems(README, load(metrics.LIVE_METRICS)) == []
    incomplete = {"live": {"run": {"headline_allowed": False}}}
    text = "<!-- m:live.run.rounds_completed -->7<!-- /m --> <!-- m:live.headline.bytes_saved_share -->x<!-- /m -->"
    assert headline_problems(text, incomplete) == ["live.headline.bytes_saved_share"]


def test_live_marker_without_live_file_fails():
    text = "<!-- m:live.feeds_polled -->100<!-- /m -->"
    assert check_metrics(text, load(metrics.DEMO_METRICS), None) == ["live.feeds_polled: no metrics file for 'live'"]


def test_readme_thresholds_match_config():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    markers = CONFIG.findall(README)
    assert markers
    for key, shown in markers:
        value = cfg
        for part in key.split("."):
            value = value[part]
        assert shown == str(value), key


def test_every_threshold_in_config_is_in_readme():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    listed = {k for k, _ in CONFIG.findall(README)}
    for section in ("health", "decide", "quarantine"):
        for key in cfg[section]:
            assert f"{section}.{key}" in listed, f"{section}.{key} missing from README"
    for key, value in cfg["poller"].items():
        if isinstance(value, (int, float)):
            assert f"poller.{key}" in listed, f"poller.{key} missing from README"


def test_sample_output_matches_the_demo(tmp_path, monkeypatch):
    import fh.demo
    monkeypatch.setattr(fh.demo, "DEMO_DB", tmp_path / "demo.duckdb")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        main(["demo"])
    block = re.search(r"<!-- demo-output -->\n```\n(.*?)\n```\n<!-- /demo-output -->", README, re.S)
    assert block and block.group(1) == out.getvalue().rstrip("\n")


def test_renew_is_never_shown_without_its_flags():
    # Allowed: a full call ("RENEW, WATCH: STALE"), or a line that talks about
    # the flags or defines RENEW.
    for line in README.splitlines():
        for _ in re.finditer(r"RENEW(?!, WATCH:)", line):
            assert "WATCH" in line or "no reliability reason to drop" in line, line


def test_status_line():
    assert "Status: built, awaiting audit." in README
    for banned in ("deployed", "in production", "used by a network"):
        assert banned not in README.lower()


CAVEAT = "after the holidays"


def caveat_problems(text):
    """Live numbers whose paragraph or list item doesn't say when the run was.

    The live run is January 11 to 13, 2027, about two weeks after the
    Christmas and New Year holidays, from a sample set by a December 19 dump.
    Some shows may still be on a holiday break, which means fewer new
    episodes, more 304s and possibly higher savings, so no live number may
    appear without that caveat beside it.
    """
    problems = []
    for block in re.split(r"\n\s*\n|\n(?=\s*[-*] )", text):
        keys = [k for k, _ in metric_markers(block) if k.startswith("live.")]
        if keys and CAVEAT not in block:
            problems += keys
    return problems


def test_every_live_number_sits_next_to_the_holiday_caveat():
    assert CAVEAT in README
    assert "Over Christmas" not in README  # the old caveat, for the December dates
    assert caveat_problems(README) == []


def test_a_live_number_without_the_holiday_caveat_is_caught():
    text = ("Intro.\n\n- Saved <!-- m:live.headline.bytes_saved_share -->x<!-- /m --> of bytes.\n"
            "- Two weeks after the holidays, savings may be higher: "
            "<!-- m:live.run.rounds_completed -->12<!-- /m --> rounds.\n")
    assert caveat_problems(text) == ["live.headline.bytes_saved_share"]


def unsourced_counts(text):
    """Comma-grouped counts written outside a marker or a code block.

    A count like 4,453 is a measurement. In the README it must come from a
    metrics file through a marker; hand-typed counts belong in LIVE_PLAN.md.
    """
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"<!-- ([mc]):[\w.]+ -->.*?<!-- /\1 -->", "", text)
    return re.findall(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?![\w,])", text)


def test_no_hand_typed_counts_in_readme():
    assert unsourced_counts(README) == []


def test_a_hand_typed_count_is_caught():
    text = "The index flags 5,000 rows. <!-- m:live.feeds_polled -->1,200<!-- /m -->\n```\n9,999\n```\n"
    assert unsourced_counts(text) == ["5,000"]

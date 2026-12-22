"""Checks on the sample data itself, so a broken fixture fails loudly."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEEDS = ROOT / "data" / "sample_feeds"
VALID_CHECKS = {
    "none", "STALE", "DEAD", "CADENCE_BREAK", "GUID_CHURN", "SHOW_COMPLETE", "SHORT_HISTORY",
    "EPISODES_QUARANTINED", "QUARANTINED:UNPARSEABLE", "QUARANTINED:STRUCTURE_CHANGED", "FETCH_FAILED",
}


def load_manifest():
    return json.loads((FEEDS / "manifest.json").read_text())


def test_manifest_has_all_fourteen_fixtures():
    assert len(load_manifest()["feeds"]) == 14


def test_every_file_in_manifest_exists_and_every_round_is_listed():
    manifest = load_manifest()
    round_numbers = {str(r["round"]) for r in manifest["rounds"]}
    assert len(round_numbers) >= 3
    for feed_id, feed in manifest["feeds"].items():
        assert set(feed["rounds"]) == round_numbers, feed_id
        assert feed["expected_check"] in VALID_CHECKS, feed_id
        for spec in feed["rounds"].values():
            if spec["file"] is not None:
                assert (FEEDS / spec["file"]).is_file(), spec["file"]


def test_only_example_domains_are_used():
    import re

    for path in list(FEEDS.iterdir()) + list((ROOT / "data").glob("catalogue_sample_*.json")):
        if path.is_file():
            # Namespace URIs such as xmlns:itunes are fixed identifiers from the
            # format spec, not hosts anything fetches, so they are skipped.
            text = re.sub(r'xmlns(:\w+)?="[^"]*"', "", path.read_text())
            for host in re.findall(r"https?://([^/\"'?<>\s]+)", text):
                assert host.endswith(".example"), f"{path.name}: {host}"


def test_catalogue_samples_differ_by_a_new_and_a_vanished_show():
    one = {f["id"] for f in json.loads((ROOT / "data" / "catalogue_sample_1.json").read_text())["feeds"]}
    two = {f["id"] for f in json.loads((ROOT / "data" / "catalogue_sample_2.json").read_text())["feeds"]}
    assert two - one and one - two

"""The static dashboard: escapes feed text, never shows RENEW bare, labels old data."""

import re

import pytest

from fh import dashboard
from fh.demo import run_demo


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    con, _ = run_demo(tmp_path_factory.mktemp("demo") / "demo.duckdb")
    return con


def test_every_row_is_rendered(demo):
    page = dashboard.render(demo, "Demo.")
    assert page.count('<tr class="') == 14


def test_feed_text_is_escaped(demo):
    demo.execute("UPDATE feeds SET title = '<script>alert(1)</script>' WHERE feed_id = 'healthy_weekly'")
    try:
        page = dashboard.render(demo, "Demo.")
    finally:
        demo.execute("UPDATE feeds SET title = 'Harbor Lights Weekly' WHERE feed_id = 'healthy_weekly'")
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_renew_calls_always_show_their_flags(demo):
    page = dashboard.render(demo, "Demo.")
    calls = re.findall(r'<tr class="renew">.*?<td><b>(.*?)</b></td>', page)
    assert calls and all(c.startswith("RENEW, WATCH: ") and len(c) > len("RENEW, WATCH: ") for c in calls)


def test_quarantined_feed_shows_last_known_and_previous(demo):
    page = dashboard.render(demo, "Demo.")
    row = next(r for r in page.split("<tr ") if "structure_changed" in r)
    assert "NOT_RATED: QUARANTINED" in row
    assert "previous: PROMOTE" in row and "as of 2026-12-01" in row
    assert "last known, from payload of 2026-12-01" in row


def test_same_database_renders_the_same_page(demo):
    assert dashboard.render(demo, "Demo.") == dashboard.render(demo, "Demo.")

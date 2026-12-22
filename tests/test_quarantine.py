"""One test per reason code, plus the rules around them."""

from datetime import timedelta

import pytest

from fh import db, episodes, pipeline, poller
from fh.config import load_config
from fh.fixture_server import FixtureServer, Route
from helpers import AS_OF, MISSING, feed, item, weekly

CFG = load_config()


class Harness:
    """Serve one feed body per round through the real fixture server and pipeline."""

    def __init__(self, server, client):
        self.server, self.client = server, client
        self.con = db.connect()
        self.round = 0

    def poll(self, body, etag=None, as_of=None):
        self.round += 1
        self.server.set_routes({"/f": Route(body=body, etag=etag)})
        as_of = as_of or AS_OF + timedelta(days=self.round - 1)
        out = pipeline.poll_round(self.con, CFG, [("f", self.server.url("/f"))], f"r{self.round}", self.round,
                                  as_of, self.client, poller.HostPacer(0), sleep=lambda s: None,
                                  naive_arm=False)
        return out["f"]

    def rows(self, run=None):
        run = run or f"r{self.round}"
        return self.con.execute(
            "SELECT item_index, level, reason, other_reasons, guid FROM quarantine WHERE run_id = ? ORDER BY item_index",
            [run]).fetchall()

    def state(self):
        return pipeline.load_state(self.con, "f")

    def episode_count(self):
        return self.con.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]


@pytest.fixture
def h():
    with FixtureServer() as server, poller.make_client(CFG.poller) as client:
        yield Harness(server, client)


# ---- feed level ----

def test_unparseable_broken_xml(h):
    h.poll(b"<rss><channel><item></channel></rss>")
    assert h.rows() == [(-1, "feed", "UNPARSEABLE", None, None)]
    assert h.state()["quarantined"] and h.episode_count() == 0


def test_unparseable_html_page_with_status_200(h):
    h.poll(b"<!DOCTYPE html><html><body><p>moved<br></p></body></html>")
    assert h.rows()[0][2] == "UNPARSEABLE"


def test_unparseable_well_formed_but_not_a_feed(h):
    h.poll(b"<html><body>hello</body></html>")
    assert h.rows()[0][2] == "UNPARSEABLE"


def test_structure_changed_when_required_field_disappears(h):
    h.poll(weekly(6))
    no_enclosures = feed(*[item(n, enclosure=MISSING) for n in range(1, 7)])
    h.poll(no_enclosures)
    assert h.rows() == [(-1, "feed", "STRUCTURE_CHANGED", None, None)]
    assert h.state()["quarantine_reason"] == "STRUCTURE_CHANGED"


def test_structure_changed_when_format_changes(h):
    h.poll(weekly(6))
    h.poll(b'<feed xmlns="http://www.w3.org/2005/Atom"><title>x</title></feed>')
    assert h.rows()[0][2] == "STRUCTURE_CHANGED"


def test_a_few_items_missing_a_field_is_not_a_structure_change(h):
    h.poll(weekly(6))
    # 2 of 6 missing enclosures: under half, so episode level, not feed level.
    mixed = feed(*[item(n, enclosure=MISSING if n <= 2 else None) for n in range(1, 7)])
    h.poll(mixed)
    assert [r[2] for r in h.rows()] == ["MISSING_ENCLOSURE", "MISSING_ENCLOSURE"]
    assert not h.state()["quarantined"]


def test_new_optional_tags_are_not_a_structure_change(h):
    h.poll(weekly(6))
    h.poll(feed(*[item(n, extra="<itunes:episode>9</itunes:episode><podcast:new xmlns:podcast='x'>1</podcast:new>")
                  for n in range(1, 7)], channel_extra="<itunes:author>Someone</itunes:author>"))
    assert h.rows() == [] and not h.state()["quarantined"]


def test_feed_leaves_quarantine_when_payload_matches_accepted_structure(h):
    h.poll(weekly(6))
    h.poll(feed(*[item(n, enclosure=MISSING) for n in range(1, 7)]))
    assert h.state()["quarantined"]
    h.poll(weekly(7))
    assert not h.state()["quarantined"] and h.rows() == []


def test_304_on_a_quarantined_feed_leaves_it_quarantined(h):
    bad = b"<html>moved</html"
    assert h.poll(bad, etag='"q1"') == "OK"
    assert h.poll(bad, etag='"q1"') == "NOT_MODIFIED"
    assert h.state()["quarantined"] and h.state()["quarantine_reason"] == "UNPARSEABLE"


# ---- episode level ----

def test_missing_guid(h):
    h.poll(feed(item(1), item(2, guid=MISSING), item(3, guid="   ")))
    assert [(r[0], r[2]) for r in h.rows()] == [(1, "MISSING_GUID"), (2, "MISSING_GUID")]
    assert h.episode_count() == 1


def test_bad_date_unreadable_missing_and_future(h):
    future = (AS_OF + timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    h.poll(feed(item(1), item(2, pub="last tuesday"), item(3, pub=MISSING), item(4, pub=future),
                item(5, pub="2026-11-01T10:00:00Z")))
    assert [(r[0], r[2]) for r in h.rows()] == [(1, "BAD_DATE"), (2, "BAD_DATE"), (3, "BAD_DATE"), (4, "BAD_DATE")]


def test_missing_enclosure(h):
    h.poll(feed(item(1), item(2, enclosure=MISSING), item(3), item(4)))
    assert [(r[0], r[2]) for r in h.rows()] == [(1, "MISSING_ENCLOSURE")]


def test_duplicate_guid_quarantines_every_item_sharing_it(h):
    h.poll(feed(item(1), item(2, guid="same"), item(3, guid="same"), item(4)))
    assert [(r[0], r[2], r[4]) for r in h.rows()] == [(1, "DUPLICATE_GUID", "same"), (2, "DUPLICATE_GUID", "same")]
    assert h.episode_count() == 2


def test_exact_repeat_of_an_item_is_not_a_duplicate(h):
    h.poll(feed(item(1), item(2), item(2), item(3)))
    assert h.rows() == [] and h.episode_count() == 3


def test_several_failures_keep_first_code_as_primary_and_list_the_rest(h):
    h.poll(feed(item(1), item(2, guid=MISSING, pub="nonsense", enclosure=MISSING), item(3), item(4)))
    assert h.rows() == [(1, "episode", "MISSING_GUID", "BAD_DATE,MISSING_ENCLOSURE", None)]


def test_raw_payload_is_kept(h):
    body = b"<rss><channel><title>broken</channel></rss>"
    h.poll(body)
    assert h.con.execute("SELECT raw_payload FROM quarantine").fetchone()[0] == body
    h.poll(feed(item(1), item(2, enclosure=MISSING, title="Lost audio"), item(3)))
    raw = h.con.execute("SELECT raw_payload FROM quarantine WHERE run_id = 'r2'").fetchone()[0]
    assert b"<title>Lost audio</title>" in raw and raw.startswith(b"<item")  # lxml keeps namespace declarations


def test_failed_store_does_not_save_validators(h, monkeypatch):
    h.poll(weekly(6), etag='"v1"')

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(episodes, "ingest", boom)
    assert h.poll(weekly(7), etag='"v2"') == "STORE_FAILED"
    # The new ETag must not be saved, or the next poll would 304 and lose episode 7.
    assert h.state()["etag"] == '"v1"'
    assert h.con.execute("SELECT outcome, error FROM poll_log WHERE run_id = 'r2'").fetchone() == (
        "STORE_FAILED", "RuntimeError: disk full")
    monkeypatch.undo()
    assert h.poll(weekly(7), etag='"v2"') == "OK"
    assert h.episode_count() == 7


def test_entities_are_not_resolved(h, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    body = (f'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY xxe SYSTEM "file://{secret}">]>'
            '<rss><channel>' + item(1, title="&xxe;") + item(2) + item(3) + '</channel></rss>').encode()
    h.poll(body)
    titles = [r[0] for r in h.con.execute("SELECT title FROM episodes").fetchall()]
    assert not any("TOPSECRET" in (t or "") for t in titles)


def test_entity_expansion_bomb_is_not_expanded(h):
    body = ('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
            '<rss><channel>' + item(1, title="&c;") + '</channel></rss>').encode()
    h.poll(body)
    titles = [r[0] for r in h.con.execute("SELECT title FROM episodes").fetchall()]
    assert all(len(t or "") < 100 for t in titles)

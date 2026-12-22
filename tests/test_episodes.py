"""Episode identity: GUID history, churn matching, and its guards."""

from datetime import timedelta

from fh import db, episodes, pipeline
from fh.config import load_config
from fh.parse import parse_feed
from helpers import AS_OF, feed, item

CFG = load_config()


def ingest(con, body, run="r1", as_of=AS_OF):
    items = parse_feed(body, 10_000_000).items
    return episodes.ingest(con, "f", items, run, as_of)


def table(con, name):
    return con.execute(f"SELECT * FROM {name} ORDER BY ALL").fetchall()


def test_enclosure_key_drops_query_and_fragment():
    assert episodes.enclosure_key("HTTPS://Audio.Example/a/1.mp3?src=x#t=1") == "https://audio.example/a/1.mp3"


def test_same_payload_twice_gives_no_duplicates():
    con = db.connect()
    body = feed(item(1), item(2), item(3))
    ingest(con, body)
    before = {t: table(con, t) for t in ["episodes", "episode_guids", "guid_churn"]}
    assert ingest(con, body) == []
    assert {t: table(con, t) for t in before} == before
    assert len(before["episodes"]) == 3


def test_new_guid_same_enclosure_is_churn():
    con = db.connect()
    ingest(con, feed(item(1), item(2)))
    churn = ingest(con, feed(item(1, guid="new-1", enclosure="https://audio.test.example/1.mp3?tracking=abc"),
                             item(2)), run="r2")
    assert churn == [{"episode_id": 1, "old_guid": "urn:test:1", "new_guid": "new-1", "matched_by": "enclosure"}]
    assert con.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 2
    assert con.execute("SELECT guid FROM episode_guids WHERE episode_id = 1 ORDER BY guid").fetchall() == [
        ("new-1",), ("urn:test:1",)]
    assert con.execute("SELECT current_guid FROM episodes WHERE episode_id = 1").fetchone()[0] == "new-1"


def test_new_guid_new_enclosure_same_title_and_day_is_churn():
    con = db.connect()
    ingest(con, feed(item(1), item(2)))
    churn = ingest(con, feed(item(1, guid="new-1", enclosure="https://cdn2.test.example/x.mp3"), item(2)), run="r2")
    assert [c["matched_by"] for c in churn] == ["title_date"]


def test_shared_enclosure_url_is_not_churn_when_original_guid_still_present():
    con = db.connect()
    ingest(con, feed(item(1, enclosure="https://audio.test.example/trailer.mp3"), item(2)))
    # A new episode reuses the trailer file, while episode 1 is still in the feed.
    churn = ingest(con, feed(item(3, title="Bonus", enclosure="https://audio.test.example/trailer.mp3"),
                             item(1, enclosure="https://audio.test.example/trailer.mp3"), item(2)), run="r2")
    assert churn == []
    assert con.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 3


def test_ambiguous_enclosure_match_is_not_used():
    con = db.connect()
    shared = "https://audio.test.example/placeholder.mp3"
    ingest(con, feed(item(1, enclosure=shared), item(2, enclosure=shared)))
    churn = ingest(con, feed(item(5, guid="x", title="Other", enclosure=shared)), run="r2")
    assert churn == []  # two stored episodes share that URL, so it says nothing


def test_episode_that_leaves_the_feed_is_kept():
    con = db.connect()
    ingest(con, feed(item(1), item(2), item(3)))
    ingest(con, feed(item(1), item(2)), run="r2")
    assert con.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 3
    assert con.execute("SELECT last_seen_run FROM episodes WHERE current_guid = 'urn:test:3'").fetchone()[0] == "r1"


def test_churn_is_logged_once_with_its_run():
    con = db.connect()
    ingest(con, feed(item(1)))
    changed = feed(item(1, guid="new-1"))
    ingest(con, changed, run="r2", as_of=AS_OF + timedelta(days=1))
    ingest(con, changed, run="r3", as_of=AS_OF + timedelta(days=2))
    assert con.execute("SELECT run_id, matched_by FROM guid_churn").fetchall() == [("r2", "enclosure")]

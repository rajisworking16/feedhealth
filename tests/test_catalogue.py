from pathlib import Path

from fh import catalogue, db
from fh.db import parse_utc

DATA = Path(__file__).resolve().parent.parent / "data"


def snap(sid, taken, feeds):
    return {
        "snapshot_id": sid,
        "taken_at": parse_utc(taken),
        "source": "test",
        "feeds": [{"feed_id": f, "url": u, "title": f} for f, u in feeds],
    }


def table(con, name):
    return con.execute(f"SELECT * FROM {name} ORDER BY ALL").fetchall()


def test_diff_finds_new_vanished_and_url_changed():
    prev = {"a": "https://a.example/rss", "b": "https://b.example/rss", "c": "https://c.example/rss"}
    cur = {"a": "https://a.example/rss", "b": "https://b.example/new", "d": "https://d.example/rss"}
    assert catalogue.diff_entries(prev, cur) == {"b": "url_changed", "c": "vanished", "d": "new"}


def test_sample_snapshots_diff():
    con = db.connect()
    catalogue.ingest_snapshot(con, catalogue.load_snapshot(DATA / "catalogue_sample_1.json"))
    catalogue.ingest_snapshot(con, catalogue.load_snapshot(DATA / "catalogue_sample_2.json"))
    assert catalogue.changes_for(con, "sample-2") == {"bad_episodes": "new", "retired_show": "vanished"}
    active = [f for f, _ in catalogue.active_feeds(con)]
    assert len(active) == 14
    assert "retired_show" not in active
    # A vanished show stays in the registry, marked inactive.
    assert con.execute("SELECT active FROM feeds WHERE feed_id = 'retired_show'").fetchone() == (False,)


def test_rerun_gives_identical_tables():
    con = db.connect()
    s1 = catalogue.load_snapshot(DATA / "catalogue_sample_1.json")
    s2 = catalogue.load_snapshot(DATA / "catalogue_sample_2.json")
    catalogue.ingest_snapshot(con, s1)
    catalogue.ingest_snapshot(con, s2)
    before = {t: table(con, t) for t in ["catalogue_snapshots", "catalogue_entries", "catalogue_changes", "feeds"]}
    catalogue.ingest_snapshot(con, s2)
    catalogue.ingest_snapshot(con, s1)
    after = {t: table(con, t) for t in before}
    assert before == after


def test_load_order_does_not_change_the_diff():
    one = snap("one", "2026-01-01T00:00:00Z", [("a", "u1"), ("b", "u2")])
    two = snap("two", "2026-02-01T00:00:00Z", [("b", "u2"), ("c", "u3")])
    forward, backward = db.connect(), db.connect()
    catalogue.ingest_snapshot(forward, one)
    catalogue.ingest_snapshot(forward, two)
    catalogue.ingest_snapshot(backward, two)
    catalogue.ingest_snapshot(backward, one)
    assert table(forward, "catalogue_changes") == table(backward, "catalogue_changes")
    assert catalogue.changes_for(forward, "two") == {"a": "vanished", "c": "new"}

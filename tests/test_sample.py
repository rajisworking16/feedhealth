"""Sampling rules on a tiny synthetic dump shaped like the expected schema."""

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from fh import sample
from fh.config import load_config

LIVE = load_config().live
DUMP_DATE = date(2027, 1, 5)
MIDNIGHT = datetime(2027, 1, 5, tzinfo=timezone.utc)


def ts(dt):
    return int(dt.timestamp())


def make_dump(path, rows):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE podcasts (id INTEGER PRIMARY KEY, url TEXT, title TEXT, dead INTEGER,
                   episodeCount INTEGER, newestItemPubdate INTEGER, newestEnclosureUrl TEXT, podcastGuid TEXT)""")
    con.executemany("INSERT INTO podcasts VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    return path


def row(i, url=None, dead=0, episodes=10, newest=None, enclosure="https://cdn.x.example/a.mp3", guid=None):
    url = url or f"https://feeds.x.example/{i}"
    newest = ts(MIDNIGHT - timedelta(days=5)) if newest is None else newest
    return (i, url, f"Show {i}", dead, episodes, newest, enclosure, guid)


def groups(rows, tmp_path):
    con = sample.connect_dump(make_dump(tmp_path / "dump.db", rows))
    return sample.build_groups(sample.load_rows(con), DUMP_DATE, LIVE.active_days, LIVE.active_future_days)


def test_pool_rules(tmp_path):
    rows = [row(1), row(2, url="ftp://x.example/feed"), row(3, episodes=0), row(4, enclosure=""),
            row(5, enclosure=None), row(6, url="  HTTPS://feeds.x.example/six ")]
    active, dormant, counts = groups(rows, tmp_path)
    assert sorted(r["id"] for r in active + dormant) == [1, 6]
    assert counts["left_out_by_pool_rules"] == 4


def test_dead_entries_are_dropped_but_quiet_shows_are_kept(tmp_path):
    old = ts(MIDNIGHT - timedelta(days=400))
    active, dormant, counts = groups([row(1, dead=1), row(2, newest=old)], tmp_path)
    assert counts["dead"] == 1
    assert [r["id"] for r in dormant] == [2] and active == []


def test_duplicates_by_normalized_url_and_by_guid_keep_the_lowest_id(tmp_path):
    rows = [
        row(10, url="https://Feeds.X.example/show/"),
        row(11, url="HTTPS://feeds.x.example/show#top"),   # same feed as 10
        row(12, url="https://feeds.x.example/show?id=2"),  # query kept: a different feed
        row(13, guid="g-1"),
        row(14, guid="g-1"),                                # same GUID as 13
        row(15, guid=""),
        row(16, guid=""),                                   # empty GUIDs never match
    ]
    active, _, counts = groups(rows, tmp_path)
    assert [r["id"] for r in active] == [10, 12, 13, 15, 16]
    assert counts["duplicates"] == 2


def test_an_unparseable_url_does_not_stop_the_draw(tmp_path):
    rows = [
        row(1, url="http://[bad/feed"),
        row(2, url="http://[bad/feed"),     # same raw URL: a duplicate
        row(3, url=" http://[bad/feed "),   # same after stripping spaces
        row(4, url="http://[other/feed"),
        row(5),
    ]
    active, _, counts = groups(rows, tmp_path)
    assert [r["id"] for r in active] == [1, 4, 5]
    assert counts["duplicates"] == 2
    # Keyed on the raw URL. Seen at the duplicate step: 4; kept in a pool: 2.
    # A drawn one stays in the sample and the poller logs it as INVALID_URL.
    assert (counts["unparseable_urls_seen"], counts["unparseable_urls_kept"]) == (4, 2)


def test_dead_is_removed_before_duplicates(tmp_path):
    # The lower id is dead, so the live copy is the one kept.
    active, _, counts = groups([row(1, url="https://a.example/f", dead=1), row(2, url="https://a.example/f")],
                               tmp_path)
    assert [r["id"] for r in active] == [2] and counts["dead"] == 1 and counts["duplicates"] == 0


def test_active_boundary_is_90_days_before_the_dump_date(tmp_path):
    cutoff = MIDNIGHT - timedelta(days=LIVE.active_days)
    rows = [row(1, newest=ts(cutoff)), row(2, newest=ts(cutoff) - 1)]
    active, dormant, _ = groups(rows, tmp_path)
    assert [r["id"] for r in active] == [1] and [r["id"] for r in dormant] == [2]


# Corrected before the draw: a newest episode up to 1 day after the dump date
# is active, anything later is dormant. The test this replaces had a date 3
# days ahead counting as active, which the corrected rule makes dormant.

NEXT_DAY = MIDNIGHT + timedelta(days=1)       # 2027-01-06 00:00 UTC, the first moment "after" the dump date
LIMIT = MIDNIGHT + timedelta(days=2)          # 2027-01-07 00:00 UTC, the first moment past the 1-day allowance


def test_newest_up_to_one_day_after_the_dump_date_is_active_and_counted(tmp_path):
    rows = [row(1, newest=ts(MIDNIGHT + timedelta(hours=23))),  # on the dump date: not "after"
            row(2, newest=ts(NEXT_DAY)),
            row(3, newest=ts(LIMIT) - 1)]
    active, dormant, counts = groups(rows, tmp_path)
    assert [r["id"] for r in active] == [1, 2, 3] and dormant == []
    assert counts["active_with_newest_after_dump_date"] == 2
    assert counts["dormant_with_newest_too_far_ahead"] == 0


def test_newest_more_than_one_day_after_the_dump_date_is_dormant_and_counted(tmp_path):
    rows = [row(1, newest=ts(LIMIT)), row(2, newest=ts(MIDNIGHT + timedelta(days=3))),
            row(3, newest=ts(MIDNIGHT + timedelta(days=4000)))]
    active, dormant, counts = groups(rows, tmp_path)
    assert active == [] and [r["id"] for r in dormant] == [1, 2, 3]
    assert counts["dormant_with_newest_too_far_ahead"] == 3
    assert counts["active_with_newest_after_dump_date"] == 0


def test_the_allowance_is_one_day():
    assert LIVE.active_future_days == 1


def test_no_readable_newest_date_is_dormant(tmp_path):
    active, dormant, counts = groups([row(1, newest=0), row(2, newest="soon")], tmp_path)
    assert active == [] and len(dormant) == 2 and counts["dormant_with_no_newest_date"] == 2


def test_draw_is_fixed_by_the_seed_and_sizes(tmp_path):
    recent, old = ts(MIDNIGHT - timedelta(days=3)), ts(MIDNIGHT - timedelta(days=300))
    rows = [row(i, newest=recent) for i in range(1, 201)] + [row(i, newest=old) for i in range(201, 301)]
    dump = make_dump(tmp_path / "dump.db", rows)
    first = sample.make_sample(dump, DUMP_DATE, LIVE)
    second = sample.make_sample(dump, DUMP_DATE, LIVE)
    assert first == second
    picked = first["feeds"]
    assert sum(f["group"] == "active" for f in picked) == LIVE.active_count
    assert sum(f["group"] == "dormant" for f in picked) == LIVE.dormant_count
    assert len({f["feed_id"] for f in picked}) == len(picked)
    assert first["counts"]["active_pool"] == 200 and first["counts"]["dormant_pool"] == 100
    other = sample.make_sample(dump, DUMP_DATE, replace(LIVE, seed=LIVE.seed + 1))
    assert other["feeds"] != picked


def test_draw_does_not_depend_on_row_order(tmp_path):
    recent = ts(MIDNIGHT - timedelta(days=3))
    old = ts(MIDNIGHT - timedelta(days=300))
    rows = [row(i, newest=recent) for i in range(1, 101)] + [row(i, newest=old) for i in range(101, 131)]
    a = sample.make_sample(make_dump(tmp_path / "a.db", rows), DUMP_DATE, LIVE)["feeds"]
    b = sample.make_sample(make_dump(tmp_path / "b.db", list(reversed(rows))), DUMP_DATE, LIVE)["feeds"]
    assert a == b


def test_too_small_a_pool_stops(tmp_path):
    dump = make_dump(tmp_path / "dump.db", [row(i) for i in range(1, 10)])
    with pytest.raises(sample.SampleError, match="active pool has 9"):
        sample.make_sample(dump, DUMP_DATE, LIVE)


def test_a_missing_column_stops_before_drawing(tmp_path):
    path = tmp_path / "dump.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE podcasts (id INTEGER, url TEXT)")
    con.close()
    info = sample.describe(path)
    assert info["mapping"]["url"] == ("url", True)
    assert info["mapping"]["dead"] == ("dead", False)
    with pytest.raises(sample.SampleError, match="confirm the mapping"):
        sample.make_sample(path, DUMP_DATE, LIVE)


def test_dump_is_opened_read_only(tmp_path):
    con = sample.connect_dump(make_dump(tmp_path / "dump.db", [row(1)]))
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM podcasts")


def test_counts_option_shows_pool_sizes_without_drawing(tmp_path, capsys):
    import shutil

    from fh.__main__ import main
    from fh.config import DEFAULT_PATH

    shutil.copy(DEFAULT_PATH, tmp_path / "config.toml")
    dump = make_dump(tmp_path / "dump.db", [row(i) for i in range(1, 4)])
    code = main(["sample", "--dump", str(dump), "--dump-date", "2027-01-05", "--counts",
                 "--config", str(tmp_path / "config.toml")])
    out = capsys.readouterr().out
    assert code == 0
    assert "active_pool" in out and "dormant_pool" in out and "nothing drawn" in out
    assert not (tmp_path / "data").exists()  # no sample, no live folder

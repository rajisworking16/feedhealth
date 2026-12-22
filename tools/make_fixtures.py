"""Generate the synthetic sample feeds, manifest, and catalogue snapshots.

Run from the repo root:  python tools/make_fixtures.py

Every show name and domain here is invented, and every domain ends in .example.
No real feed was copied. Each feed is modelled on a failure case seen in real
podcast feeds, so the demo has something to catch.

The output is deterministic: running this twice gives byte-identical files.
"""

import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
FEEDS_DIR = ROOT / "data" / "sample_feeds"

ROUNDS = [
    {"round": 1, "run_id": "demo-r1", "as_of": "2026-12-01T12:00:00Z"},
    {"round": 2, "run_id": "demo-r2", "as_of": "2026-12-02T12:00:00Z"},
    {"round": 3, "run_id": "demo-r3", "as_of": "2026-12-03T12:00:00Z"},
]


def utc(y, m, d, h=10):
    return datetime(y, m, d, h, 0, tzinfo=timezone.utc)


def every(last, days, count):
    """count dates, newest first, `days` apart, ending at `last`."""
    return [last - timedelta(days=days * i) for i in range(count)]


def rfc822(dt):
    return format_datetime(dt, usegmt=True)


def item_xml(guid, title, pub, enclosure, season=None, extra=""):
    """One <item>. Pass None for a field to leave its element out."""
    lines = ["    <item>"]
    if title is not None:
        lines.append(f"      <title>{escape(title)}</title>")
    if guid is not None:
        lines.append(f'      <guid isPermaLink="false">{escape(guid)}</guid>')
    if pub is not None:
        text = pub if isinstance(pub, str) else rfc822(pub)
        lines.append(f"      <pubDate>{escape(text)}</pubDate>")
    if enclosure is not None:
        lines.append(f'      <enclosure url="{escape(enclosure)}" length="1000000" type="audio/mpeg"/>')
    if season is not None:
        lines.append(f"      <itunes:season>{season}</itunes:season>")
    if extra:
        lines.append(extra)
    lines.append("    </item>")
    return "\n".join(lines)


def rss(title, link, items, complete=False, channel_extra=""):
    complete_tag = "\n    <itunes:complete>Yes</itunes:complete>" if complete else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">\n'
        "  <channel>\n"
        f"    <title>{escape(title)}</title>\n"
        f"    <link>{escape(link)}</link>\n"
        "    <description>Synthetic test feed. Not a real show.</description>\n"
        "    <language>en</language>"
        f"{complete_tag}{channel_extra}\n"
        + "\n".join(items)
        + "\n  </channel>\n</rss>\n"
    )


def simple_feed(slug, title, dates, guid_prefix=None, enclosure_suffix="", seasons=None, complete=False):
    host = f"media.{slug.replace('_', '-')}.example"
    guid_prefix = guid_prefix or f"urn:{slug}:ep-"
    items = []
    n = len(dates)
    for i, pub in enumerate(dates):
        number = n - i  # newest item has the highest episode number
        season = seasons[i] if seasons else None
        items.append(
            item_xml(
                guid=f"{guid_prefix}{number:03d}",
                title=f"{title} episode {number}",
                pub=pub,
                enclosure=f"https://{host}/audio/ep{number:03d}.mp3{enclosure_suffix}",
                season=season,
            )
        )
    return rss(title, f"https://{host}/", items, complete=complete)


def write(name, text):
    path = FEEDS_DIR / name
    # newline="\n" so the bytes are the same on every OS
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def same_every_round(file, etag=None, last_modified=None):
    return {str(r["round"]): {"file": file, "etag": etag, "last_modified": last_modified} for r in ROUNDS}


# The decision each feed should get in the last round, under the rules agreed
# at Gate 1. flags are the NOT_RATED reasons, the WATCH flags for RENEW, or
# DEAD for DROP, in the order decide.py lists them.
EXPECTED_DECISIONS = {
    "healthy_weekly": ("PROMOTE", []),
    "healthy_daily": ("PROMOTE", []),
    "no_validators": ("PROMOTE", []),
    "ignores_conditional": ("PROMOTE", []),
    "stale": ("RENEW", ["STALE"]),
    "dead": ("DROP", ["DEAD"]),
    "cadence_break": ("RENEW", ["CADENCE_BREAK"]),
    # Churn was seen in round 2; round 3 is a 304 and must still report it.
    "guid_churn": ("RENEW", ["GUID_CHURN"]),
    "completed": ("NOT_RATED", ["SHOW_COMPLETE"]),
    "short_history": ("NOT_RATED", ["SHORT_HISTORY"]),
    "bad_episodes": ("RENEW", ["EPISODES_QUARANTINED"]),
    "unparseable": ("NOT_RATED", ["QUARANTINED"]),
    # Rated PROMOTE in round 1, before the quarantine. Shown as previous only.
    "structure_changed": ("NOT_RATED", ["QUARANTINED"]),
    "fetch_fails": ("NOT_RATED", ["FETCH_FAILED"]),
}


def build():
    FEEDS_DIR.mkdir(parents=True, exist_ok=True)
    feeds = {}

    def add(feed_id, title, purpose, expected_check, rounds, honors_conditional=True,
            status=200, content_type="application/rss+xml"):
        feeds[feed_id] = {
            "title": title,
            "purpose": purpose,
            "expected_check": expected_check,
            "expected_decision": {"outcome": EXPECTED_DECISIONS[feed_id][0],
                                  "flags": EXPECTED_DECISIONS[feed_id][1]},
            "status": status,
            "content_type": content_type,
            "honors_conditional": honors_conditional,
            "rounds": rounds,
        }

    # 1. healthy_weekly: weekly, unchanged every round, weak ETag only.
    write("healthy_weekly.xml", simple_feed("healthy_weekly", "Harbor Lights Weekly",
                                            every(utc(2026, 11, 30), 7, 12)))
    add("healthy_weekly", "Harbor Lights Weekly", "Trips nothing, sends a weak ETag", "none",
        same_every_round("healthy_weekly.xml", etag='W/"hw-1"'))

    # 2. healthy_daily: a new episode every round, Last-Modified only.
    #    The feed lists only its 14 newest episodes, so old ones fall off.
    daily_rounds = {}
    for r, last in zip(ROUNDS, [utc(2026, 12, 1, 6), utc(2026, 12, 2, 6), utc(2026, 12, 3, 6)]):
        name = f"healthy_daily_r{r['round']}.xml"
        dates = every(last, 1, 14)
        # Episode numbers must stay attached to the same date across rounds.
        base = (last - utc(2026, 11, 18, 6)).days + 1
        items = []
        for i, pub in enumerate(dates):
            number = base - i
            items.append(item_xml(f"urn:healthy_daily:ep-{number:03d}", f"Morning Ledger {number}", pub,
                                  f"https://media.healthy-daily.example/audio/ep{number:03d}.mp3"))
        write(name, rss("Morning Ledger", "https://media.healthy-daily.example/", items))
        daily_rounds[str(r["round"])] = {
            "file": name, "etag": None, "last_modified": rfc822(last + timedelta(minutes=5)),
        }
    add("healthy_daily", "Morning Ledger", "Trips nothing, new episode each round, Last-Modified only",
        "none", daily_rounds)

    # 3. no_validators: healthy, but the server sends no ETag or Last-Modified.
    write("no_validators.xml", simple_feed("no_validators", "Quiet Orchard",
                                           every(utc(2026, 11, 30), 3, 10)))
    add("no_validators", "Quiet Orchard", "Healthy, sends no ETag or Last-Modified", "none",
        same_every_round("no_validators.xml"))

    # 4. ignores_conditional: sends validators but always answers 200.
    write("ignores_conditional.xml", simple_feed("ignores_conditional", "Static Signal",
                                                 every(utc(2026, 11, 29), 7, 10)))
    add("ignores_conditional", "Static Signal", "Healthy, sends validators but always returns 200", "none",
        same_every_round("ignores_conditional.xml", etag='"ic-1"',
                         last_modified="Sun, 29 Nov 2026 10:05:00 GMT"),
        honors_conditional=False)

    # 5. stale: weekly show, last episode three weeks before the final as_of.
    write("stale.xml", simple_feed("stale", "Copper Kettle Talks", every(utc(2026, 11, 12), 7, 12)))
    add("stale", "Copper Kettle Talks", "Open gap past the stale limit, short of dead", "STALE",
        same_every_round("stale.xml", etag='"st-1"'))

    # 6. dead: weekly show, silent for three months.
    write("dead.xml", simple_feed("dead", "Lantern Hour", every(utc(2026, 9, 1), 7, 12)))
    add("dead", "Lantern Hour", "Open gap past the dead limit", "DEAD",
        same_every_round("dead.xml", etag='"dd-1"'))

    # 7. cadence_break: weekly, fresh now, with one 35-day closed gap that
    #    also lines up with a new season.
    recent = every(utc(2026, 11, 30), 7, 5)       # Nov 30 back to Nov 2
    older = every(utc(2026, 9, 28), 7, 7)         # Sep 28 back to Aug 17
    seasons = [2] * len(recent) + [1] * len(older)
    write("cadence_break.xml", simple_feed("cadence_break", "Field Notes From Nowhere", recent + older,
                                           seasons=seasons))
    add("cadence_break", "Field Notes From Nowhere", "Fresh now, with one long closed gap", "CADENCE_BREAK",
        same_every_round("cadence_break.xml", etag='"cb-1"'))

    # 8. guid_churn: round 1 uses URN GUIDs; from round 2 the host "migrated
    #    CMS" and every episode has a new GUID and a tracking query string on
    #    the enclosure. Same episodes otherwise.
    churn_dates = every(utc(2026, 11, 30), 7, 12)
    write("guid_churn_r1.xml", simple_feed("guid_churn", "Sunfield Stories", churn_dates))
    write("guid_churn_r2.xml", simple_feed("guid_churn", "Sunfield Stories", churn_dates,
                                           guid_prefix="https://sunfield-stories.example/?p=1",
                                           enclosure_suffix="?src=feed2"))
    add("guid_churn", "Sunfield Stories", "Same episodes get new GUIDs in round 2", "GUID_CHURN", {
        "1": {"file": "guid_churn_r1.xml", "etag": '"gc-1"', "last_modified": None},
        "2": {"file": "guid_churn_r2.xml", "etag": '"gc-2"', "last_modified": None},
        "3": {"file": "guid_churn_r2.xml", "etag": '"gc-2"', "last_modified": None},
    })

    # 9. completed: the show says it is finished.
    write("completed.xml", simple_feed("completed", "The Last Lighthouse", every(utc(2026, 11, 30), 7, 10),
                                       complete=True))
    add("completed", "The Last Lighthouse", "itunes:complete set to Yes", "SHOW_COMPLETE",
        same_every_round("completed.xml", etag='"cp-1"'))

    # 10. short_history: too few episodes to learn a cadence.
    write("short_history.xml", simple_feed("short_history", "Brand New Brew", every(utc(2026, 11, 30), 7, 3)))
    add("short_history", "Brand New Brew", "Too few episodes to learn a cadence", "SHORT_HISTORY",
        same_every_round("short_history.xml", etag='"sh-1"'))

    # 11. bad_episodes: 12 valid weekly episodes plus one bad item per
    #     episode-level reason code. DUPLICATE_GUID needs two items by nature.
    host = "media.bad-episodes.example"
    good_dates = every(utc(2026, 11, 30), 7, 12)
    items = []
    for i, pub in enumerate(good_dates):
        number = 12 - i
        items.append(item_xml(f"urn:bad_episodes:ep-{number:03d}", f"Patchwork Radio {number}", pub,
                              f"https://{host}/audio/ep{number:03d}.mp3"))
    items.append(item_xml(None, "Patchwork Radio bonus: no guid", utc(2026, 11, 27),
                          f"https://{host}/audio/bonus-a.mp3"))
    items.append(item_xml("urn:bad_episodes:bonus-b", "Patchwork Radio bonus: bad date", "sometime last week",
                          f"https://{host}/audio/bonus-b.mp3"))
    items.append(item_xml("urn:bad_episodes:bonus-c", "Patchwork Radio bonus: no audio", utc(2026, 11, 26), None))
    items.append(item_xml("urn:bad_episodes:dup", "Patchwork Radio live part 1", utc(2026, 11, 25),
                          f"https://{host}/audio/live1.mp3"))
    items.append(item_xml("urn:bad_episodes:dup", "Patchwork Radio live part 2", utc(2026, 11, 24),
                          f"https://{host}/audio/live2.mp3"))
    write("bad_episodes.xml", rss("Patchwork Radio", f"https://{host}/", items))
    add("bad_episodes", "Patchwork Radio", "One bad item per episode-level reason code, the rest valid",
        "EPISODES_QUARANTINED", same_every_round("bad_episodes.xml", etag='"be-1"'))

    # 12. unparseable: the host serves an HTML page with status 200.
    write("unparseable.html",
          "<!DOCTYPE html>\n<html>\n<head><title>Page moved</title></head>\n"
          "<body>\n<p>Our podcast has a new home.<br>\nPlease update your app.</p>\n</body>\n</html>\n")
    add("unparseable", "Driftwood Daily", "HTML page with status 200", "QUARANTINED:UNPARSEABLE",
        same_every_round("unparseable.html", etag='"up-1"'), content_type="text/html")

    # 13. structure_changed: round 2 drops every enclosure.
    sc_dates = every(utc(2026, 11, 30), 7, 12)
    write("structure_changed_r1.xml", simple_feed("structure_changed", "Northwind Notebook", sc_dates))
    items = []
    # Same episodes as round 1 plus one new one, all without enclosures.
    for i, pub in enumerate([utc(2026, 12, 2, 6)] + sc_dates[:11]):
        number = 13 - i
        items.append(item_xml(f"urn:structure_changed:ep-{number:03d}", f"Northwind Notebook episode {number}",
                              pub, None,
                              extra=f"      <link>https://media.structure-changed.example/ep{number:03d}</link>"))
    write("structure_changed_r2.xml", rss("Northwind Notebook", "https://media.structure-changed.example/", items))
    add("structure_changed", "Northwind Notebook", "Round 2 drops the enclosure from every item",
        "QUARANTINED:STRUCTURE_CHANGED", {
            "1": {"file": "structure_changed_r1.xml", "etag": '"sc-1"', "last_modified": None},
            "2": {"file": "structure_changed_r2.xml", "etag": '"sc-2"', "last_modified": None},
            "3": {"file": "structure_changed_r2.xml", "etag": '"sc-2"', "last_modified": None},
        })

    # 14. fetch_fails: the feed URL returns 404.
    add("fetch_fails", "Ghost Signal", "Returns 404", "FETCH_FAILED",
        same_every_round(None), status=404)

    manifest = {
        "note": "Synthetic feeds. Every show and domain is invented. expected_decision is for the last round.",
        "rounds": ROUNDS,
        "feeds": feeds,
    }
    with open(FEEDS_DIR / "manifest.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=2, sort_keys=False)
        f.write("\n")

    # Catalogue snapshots, shaped like a tiny slice of a podcast directory.
    # Snapshot 2 adds bad_episodes and loses retired_show.
    def entry(feed_id, title):
        return {"id": feed_id, "url": f"https://feeds.{feed_id.replace('_', '-')}.example/rss", "title": title}

    all_feeds = [entry(fid, f["title"]) for fid, f in feeds.items()]
    snap1 = [e for e in all_feeds if e["id"] != "bad_episodes"] + [entry("retired_show", "Yesterday's Hour")]
    snap2 = all_feeds
    for name, snap_id, taken, rows in [
        ("catalogue_sample_1.json", "sample-1", "2026-11-28T00:00:00Z", snap1),
        ("catalogue_sample_2.json", "sample-2", "2026-12-01T00:00:00Z", snap2),
    ]:
        with open(ROOT / "data" / name, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"snapshot_id": snap_id, "taken_at": taken, "source": "synthetic sample",
                       "feeds": sorted(rows, key=lambda e: e["id"])}, f, indent=2)
            f.write("\n")


if __name__ == "__main__":
    build()
    print(f"wrote fixtures to {FEEDS_DIR}")

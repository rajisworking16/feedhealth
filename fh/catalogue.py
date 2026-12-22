"""Ingest catalogue snapshots and diff them.

A snapshot is a file, not a stream, so ingesting the same file twice must give
the same tables. Each snapshot is diffed against the one taken just before it
(by taken_at), not against whatever was ingested last, so the order you load
files in doesn't change the diff.
"""

import json

from fh.db import parse_utc, to_db


def load_snapshot(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    feeds = []
    for row in raw["feeds"]:
        feeds.append({"feed_id": str(row["id"]), "url": row["url"], "title": row.get("title")})
    return {
        "snapshot_id": raw["snapshot_id"],
        "taken_at": parse_utc(raw["taken_at"]),
        "source": raw.get("source"),
        "feeds": feeds,
    }


def diff_entries(previous, current):
    """previous and current map feed_id -> url. Returns {feed_id: change}."""
    changes = {}
    for feed_id, url in current.items():
        if feed_id not in previous:
            changes[feed_id] = "new"
        elif previous[feed_id] != url:
            changes[feed_id] = "url_changed"
    for feed_id in previous:
        if feed_id not in current:
            changes[feed_id] = "vanished"
    return changes


def ingest_snapshot(con, snapshot):
    sid = snapshot["snapshot_id"]
    con.execute("BEGIN TRANSACTION")
    try:
        # Replace this snapshot's rows so a rerun can't duplicate them.
        con.execute("DELETE FROM catalogue_entries WHERE snapshot_id = ?", [sid])
        con.execute("DELETE FROM catalogue_snapshots WHERE snapshot_id = ?", [sid])
        con.execute(
            "INSERT INTO catalogue_snapshots VALUES (?, ?, ?, ?)",
            [sid, to_db(snapshot["taken_at"]), snapshot["source"], len(snapshot["feeds"])],
        )
        for feed in snapshot["feeds"]:
            con.execute(
                "INSERT INTO catalogue_entries VALUES (?, ?, ?, ?)",
                [sid, feed["feed_id"], feed["url"], feed["title"]],
            )
        _recompute_changes(con)
        _rebuild_registry(con)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _snapshot_order(con):
    rows = con.execute("SELECT snapshot_id FROM catalogue_snapshots ORDER BY taken_at, snapshot_id").fetchall()
    return [r[0] for r in rows]


def _entries(con, sid):
    rows = con.execute("SELECT feed_id, url FROM catalogue_entries WHERE snapshot_id = ?", [sid]).fetchall()
    return dict(rows)


def _recompute_changes(con):
    # Loading an older snapshot late changes the diff of the one after it,
    # so every diff is recomputed. Catalogue snapshots are few; this is cheap.
    con.execute("DELETE FROM catalogue_changes")
    previous = {}
    for sid in _snapshot_order(con):
        current = _entries(con, sid)
        for feed_id, change in sorted(diff_entries(previous, current).items()):
            con.execute("INSERT INTO catalogue_changes VALUES (?, ?, ?)", [sid, feed_id, change])
        previous = current


def _rebuild_registry(con):
    """feeds = every feed ever seen; active = in the latest snapshot."""
    order = _snapshot_order(con)
    latest = order[-1]
    seen = {}
    for sid in order:
        rows = con.execute(
            "SELECT feed_id, url, title FROM catalogue_entries WHERE snapshot_id = ?", [sid]
        ).fetchall()
        for feed_id, url, title in rows:
            if feed_id not in seen:
                seen[feed_id] = {"first": sid}
            seen[feed_id].update(url=url, title=title, last=sid)
    con.execute("DELETE FROM feeds")
    for feed_id in sorted(seen):
        info = seen[feed_id]
        con.execute(
            "INSERT INTO feeds VALUES (?, ?, ?, ?, ?, ?)",
            [feed_id, info["url"], info["title"], info["last"] == latest, info["first"], info["last"]],
        )


def changes_for(con, snapshot_id):
    rows = con.execute(
        "SELECT feed_id, change FROM catalogue_changes WHERE snapshot_id = ? ORDER BY feed_id", [snapshot_id]
    ).fetchall()
    return dict(rows)


def active_feeds(con):
    """[(feed_id, url)] in a fixed order."""
    return con.execute("SELECT feed_id, url FROM feeds WHERE active ORDER BY feed_id").fetchall()

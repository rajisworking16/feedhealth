"""Draw the live sample from the Podcast Index database dump.

The rules are in LIVE_PLAN.md and the numbers in config.toml, both committed
before the dump was downloaded. This module applies them in order and counts
what each step removes.

COLUMNS maps the names the rules use to the dump's column names. It is a
guess until the dump's schema has been read with `fh sample --schema`; it is
then confirmed or corrected, and shown for approval, before the draw. The
rules do not change to fit the schema.
"""

import hashlib
import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

TABLE = "podcasts"
COLUMNS = {
    "id": "id",
    "url": "url",
    "dead": "dead",
    "episode_count": "episodeCount",
    "newest_pub": "newestItemPubdate",       # expected: unix seconds
    "newest_enclosure": "newestEnclosureUrl",
    "guid": "podcastGuid",
}


class SampleError(Exception):
    """The dump or the rules can't give a valid sample. Stop and ask."""


def connect_dump(path):
    # Read-only, so nothing here can change the dump.
    return sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)


def describe(path, table=TABLE, columns=COLUMNS):
    """The dump's tables and columns, and which mapped columns exist."""
    con = connect_dump(path)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    found = {}
    for t in tables:
        found[t] = [(r[1], r[2]) for r in con.execute(f'PRAGMA table_info("{t}")')]
    present = {name for name, _ in found.get(table, [])}
    mapping = {rule: (col, col in present) for rule, col in columns.items()}
    return {"tables": found, "table": table, "mapping": mapping}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_url(url):
    """Same feed if equal after this: scheme and host lowercased, fragment and trailing slash removed.

    Returns (key, parsed). A URL urlsplit can't parse (an unclosed [, say)
    keeps its stripped raw text as its key, and parsed is False.
    """
    raw = url.strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw, False
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, "")), True


def to_datetime(value):
    """A newest-episode timestamp (unix seconds) as aware UTC, or None if missing or unreadable."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def load_rows(con, table=TABLE, columns=COLUMNS):
    cols = ", ".join(f'"{columns[k]}"' for k in ("id", "url", "dead", "episode_count", "newest_pub",
                                                 "newest_enclosure", "guid"))
    for row in con.execute(f'SELECT {cols} FROM "{table}" ORDER BY "{columns["id"]}"'):
        yield dict(zip(("id", "url", "dead", "episode_count", "newest_pub", "newest_enclosure", "guid"), row))


def in_pool(r):
    """Step 2: an http(s) feed URL, at least one episode, and a newest enclosure URL."""
    url = (r["url"] or "").strip().lower()
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    try:
        if int(r["episode_count"] or 0) < 1:
            return False
    except (TypeError, ValueError):
        return False
    return bool((r["newest_enclosure"] or "").strip())


def is_dead(r):
    try:
        return int(r["dead"] or 0) != 0
    except (TypeError, ValueError):
        return False


def build_groups(rows, dump_date, active_days, future_days):
    """Steps 2 to 5. Returns (active, dormant, counts); groups are lists of rows sorted by id.

    Active: newest episode from midnight UTC of the dump date minus
    active_days, up to but not including midnight UTC that ends the dump date
    plus future_days. With future_days = 1, an episode dated any time on the
    day after the dump date is active; from the day after that, dormant.
    """
    counts = {"rows_in_dump": 0, "left_out_by_pool_rules": 0, "dead": 0, "duplicates": 0,
              "active_pool": 0, "dormant_pool": 0, "active_with_newest_after_dump_date": 0,
              "dormant_with_newest_too_far_ahead": 0, "dormant_with_no_newest_date": 0, "unparseable_urls_seen": 0, "unparseable_urls_kept": 0}
    midnight = datetime(dump_date.year, dump_date.month, dump_date.day, tzinfo=timezone.utc)
    cutoff = midnight - timedelta(days=active_days)
    after_dump_date = midnight + timedelta(days=1)
    too_far_ahead = after_dump_date + timedelta(days=future_days)
    seen_urls, seen_guids = set(), set()
    active, dormant = [], []
    # Rows come sorted by id, so the first of any duplicate set is the lowest id.
    for r in rows:
        counts["rows_in_dump"] += 1
        if not in_pool(r):
            counts["left_out_by_pool_rules"] += 1
            continue
        if is_dead(r):
            counts["dead"] += 1
            continue
        url_key, parsed = normalize_url(r["url"])
        if not parsed:
            counts["unparseable_urls_seen"] += 1
        guid = (r["guid"] or "").strip()
        if url_key in seen_urls or (guid and guid in seen_guids):
            counts["duplicates"] += 1
            continue
        if not parsed:
            counts["unparseable_urls_kept"] += 1
        seen_urls.add(url_key)
        if guid:
            seen_guids.add(guid)
        newest = to_datetime(r["newest_pub"])
        if newest is not None and cutoff <= newest < too_far_ahead:
            active.append(r)
            if newest >= after_dump_date:
                counts["active_with_newest_after_dump_date"] += 1
        else:
            dormant.append(r)
            if newest is None:
                counts["dormant_with_no_newest_date"] += 1
            elif newest >= too_far_ahead:
                counts["dormant_with_newest_too_far_ahead"] += 1
    counts["active_pool"], counts["dormant_pool"] = len(active), len(dormant)
    return active, dormant, counts


def draw(active, dormant, live_cfg):
    """Step 6: one Random(seed), active first, then dormant. Each group sorted by id."""
    for name, group, want in (("active", active, live_cfg.active_count),
                              ("dormant", dormant, live_cfg.dormant_count)):
        if len(group) < want:
            raise SampleError(f"{name} pool has {len(group)} feeds, fewer than the {want} to draw")
    rng = random.Random(live_cfg.seed)
    by_id = lambda r: int(r["id"])  # noqa: E731
    picked_active = rng.sample(sorted(active, key=by_id), live_cfg.active_count)
    picked_dormant = rng.sample(sorted(dormant, key=by_id), live_cfg.dormant_count)
    return ([{"feed_id": str(r["id"]), "url": r["url"].strip(), "group": "active"} for r in picked_active]
            + [{"feed_id": str(r["id"]), "url": r["url"].strip(), "group": "dormant"} for r in picked_dormant])


def pools(dump_path, dump_date, live_cfg, table=TABLE, columns=COLUMNS):
    """Steps 2 to 5 on the dump, without drawing. Returns (active, dormant, counts)."""
    missing = [rule for rule, (_, ok) in describe(dump_path, table, columns)["mapping"].items() if not ok]
    if missing:
        raise SampleError(f"dump has no column for: {', '.join(missing)}; confirm the mapping first")
    con = connect_dump(dump_path)
    return build_groups(load_rows(con, table, columns), dump_date, live_cfg.active_days,
                        live_cfg.active_future_days)


def make_sample(dump_path, dump_date, live_cfg, table=TABLE, columns=COLUMNS):
    active, dormant, counts = pools(dump_path, dump_date, live_cfg, table, columns)
    feeds = draw(active, dormant, live_cfg)
    return {
        "dump": {"file": Path(dump_path).name, "sha256": sha256_file(dump_path), "date": dump_date.isoformat(),
                 "table": table, "columns": columns},
        "seed": live_cfg.seed,
        "active_days": live_cfg.active_days,
        "active_future_days": live_cfg.active_future_days,
        "counts": counts,
        "feeds": feeds,
    }


def write_sample(sample, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sample, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path

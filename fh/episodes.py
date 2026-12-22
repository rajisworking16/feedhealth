"""Episode identity and GUID history.

GUID is not the primary key. When a host changes GUIDs (a CMS migration, say),
keying on GUID would turn every episode into a duplicate. Episodes get our own
episode_id, and every GUID ever seen for an episode is kept in episode_guids.

Matching a payload item to a stored episode, first match wins:
1. Its GUID is already known for this feed.
2. Its enclosure URL, without query string, matches exactly one stored episode.
3. Its title and publish date (UTC day) match exactly one stored episode.
A match by 2 or 3 means the GUID changed: that's churn.

Known false positives for churn:
- A host re-uploads an episode under a new GUID on purpose (a fixed edit).
- A rerun with the same title on the same day as the original.
- Two episodes sharing one enclosure URL (trailers, a placeholder file).
To limit the last two, a fallback match is skipped when the stored episode's
own GUID is also in this payload: then they are two different episodes.

Feeds often list only their newest episodes. An episode that drops out of the
feed is not deleted; it is just not seen again.
"""

from urllib.parse import urlsplit

from fh.db import from_db, to_db


def enclosure_key(url):
    """Enclosure URL without query string or fragment, host lowercased.

    Hosts add tracking parameters (?src=feed2) that change nothing about the file.
    """
    if url is None:
        return None
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path}"


def _title_key(title):
    return title.strip().casefold() if title else None


def _load(con, feed_id):
    rows = con.execute("""
        SELECT episode_id, current_guid, title, pub_date, enclosure_key FROM episodes
        WHERE feed_id = ? ORDER BY episode_id
    """, [feed_id]).fetchall()
    episodes = {r[0]: {"episode_id": r[0], "current_guid": r[1], "title": r[2],
                       "pub_date": from_db(r[3]), "enclosure_key": r[4]} for r in rows}
    guids = dict(con.execute("SELECT guid, episode_id FROM episode_guids WHERE feed_id = ?", [feed_id]).fetchall())
    return episodes, guids


def _only(matches):
    return matches[0] if len(matches) == 1 else None


def find_fallback_match(item, episodes, guids_by_episode, payload_guids, claimed):
    """Match an item with an unknown GUID to a stored episode, or None."""
    candidates = [
        e for e in episodes.values()
        if e["episode_id"] not in claimed
        # If any GUID of this stored episode is still in the payload, the
        # stored episode is still there under its own GUID. Not the same one.
        and not (guids_by_episode.get(e["episode_id"], set()) & payload_guids)
    ]
    key = enclosure_key(item.enclosure_url)
    by_enclosure = _only([e for e in candidates if key and e["enclosure_key"] == key])
    if by_enclosure:
        return by_enclosure, "enclosure"
    title = _title_key(item.title)
    by_title_date = _only([
        e for e in candidates
        if title and _title_key(e["title"]) == title and e["pub_date"].date() == item.pub_date.date()
    ])
    if by_title_date:
        return by_title_date, "title_date"
    return None, None


def ingest(con, feed_id, items, run_id, as_of):
    """Store valid items. Returns the list of churn events found.

    Items passed here have already passed every episode check, so each has a
    GUID, a readable date and an enclosure.
    """
    episodes, guids = _load(con, feed_id)
    guids_by_episode = {}
    for guid, episode_id in guids.items():
        guids_by_episode.setdefault(episode_id, set()).add(guid)
    payload_guids = {i.guid for i in items}
    next_id = (con.execute("SELECT COALESCE(MAX(episode_id), 0) FROM episodes").fetchone()[0]) + 1
    claimed = set()
    churn = []

    for item in items:
        episode_id = guids.get(item.guid)
        if episode_id is None:
            match, matched_by = find_fallback_match(item, episodes, guids_by_episode, payload_guids, claimed)
            if match is not None:
                episode_id = match["episode_id"]
                event = {"episode_id": episode_id, "old_guid": match["current_guid"], "new_guid": item.guid,
                         "matched_by": matched_by}
                churn.append(event)
                con.execute("INSERT INTO guid_churn VALUES (?, ?, ?, ?, ?, ?, ?)",
                            [feed_id, episode_id, event["old_guid"], item.guid, matched_by, run_id, to_db(as_of)])
            else:
                episode_id = next_id
                next_id += 1
                con.execute("INSERT INTO episodes (episode_id, feed_id, first_seen_run) VALUES (?, ?, ?)",
                            [episode_id, feed_id, run_id])
                episodes[episode_id] = {"episode_id": episode_id}
            con.execute("INSERT INTO episode_guids VALUES (?, ?, ?, ?)", [feed_id, item.guid, episode_id, run_id])
            guids[item.guid] = episode_id
            guids_by_episode.setdefault(episode_id, set()).add(item.guid)

        claimed.add(episode_id)
        con.execute("""
            UPDATE episodes SET current_guid = ?, title = ?, pub_date = ?, enclosure_url = ?,
                   enclosure_key = ?, season = ?, last_seen_run = ?
            WHERE episode_id = ?
        """, [item.guid, item.title, to_db(item.pub_date), item.enclosure_url, enclosure_key(item.enclosure_url),
              item.season, run_id, episode_id])
        episodes[episode_id].update(current_guid=item.guid, title=item.title, pub_date=item.pub_date,
                                    enclosure_key=enclosure_key(item.enclosure_url))
    return churn

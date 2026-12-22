"""Reason-coded quarantine.

Nothing bad is dropped silently. A payload that can't be trusted as a whole
goes to quarantine as one feed-level row. A single bad episode goes to
quarantine on its own and the rest of the feed carries on.

Reason codes, in priority order. When an episode fails several checks, the
first one in this order is its primary reason and the rest are listed.
"""

from fh.parse import REQUIRED_FIELDS, field_present

UNPARSEABLE = "UNPARSEABLE"
STRUCTURE_CHANGED = "STRUCTURE_CHANGED"
MISSING_GUID = "MISSING_GUID"
BAD_DATE = "BAD_DATE"
MISSING_ENCLOSURE = "MISSING_ENCLOSURE"
DUPLICATE_GUID = "DUPLICATE_GUID"

REASON_ORDER = [UNPARSEABLE, STRUCTURE_CHANGED, MISSING_GUID, BAD_DATE, MISSING_ENCLOSURE, DUPLICATE_GUID]
FEED_LEVEL = {UNPARSEABLE, STRUCTURE_CHANGED}


def structure_of(parsed):
    """(format, required fields present in at least half the items)."""
    items = parsed.items
    if not items:
        return parsed.format, frozenset()
    fields = {name for name in REQUIRED_FIELDS
              if sum(field_present(i, name) for i in items) * 2 >= len(items)}
    return parsed.format, frozenset(fields)


def check_structure(parsed, accepted_format, accepted_fields, missing_share):
    """Compare a payload with the last accepted structure.

    Returns (reason, detail) for a feed-level problem, or None if the payload
    can go on to episode checks. New optional tags are never a structure change:
    only the format and the required fields are compared.
    """
    if accepted_format is None:
        # First payload we've seen for this feed. Atom is recognised but this
        # pipeline only reads RSS, which is what podcast directories require.
        if parsed.format != "rss2":
            return UNPARSEABLE, f"unsupported feed format: {parsed.format}"
        return None

    if parsed.format != accepted_format:
        return STRUCTURE_CHANGED, f"format changed from {accepted_format} to {parsed.format}"

    if accepted_fields and not parsed.items:
        return STRUCTURE_CHANGED, "feed had items and now has none"

    for name in sorted(accepted_fields):
        missing = sum(not field_present(i, name) for i in parsed.items)
        share = missing / len(parsed.items)
        if share > missing_share:
            return STRUCTURE_CHANGED, f"{name} missing from {missing} of {len(parsed.items)} items"
    return None


def _same_episode(a, b):
    return (a.title, a.pub_date_text, a.enclosure_url) == (b.title, b.pub_date_text, b.enclosure_url)


def episode_problems(items, as_of):
    """{item index: [reason codes in priority order]} for every bad item.

    Two different items sharing a GUID are both quarantined: we can't tell which
    one really owns it. An exact repeat of the same item is not a conflict.
    """
    problems = {}
    first_by_guid = {}
    for item in items:
        codes = []
        if item.guid is None:
            codes.append(MISSING_GUID)
        if item.pub_date is None or item.pub_date > as_of:
            codes.append(BAD_DATE)
        if item.enclosure_url is None:
            codes.append(MISSING_ENCLOSURE)
        if codes:
            problems[item.index] = codes

    groups = {}
    for item in items:
        if item.guid is not None:
            groups.setdefault(item.guid, []).append(item)
    for group in groups.values():
        distinct = []
        for item in group:
            if not any(_same_episode(item, d) for d in distinct):
                distinct.append(item)
        if len(distinct) > 1:
            for item in distinct:
                problems.setdefault(item.index, []).append(DUPLICATE_GUID)
    for codes in problems.values():
        codes.sort(key=REASON_ORDER.index)
    return problems


def exact_repeats(items):
    """Indexes of items that are exact copies of an earlier item with the same GUID."""
    seen = []
    repeats = set()
    for item in items:
        if item.guid is not None and any(item.guid == s.guid and _same_episode(item, s) for s in seen):
            repeats.add(item.index)
        else:
            seen.append(item)
    return repeats


def write_feed_row(con, run_id, feed_id, reason, detail, raw_payload):
    con.execute("INSERT INTO quarantine VALUES (?, ?, -1, 'feed', ?, NULL, NULL, ?, ?)",
                [run_id, feed_id, reason, detail, raw_payload])


def write_episode_row(con, run_id, feed_id, item, codes):
    primary, others = codes[0], codes[1:]
    con.execute("INSERT INTO quarantine VALUES (?, ?, ?, 'episode', ?, ?, ?, ?, ?)",
                [run_id, feed_id, item.index, primary, ",".join(others) or None, item.guid,
                 item.title, item.raw])

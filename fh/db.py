"""DuckDB schema and connection.

All timestamps are stored as naive TIMESTAMP values that mean UTC. DuckDB's
TIMESTAMPTZ converts to the session time zone on read, which would make the
same database give different values on different machines.
"""

from datetime import datetime, timezone

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalogue_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    taken_at    TIMESTAMP NOT NULL,
    source      TEXT,
    feed_count  INTEGER
);

CREATE TABLE IF NOT EXISTS catalogue_entries (
    snapshot_id TEXT,
    feed_id     TEXT,
    url         TEXT,
    title       TEXT,
    PRIMARY KEY (snapshot_id, feed_id)
);

-- new / vanished / url_changed, relative to the previous snapshot by taken_at
CREATE TABLE IF NOT EXISTS catalogue_changes (
    snapshot_id TEXT,
    feed_id     TEXT,
    change      TEXT,
    PRIMARY KEY (snapshot_id, feed_id)
);

-- The registry. active = present in the latest snapshot.
CREATE TABLE IF NOT EXISTS feeds (
    feed_id        TEXT PRIMARY KEY,
    url            TEXT,
    title          TEXT,
    active         BOOLEAN,
    first_snapshot TEXT,
    last_snapshot  TEXT
);

-- What we remember about each feed between polls.
CREATE TABLE IF NOT EXISTS feed_state (
    feed_id              TEXT PRIMARY KEY,
    etag                 TEXT,
    last_modified        TEXT,
    body_sha256          TEXT,     -- of the last stored payload
    has_accepted_payload BOOLEAN,
    accepted_format      TEXT,     -- structure of the last accepted payload
    accepted_fields      TEXT,     -- comma separated required fields it had
    quarantined          BOOLEAN,
    quarantine_reason    TEXT,
    complete             BOOLEAN,  -- itunes:complete = Yes in the last accepted payload
    episodes_quarantined INTEGER,  -- bad items in the last accepted payload, as of the last check
    accepted_at          TIMESTAMP,-- as_of of the run that accepted that payload
    accepted_body        BLOB,     -- that payload, so it can be judged again without a fetch
    recheck_at           TIMESTAMP -- earliest future pub date in it: judge it again once as_of passes this
);

-- One row per feed per run, conditional arm. This is the real pipeline.
CREATE TABLE IF NOT EXISTS poll_log (
    run_id             TEXT,
    feed_id            TEXT,
    round              INTEGER,
    as_of              TIMESTAMP,
    url                TEXT,
    sent_etag          TEXT,
    sent_last_modified TEXT,
    status             INTEGER,
    outcome            TEXT,      -- OK, NOT_MODIFIED, FETCH_FAILED, STORE_FAILED
    bytes_downloaded   BIGINT,    -- response body bytes on the wire, headers excluded
    got_etag           TEXT,
    got_last_modified  TEXT,
    body_sha256        TEXT,
    same_body          BOOLEAN,   -- 200 with the same body as the last stored payload
    attempts           INTEGER,
    error              TEXT,
    rechecked          BOOLEAN,   -- the stored payload was parsed again for a due date recheck
    PRIMARY KEY (run_id, feed_id)
);

-- The naive arm: a full GET every time. Only measured, never stored as data.
CREATE TABLE IF NOT EXISTS naive_poll_log (
    run_id           TEXT,
    feed_id          TEXT,
    round            INTEGER,
    status           INTEGER,
    outcome          TEXT,
    bytes_downloaded BIGINT,
    attempts         INTEGER,
    error            TEXT,
    PRIMARY KEY (run_id, feed_id)
);

-- episode_id is ours. GUIDs live in episode_guids because they can change.
CREATE TABLE IF NOT EXISTS episodes (
    episode_id     INTEGER PRIMARY KEY,
    feed_id        TEXT,
    current_guid   TEXT,
    title          TEXT,
    pub_date       TIMESTAMP,
    enclosure_url  TEXT,
    enclosure_key  TEXT,   -- enclosure URL without query string or fragment
    season         INTEGER,
    first_seen_run TEXT,
    last_seen_run  TEXT
);

CREATE TABLE IF NOT EXISTS episode_guids (
    feed_id        TEXT,
    guid           TEXT,
    episode_id     INTEGER,
    first_seen_run TEXT,
    PRIMARY KEY (feed_id, guid)
);

CREATE TABLE IF NOT EXISTS guid_churn (
    feed_id     TEXT,
    episode_id  INTEGER,
    old_guid    TEXT,
    new_guid    TEXT,
    matched_by  TEXT,      -- enclosure or title_date
    run_id      TEXT,
    observed_at TIMESTAMP, -- as_of of the run that saw it
    PRIMARY KEY (feed_id, new_guid)
);

-- item_index is -1 for a feed-level quarantine.
CREATE TABLE IF NOT EXISTS quarantine (
    run_id        TEXT,
    feed_id       TEXT,
    item_index    INTEGER,
    level         TEXT,
    reason        TEXT,
    other_reasons TEXT,
    guid          TEXT,
    detail        TEXT,
    raw_payload   BLOB,
    PRIMARY KEY (run_id, feed_id, item_index)
);

CREATE TABLE IF NOT EXISTS health (
    run_id           TEXT,
    feed_id          TEXT,
    as_of            TIMESTAMP,
    fetch_failed     BOOLEAN,
    fetch_error      TEXT,
    quarantined      BOOLEAN,
    quarantine_reason TEXT,
    episodes_quarantined INTEGER,
    complete         BOOLEAN,
    episode_count    INTEGER,
    short_history    BOOLEAN,
    last_episode_at  TIMESTAMP,
    cadence_days     DOUBLE,
    open_gap_days    DOUBLE,
    stale_limit_days DOUBLE,
    dead_limit_days  DOUBLE,
    freshness        TEXT,     -- FRESH, STALE, DEAD, or NULL if not computed
    break_limit_days DOUBLE,
    breaks           TEXT,     -- JSON list of closed gaps over the limit
    churn_count      INTEGER,
    churn_events     TEXT,     -- JSON list
    last_accepted_at TIMESTAMP,-- as_of of the run that accepted the payload this history comes from
    history_basis    TEXT,     -- current, last_known (feed quarantined or fetch failed), or NULL if none
    checks_tripped   TEXT,     -- comma separated
    PRIMARY KEY (run_id, feed_id)
);

-- One call per feed per run, made from that run's health row.
CREATE TABLE IF NOT EXISTS decisions (
    run_id         TEXT,
    feed_id        TEXT,
    as_of          TIMESTAMP,
    outcome        TEXT,      -- PROMOTE, RENEW, DROP, NOT_RATED
    flags          TEXT,      -- WATCH flags, NOT_RATED reasons, or DEAD; comma separated
    label          TEXT,      -- how the call is shown, flags included
    evidence       TEXT,      -- JSON list: check, observed, threshold, dates, basis
    previous_label TEXT,      -- NOT_RATED only: the last rated call, shown as previous
    previous_as_of TIMESTAMP,
    PRIMARY KEY (run_id, feed_id)
);
"""


def connect(path=":memory:"):
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    return con


def to_db(dt):
    """Aware datetime -> naive UTC for storage."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("refusing to store a naive datetime; times must be UTC-aware")
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def from_db(dt):
    """Naive UTC from storage -> aware datetime."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc)


def parse_utc(text):
    """Parse an ISO 8601 string like 2026-12-01T12:00:00Z into an aware UTC datetime."""
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp has no time zone: {text}")
    return dt.astimezone(timezone.utc)

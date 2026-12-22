"""What carries over between polls: churn, quarantined episodes, and stored
history once the feed stops giving us current data.

A 304 means nothing changed, so it must not reset anything the last accepted
payload told us. Time still passes, though, so anything that depends on as_of
has to be judged again.
"""

from datetime import timedelta

import pytest

from fh import health, poller
from fh.config import load_config
from fh.fixture_server import FixtureServer
from helpers import AS_OF, MISSING, Harness, feed, item, weekly

CFG = load_config()


@pytest.fixture
def h():
    with FixtureServer() as server, poller.make_client(CFG.poller) as client:
        yield Harness(server, client, CFG)


def new_guids(count=6):
    # Same enclosures as weekly(), new GUIDs: a host migration.
    return feed(*[item(n, guid=f"urn:migrated:{n}") for n in range(1, count + 1)])


# ---- a. GUID churn persists inside its window ----

def test_churn_still_reported_on_the_next_304(h):
    h.poll(weekly(6), etag='"v1"')
    h.poll(new_guids(), etag='"v2"')
    assert h.health()["churn_count"] == 6
    assert h.poll(new_guids(), etag='"v2"') == "NOT_MODIFIED"
    assert h.health()["churn_count"] == 6
    assert "GUID_CHURN" in h.health()["checks_tripped"]


def test_churn_still_reported_on_the_next_200_with_known_guids(h):
    h.poll(weekly(6))
    h.poll(new_guids())
    assert h.poll(new_guids()) == "OK"  # no validators, so a full 200; GUIDs are known now
    assert h.health()["churn_count"] == 6


def test_churn_window_is_measured_from_as_of(h):
    h.poll(weekly(6))
    h.poll(new_guids())
    observed = h.as_of
    window = timedelta(days=CFG.health.recent_window_days)
    inside = health.evaluate_feed(h.con, CFG, "r2", "f", observed + window)
    outside = health.evaluate_feed(h.con, CFG, "r2", "f", observed + window + timedelta(seconds=1))
    assert inside["churn_count"] == 6
    assert outside["churn_count"] == 0


# ---- b. quarantined episodes after a 304 ----

def test_quarantined_episode_count_carries_over_a_304(h):
    body = feed(*[item(n) for n in range(1, 7)], item(7, enclosure=MISSING))
    h.poll(body, etag='"e1"')
    assert h.health()["episodes_quarantined"] == 1
    assert h.poll(body, etag='"e1"') == "NOT_MODIFIED"
    assert h.health()["episodes_quarantined"] == 1
    assert "EPISODES_QUARANTINED" in h.health()["checks_tripped"]


def test_future_dated_episode_is_rechecked_once_as_of_passes_it(h):
    # Round 1 at AS_OF sees an episode dated 36 hours ahead: BAD_DATE.
    future = AS_OF + timedelta(hours=36)
    body = feed(item(0, pub=future.strftime("%a, %d %b %Y %H:%M:%S GMT")), *[item(n) for n in range(1, 7)])
    h.poll(body, etag='"f1"')
    assert [r[2] for r in h.rows()] == ["BAD_DATE"]
    assert h.health()["episodes_quarantined"] == 1

    # Round 2, a day later: still in the future, still quarantined.
    assert h.poll(body, etag='"f1"') == "NOT_MODIFIED"
    assert h.health()["episodes_quarantined"] == 1
    assert h.episode_count() == 6

    # Round 3, two days later: the date has passed. The feed still returns 304,
    # but the episode must be judged again and accepted.
    assert h.poll(body, etag='"f1"') == "NOT_MODIFIED"
    assert h.health()["episodes_quarantined"] == 0
    assert h.episode_count() == 7
    assert h.health()["last_episode_at"] == future
    # The 304 parsed the stored payload again, so it is not a skipped parse.
    logged = h.con.execute("SELECT run_id, rechecked FROM poll_log ORDER BY run_id").fetchall()
    assert logged == [("r1", False), ("r2", False), ("r3", True)]


def test_recheck_keeps_other_reasons_quarantined(h):
    future = (AS_OF + timedelta(hours=12)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    body = feed(item(0, pub=future), item(8, pub=future, enclosure=MISSING), *[item(n) for n in range(1, 7)])
    h.poll(body, etag='"f1"')
    assert h.health()["episodes_quarantined"] == 2
    h.poll(body, etag='"f1"')
    # The one with only a future date is accepted; the one with no audio stays out.
    assert h.health()["episodes_quarantined"] == 1
    assert h.episode_count() == 7


# ---- c. history shown after quarantine is last known, not current ----

def test_quarantined_feed_freshness_is_labelled_last_known(h):
    h.poll(weekly(6))
    accepted_at = h.as_of
    h.poll(feed(*[item(n, enclosure=MISSING) for n in range(1, 7)]))
    got = h.health()
    assert got["quarantined"] and got["freshness"] == "FRESH"
    assert got["history_basis"] == "last_known"
    assert got["last_accepted_at"] == accepted_at


def test_failed_fetch_freshness_is_labelled_last_known(h):
    h.poll(weekly(6))
    accepted_at = h.as_of
    h.poll(b"", status=404)
    got = h.health()
    assert got["fetch_failed"]
    assert got["history_basis"] == "last_known"
    assert got["last_accepted_at"] == accepted_at


def test_current_payload_and_304_are_current(h):
    h.poll(weekly(6), etag='"v1"')
    assert h.health()["history_basis"] == "current"
    h.poll(weekly(6), etag='"v1"')
    assert h.health()["history_basis"] == "current"
    assert h.health()["last_accepted_at"] == AS_OF

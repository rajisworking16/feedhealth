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

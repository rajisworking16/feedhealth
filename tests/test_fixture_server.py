import httpx
import pytest

from fh.fixture_server import FixtureServer, Route, etag_matches


@pytest.fixture
def server():
    with FixtureServer() as s:
        yield s


def get(server, path, **headers):
    return httpx.get(server.url(path), headers=headers)


def test_serves_200_with_validators(server):
    server.set_routes({"/f": Route(body=b"<rss/>", etag='"v1"', last_modified="Mon, 30 Nov 2026 10:00:00 GMT")})
    r = get(server, "/f")
    assert r.status_code == 200
    assert r.content == b"<rss/>"
    assert r.headers["etag"] == '"v1"'
    assert r.headers["last-modified"] == "Mon, 30 Nov 2026 10:00:00 GMT"


def test_matching_etag_gives_304(server):
    server.set_routes({"/f": Route(body=b"x", etag='"v1"')})
    r = get(server, "/f", **{"If-None-Match": '"v1"'})
    assert r.status_code == 304
    assert r.content == b""


def test_weak_etag_matches_with_weak_comparison():
    assert etag_matches('W/"v1"', 'W/"v1"')
    assert etag_matches('"v1"', 'W/"v1"')
    assert etag_matches('"a", "v1"', '"v1"')
    assert etag_matches("*", '"v1"')
    assert not etag_matches('"v2"', '"v1"')


def test_last_modified_gives_304_when_not_newer(server):
    server.set_routes({"/f": Route(body=b"x", last_modified="Mon, 30 Nov 2026 10:00:00 GMT")})
    assert get(server, "/f", **{"If-Modified-Since": "Mon, 30 Nov 2026 10:00:00 GMT"}).status_code == 304
    assert get(server, "/f", **{"If-Modified-Since": "Sun, 29 Nov 2026 10:00:00 GMT"}).status_code == 200


def test_if_none_match_wins_over_if_modified_since(server):
    server.set_routes({"/f": Route(body=b"x", etag='"v2"', last_modified="Mon, 30 Nov 2026 10:00:00 GMT")})
    # Date says unchanged, ETag says changed. ETag must win.
    r = get(server, "/f", **{"If-None-Match": '"v1"', "If-Modified-Since": "Mon, 30 Nov 2026 10:00:00 GMT"})
    assert r.status_code == 200


def test_server_that_ignores_conditional_always_sends_200(server):
    server.set_routes({"/f": Route(body=b"x", etag='"v1"', honors_conditional=False)})
    assert get(server, "/f", **{"If-None-Match": '"v1"'}).status_code == 200


def test_fail_times_then_ok(server):
    server.set_routes({"/f": Route(body=b"x", status=429, fail_times=1, retry_after="3")})
    first = get(server, "/f")
    assert first.status_code == 429
    assert first.headers["retry-after"] == "3"
    assert get(server, "/f").status_code == 200


def test_network_guard_blocks_outside_hosts():
    from conftest import NetworkBlocked

    with pytest.raises(NetworkBlocked):
        httpx.get("http://example.com/")
    import socket

    with pytest.raises(NetworkBlocked):
        socket.create_connection(("93.184.215.14", 80), timeout=1)
    # These two blocks were the point of this test; clear them so the teardown
    # check, which catches blocks that code swallowed, doesn't fail it.
    from conftest import _blocked

    assert len(_blocked) == 2
    _blocked.clear()

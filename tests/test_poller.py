from datetime import datetime, timedelta, timezone

import pytest

from fh import db, pipeline, poller
from fh.config import load_config
from fh.fixture_server import FixtureServer, Route
from fh.metrics import measure_savings

CFG = load_config()
AS_OF = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class Sleeps:
    """Records sleeps instead of waiting, so retry tests run instantly."""

    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


@pytest.fixture
def server():
    with FixtureServer() as s:
        yield s


@pytest.fixture
def client():
    with poller.make_client(CFG.poller) as c:
        yield c


def fetch(client, server, path, etag=None, lm=None, cfg=CFG.poller, sleep=None):
    return poller.fetch(client, server.url(path), etag, lm, cfg, sleep=sleep or Sleeps())


def test_200_returns_body_and_validators(server, client):
    server.set_routes({"/f": Route(body=b"<rss>hello</rss>", etag='"v1"', last_modified="Mon, 30 Nov 2026 10:00:00 GMT")})
    r = fetch(client, server, "/f")
    assert (r.outcome, r.status, r.body) == ("OK", 200, b"<rss>hello</rss>")
    assert r.etag == '"v1"' and r.last_modified == "Mon, 30 Nov 2026 10:00:00 GMT"
    assert r.bytes_downloaded == len(b"<rss>hello</rss>")
    assert not r.sent_validator


def test_304_has_no_body_and_counts_zero_bytes(server, client):
    server.set_routes({"/f": Route(body=b"x" * 500, etag='"v1"')})
    r = fetch(client, server, "/f", etag='"v1"')
    assert (r.outcome, r.status, r.body, r.bytes_downloaded) == ("NOT_MODIFIED", 304, None, 0)
    assert r.sent_validator


def test_weak_etag_is_sent_back_exactly(server, client):
    server.set_routes({"/f": Route(body=b"x", etag='W/"abc"')})
    first = fetch(client, server, "/f")
    assert first.etag == 'W/"abc"'
    fetch(client, server, "/f", etag=first.etag)
    assert server.requests[-1][1]["If-None-Match"] == 'W/"abc"'


def test_server_ignoring_conditional_headers(server, client):
    server.set_routes({"/f": Route(body=b"same", etag='"v1"', honors_conditional=False)})
    r = fetch(client, server, "/f", etag='"v1"')
    assert r.outcome == "OK" and r.sent_validator and r.bytes_downloaded == 4


def test_404_is_a_fetch_failure_without_retry(server, client):
    server.set_routes({"/f": Route(status=404)})
    sleeps = Sleeps()
    r = fetch(client, server, "/f", sleep=sleeps)
    assert (r.outcome, r.status, r.error, r.attempts) == ("FETCH_FAILED", 404, "HTTP_404", 1)
    assert sleeps.calls == []


def test_timeout_is_a_fetch_failure_after_retries(server):
    from dataclasses import replace

    cfg = replace(CFG.poller, timeout_seconds=0.2, max_retries=1)
    server.set_routes({"/f": Route(body=b"x", delay_seconds=1.0)})
    sleeps = Sleeps()
    with poller.make_client(cfg) as c:
        r = poller.fetch(c, server.url("/f"), None, None, cfg, sleep=sleeps)
    assert (r.outcome, r.error, r.attempts) == ("FETCH_FAILED", "TIMEOUT", 2)
    assert sleeps.calls == [cfg.backoff_seconds]


def test_429_waits_for_retry_after_then_succeeds(server, client):
    server.set_routes({"/f": Route(body=b"ok", status=429, fail_times=1, retry_after="7")})
    sleeps = Sleeps()
    r = fetch(client, server, "/f", sleep=sleeps)
    assert (r.outcome, r.attempts) == ("OK", 2)
    assert sleeps.calls == [7.0]


def test_retry_after_longer_than_cap_stops_without_retrying(server, client):
    server.set_routes({"/f": Route(body=b"ok", status=429, retry_after="99999")})
    sleeps = Sleeps()
    r = fetch(client, server, "/f", sleep=sleeps)
    assert r.outcome == "FETCH_FAILED" and r.attempts == 1 and sleeps.calls == []
    assert r.error == "HTTP_429_RETRY_AFTER_TOO_LONG"


def test_503_without_retry_after_backs_off_and_gives_up(server, client):
    server.set_routes({"/f": Route(status=503)})
    sleeps = Sleeps()
    r = fetch(client, server, "/f", sleep=sleeps)
    assert r.outcome == "FETCH_FAILED" and r.attempts == CFG.poller.max_retries + 1
    assert sleeps.calls == [2.0, 4.0]


def test_retry_after_http_date():
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    assert poller.retry_after_seconds("Tue, 01 Dec 2026 12:00:30 GMT", now=now) == 30.0
    assert poller.retry_after_seconds("soon", now=now) is None


def test_oversized_response_is_refused(server):
    from dataclasses import replace

    cfg = replace(CFG.poller, max_response_bytes=100)
    server.set_routes({"/f": Route(body=b"x" * 1000)})
    with poller.make_client(cfg) as c:
        r = poller.fetch(c, server.url("/f"), None, None, cfg, sleep=Sleeps())
    assert (r.outcome, r.error) == ("FETCH_FAILED", "TOO_LARGE")


def test_slow_drip_hits_the_total_time_limit_without_retry(server):
    import time
    from dataclasses import replace

    # Each byte arrives well inside the 10 s read timeout; only the total limit stops it.
    cfg = replace(CFG.poller, request_time_limit_seconds=0.5)
    server.set_routes({"/f": Route(body=b"x" * 60, drip_seconds=0.05)})  # 3 s in all
    sleeps = Sleeps()
    with poller.make_client(cfg) as c:
        started = time.monotonic()
        r = poller.fetch(c, server.url("/f"), None, None, cfg, sleep=sleeps)
        took = time.monotonic() - started
    assert (r.outcome, r.error, r.attempts) == ("FETCH_FAILED", "TOTAL_TIME_LIMIT", 1)
    assert 0 < r.bytes_downloaded < 60
    assert sleeps.calls == [] and took < 1.5


def test_slow_drip_inside_the_limit_is_fine(server):
    from dataclasses import replace

    cfg = replace(CFG.poller, request_time_limit_seconds=5.0)
    server.set_routes({"/f": Route(body=b"x" * 10, drip_seconds=0.05)})
    with poller.make_client(cfg) as c:
        r = poller.fetch(c, server.url("/f"), None, None, cfg, sleep=Sleeps())
    assert (r.outcome, r.body) == ("OK", b"x" * 10)


def test_total_time_limit_is_120_seconds():
    assert CFG.poller.request_time_limit_seconds == 120


def test_user_agent_is_sent(server, client):
    server.set_routes({"/f": Route(body=b"x")})
    fetch(client, server, "/f")
    assert server.requests[-1][1]["User-Agent"].startswith("FeedHealth/0.1 (+https://github.com/")


def test_pacer_waits_between_requests_to_the_same_host():
    now = [100.0]
    sleeps = Sleeps()
    pacer = poller.HostPacer(5.0, clock=lambda: now[0], sleep=sleeps)
    pacer.wait("https://a.example/1")
    now[0] += 1.0
    pacer.wait("https://a.example/2")   # same host, 1s later: wait 4s
    pacer.wait("https://b.example/1")   # different host: no wait
    assert sleeps.calls == [4.0]


# ---- pipeline: storing results and the two arms ----

def run(con, server, client, feeds, run_id, round_no):
    return pipeline.poll_round(con, CFG, feeds, run_id, round_no, AS_OF + timedelta(days=round_no),
                               client, poller.HostPacer(0), sleep=Sleeps())


def test_validators_are_saved_and_used_next_round(server, client):
    con = db.connect()
    server.set_routes({"/f": Route(body=b"x", etag='"v1"')})
    feeds = [("f", server.url("/f"))]
    assert run(con, server, client, feeds, "r1", 1) == {"f": "OK"}
    assert pipeline.load_state(con, "f")["etag"] == '"v1"'
    assert run(con, server, client, feeds, "r2", 2) == {"f": "NOT_MODIFIED"}


def test_rerunning_a_run_replaces_its_rows(server, client):
    con = db.connect()
    server.set_routes({"/f": Route(body=b"x")})
    feeds = [("f", server.url("/f"))]
    run(con, server, client, feeds, "r1", 1)
    run(con, server, client, feeds, "r1", 1)
    assert con.execute("SELECT COUNT(*) FROM poll_log").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM naive_poll_log").fetchone()[0] == 1


def test_failed_fetch_keeps_old_validators(server, client):
    con = db.connect()
    server.set_routes({"/f": Route(body=b"x", etag='"v1"')})
    feeds = [("f", server.url("/f"))]
    run(con, server, client, feeds, "r1", 1)
    server.set_routes({"/f": Route(status=404)})
    assert run(con, server, client, feeds, "r2", 2) == {"f": "FETCH_FAILED"}
    assert pipeline.load_state(con, "f")["etag"] == '"v1"'


def test_two_arm_measurement(server, client):
    con = db.connect()
    body = b"y" * 1000
    server.set_routes({
        "/etag": Route(body=body, etag='"e"'),
        "/none": Route(body=body),
        "/ignores": Route(body=body, etag='"i"', honors_conditional=False),
    })
    feeds = [(p.strip("/"), server.url(p)) for p in ["/etag", "/none", "/ignores"]]
    for n in (1, 2, 3):
        run(con, server, client, feeds, f"r{n}", n)
    m = measure_savings(con)
    assert m["requests_conditional"] == m["requests_naive"] == 9
    assert m["requests_with_validator"] == 4      # etag and ignores, rounds 2 and 3
    assert m["not_modified_304"] == 2             # etag, rounds 2 and 3
    assert m["hit_rate_of_requests_with_validator"] == 0.5
    assert m["hit_rate_of_all_requests"] == round(2 / 9, 4)
    assert m["bytes_naive"] == 9000 and m["bytes_conditional"] == 7000
    assert m["bytes_naive_after_first_round"] == 6000 and m["bytes_conditional_after_first_round"] == 4000
    assert m["feeds_sending_no_validators"] == 1
    assert m["same_body_200_despite_validator"] == 2


def test_arm_order_alternates_by_round(server, client, monkeypatch):
    order = []
    real_cond, real_naive = pipeline.store_conditional, pipeline.store_naive
    monkeypatch.setattr(pipeline, "store_conditional",
                        lambda *a, **k: order.append("conditional") or real_cond(*a, **k))
    monkeypatch.setattr(pipeline, "store_naive", lambda *a, **k: order.append("naive") or real_naive(*a, **k))
    con = db.connect()
    server.set_routes({"/f": Route(body=b"x", etag='"v"')})
    feeds = [("f", server.url("/f"))]
    for n in (1, 2, 3):
        pipeline.poll_round(con, CFG, feeds, f"r{n}", n, AS_OF, client, poller.HostPacer(0), sleep=Sleeps(),
                            naive_first=pipeline.naive_first_for(n))
    assert order == ["conditional", "naive", "naive", "conditional", "conditional", "naive"]


def test_bytes_compare_only_valid_pairs_and_count_the_rest(server, client):
    from dataclasses import replace

    from fh.metrics import set_scope

    small = replace(CFG, poller=replace(CFG.poller, max_response_bytes=500))
    con = db.connect()
    server.set_routes({
        "/ok": Route(body=b"y" * 100, etag='"e"'),
        "/big": Route(body=b"z" * 2000),      # over the cap in both arms
        "/gone": Route(status=404),
    })
    feeds = [(p.strip("/"), server.url(p)) for p in ["/ok", "/big", "/gone"]]
    for n in (1, 2):
        pipeline.poll_round(con, small, feeds, f"r{n}", n, AS_OF, client, poller.HostPacer(0), sleep=Sleeps())
    set_scope(con)
    m = measure_savings(con)
    # Only /ok counts: round 1 200 vs 200, round 2 304 vs 200.
    assert m["byte_pairs_compared"] == 2
    assert m["bytes_naive"] == 200 and m["bytes_conditional"] == 100
    assert m["byte_pairs_excluded"] == 4
    assert m["byte_pairs_excluded_by_reason"] == {
        "conditional HTTP_404": 2, "conditional TOO_LARGE": 2, "naive HTTP_404": 2, "naive TOO_LARGE": 2}


# ---- bad URLs and unexpected errors never end a round ----

BAD_URLS = [
    "http://[bad/feed",          # urlsplit: Invalid IPv6 URL
    "http://[::1/x",             # httpx: invalid port
    "http://example.com:99999/",  # port out of range
    "http://xn--zz.com/",        # IDNA: invalid A-label
    "http://\u2028x.com/",       # IDNA: invalid hostname
    "http://a\x00b.com/",        # non-printable character
    "http:///nohost",            # no host
    "notaurl",                   # no scheme
    "",
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_bad_url_is_fetch_failed_invalid_url_without_retry(client, url):
    sleeps = Sleeps()
    r = poller.fetch(client, url, None, None, CFG.poller, sleep=sleeps)
    assert (r.outcome, r.error, r.status) == ("FETCH_FAILED", "INVALID_URL", None)
    assert sleeps.calls == []


def test_pacer_does_not_crash_on_a_bad_url():
    sleeps = Sleeps()
    pacer = poller.HostPacer(5.0, clock=lambda: 0.0, sleep=sleeps)
    pacer.wait("http://[bad/feed")
    pacer.wait("http://[bad/feed")
    assert sleeps.calls == [5.0]  # still paced, keyed on the raw URL


def test_one_feed_failing_does_not_end_the_round(server, client, monkeypatch):
    real_fetch = poller.fetch

    def fetch(client, url, *args, **kwargs):
        if url.endswith("/boom"):
            raise KeyError("something nobody planned for")
        return real_fetch(client, url, *args, **kwargs)

    monkeypatch.setattr(poller, "fetch", fetch)
    con = db.connect()
    server.set_routes({"/ok": Route(body=b"x"), "/boom": Route(body=b"x")})
    feeds = [("bad", "http://[bad/feed"), ("boom", server.url("/boom")), ("ok", server.url("/ok"))]
    pacer = poller.HostPacer(5.0, clock=lambda: 0.0, sleep=Sleeps())  # live pacing is on
    outcomes = pipeline.poll_round(con, CFG, feeds, "r1", 1, AS_OF, client, pacer, sleep=Sleeps())
    assert outcomes == {"bad": "FETCH_FAILED", "boom": "FETCH_FAILED", "ok": "OK"}
    cond = dict(con.execute("SELECT feed_id, error FROM poll_log").fetchall())
    naive = dict(con.execute("SELECT feed_id, error FROM naive_poll_log").fetchall())
    assert cond == naive == {"bad": "INVALID_URL", "boom": "UNEXPECTED_ERROR: KeyError", "ok": None}

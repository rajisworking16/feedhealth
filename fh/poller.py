"""Fetch feeds with conditional GET.

This module doesn't know whether it is running the demo or a live poll. The
demo passes local fixture-server URLs and no delay; live passes real URLs and a
per-host delay. Everything else is the same code.

Byte counts are response body bytes as they came off the wire, before
decompression (httpx's num_bytes_downloaded). Headers are not counted.
"""

import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

RETRY_WITH_RETRY_AFTER = {429, 503}
RETRY_WITH_BACKOFF = {500, 502, 504}


@dataclass
class FetchResult:
    url: str
    outcome: str              # OK, NOT_MODIFIED, FETCH_FAILED
    status: int | None
    body: bytes | None
    etag: str | None          # exactly as the server sent it, W/ prefix included
    last_modified: str | None
    sent_etag: str | None
    sent_last_modified: str | None
    bytes_downloaded: int
    attempts: int
    error: str | None

    @property
    def sent_validator(self):
        return self.sent_etag is not None or self.sent_last_modified is not None


INVALID_URL = "INVALID_URL"
# httpx raises InvalidURL for URLs it can't parse and UnsupportedProtocol for a
# missing scheme or host; IDNA errors are UnicodeError, a ValueError.
URL_ERRORS = (httpx.InvalidURL, httpx.UnsupportedProtocol, ValueError)


def check_url(url):
    """Raise ValueError unless url is an http(s) URL with a host and a valid port."""
    parts = urlsplit(url)  # raises ValueError for things like an unclosed [
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("not an http(s) URL with a host")
    parts.port  # raises ValueError if out of range


class ResponseTooLarge(Exception):
    def __init__(self, bytes_downloaded):
        super().__init__("response over size cap")
        self.bytes_downloaded = bytes_downloaded


class TimeLimitExceeded(Exception):
    def __init__(self, bytes_downloaded):
        super().__init__("request over its total time limit")
        self.bytes_downloaded = bytes_downloaded


def make_client(poller_cfg):
    # Accept-Encoding is pinned so both arms, and every machine, ask for the
    # same thing. httpx would otherwise add br or zstd if those packages exist.
    return httpx.Client(
        timeout=poller_cfg.timeout_seconds,
        follow_redirects=True,
        headers={"User-Agent": poller_cfg.user_agent, "Accept-Encoding": "gzip, deflate"},
    )


def _get_once(client, url, headers, max_bytes, time_limit, clock=time.monotonic):
    """One request. The total time limit is checked when headers arrive and after
    each body chunk, so a request can run past it by at most one read timeout.
    A server that drips its headers is bounded only by the read timeout per read.
    """
    deadline = clock() + time_limit
    with client.stream("GET", url, headers=headers) as resp:
        if clock() > deadline:
            raise TimeLimitExceeded(0)
        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise ResponseTooLarge(0)
        chunks, size = [], 0
        for chunk in resp.iter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise ResponseTooLarge(resp.num_bytes_downloaded)
            if clock() > deadline:
                raise TimeLimitExceeded(resp.num_bytes_downloaded)
            chunks.append(chunk)
        return resp.status_code, b"".join(chunks), resp.headers, resp.num_bytes_downloaded


def retry_after_seconds(value, now=None):
    """Retry-After is either seconds or an HTTP date. Returns None if unreadable."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def fetch(client, url, etag, last_modified, poller_cfg, sleep=time.sleep):
    """One feed, one conditional GET, with retries.

    Never raises for HTTP trouble or a bad URL: a URL that can't be requested
    is FETCH_FAILED with INVALID_URL, and is not retried.
    """
    headers = {}
    if etag is not None:
        headers["If-None-Match"] = etag  # sent back exactly as received
    if last_modified is not None:
        headers["If-Modified-Since"] = last_modified

    try:
        check_url(url)
    except ValueError:
        return _failed(url, headers, None, 0, 0, INVALID_URL)

    total_bytes = 0
    attempts = 0
    while True:
        attempts += 1
        wait = None
        try:
            status, body, resp_headers, nbytes = _get_once(client, url, headers, poller_cfg.max_response_bytes,
                                                           poller_cfg.request_time_limit_seconds)
            total_bytes += nbytes
        except httpx.TimeoutException:
            status, error = None, "TIMEOUT"
            wait = poller_cfg.backoff_seconds * 2 ** (attempts - 1)
        except ResponseTooLarge as e:
            total_bytes += e.bytes_downloaded
            return _failed(url, headers, None, total_bytes, attempts, "TOO_LARGE")
        except TimeLimitExceeded as e:
            # Not retried: a host this slow would most likely use the limit again.
            total_bytes += e.bytes_downloaded
            return _failed(url, headers, None, total_bytes, attempts, "TOTAL_TIME_LIMIT")
        except URL_ERRORS:
            # Also covers a redirect to a URL that can't be requested.
            return _failed(url, headers, None, total_bytes, attempts, INVALID_URL)
        except httpx.HTTPError as e:
            status, error = None, f"CONNECT_ERROR: {type(e).__name__}"
            wait = poller_cfg.backoff_seconds * 2 ** (attempts - 1)
        else:
            if status == 200:
                return FetchResult(url, "OK", 200, body, resp_headers.get("ETag"),
                                   resp_headers.get("Last-Modified"), headers.get("If-None-Match"),
                                   headers.get("If-Modified-Since"), total_bytes, attempts, None)
            if status == 304:
                return FetchResult(url, "NOT_MODIFIED", 304, None, resp_headers.get("ETag"),
                                   resp_headers.get("Last-Modified"), headers.get("If-None-Match"),
                                   headers.get("If-Modified-Since"), total_bytes, attempts, None)
            error = f"HTTP_{status}"
            if status in RETRY_WITH_RETRY_AFTER:
                asked = retry_after_seconds(resp_headers.get("Retry-After"))
                if asked is not None and asked > poller_cfg.max_retry_after_seconds:
                    # The host wants a long break. Respect it: stop for this round.
                    return _failed(url, headers, status, total_bytes, attempts, error + "_RETRY_AFTER_TOO_LONG")
                wait = asked if asked is not None else poller_cfg.backoff_seconds * 2 ** (attempts - 1)
            elif status in RETRY_WITH_BACKOFF:
                wait = poller_cfg.backoff_seconds * 2 ** (attempts - 1)
            # Anything else (404, 410, 403, other 2xx/3xx) is not worth retrying.

        if wait is None or attempts > poller_cfg.max_retries:
            return _failed(url, headers, status, total_bytes, attempts, error)
        sleep(wait)


def _failed(url, headers, status, total_bytes, attempts, error):
    return FetchResult(url, "FETCH_FAILED", status, None, None, None, headers.get("If-None-Match"),
                       headers.get("If-Modified-Since"), total_bytes, attempts, error)


class HostPacer:
    """At most one request per host every `delay` seconds.

    Requests are already sequential, so this only adds the gap between
    requests to the same host.
    """

    def __init__(self, delay_seconds, clock=time.monotonic, sleep=time.sleep):
        self.delay = delay_seconds
        self.clock = clock
        self.sleep = sleep
        self.last_request = {}

    def wait(self, url):
        if self.delay <= 0:
            return
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = url  # the fetch will fail as INVALID_URL; pace it anyway
        last = self.last_request.get(host)
        if last is not None:
            remaining = self.delay - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self.last_request[host] = self.clock()

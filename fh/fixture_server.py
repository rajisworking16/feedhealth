"""A local HTTP server that serves the sample feeds like a real feed host.

Saved files can't answer 304 Not Modified, so the demo runs against this
server on 127.0.0.1 instead. It supports ETag, Last-Modified and 304, and can
be told to ignore conditional headers, fail with a status, send Retry-After,
or hang, so the poller's edge cases can be tested without the internet.
"""

import json
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@dataclass
class Route:
    body: bytes = b""
    etag: str | None = None
    last_modified: str | None = None
    content_type: str = "application/rss+xml"
    honors_conditional: bool = True
    status: int = 200
    # If set, only the first fail_times requests get `status`; later ones get 200.
    fail_times: int | None = None
    retry_after: str | None = None
    delay_seconds: float = 0.0
    # If set, the body is sent one byte at a time with this many seconds
    # between bytes: a slow drip that never trips a per-read timeout.
    drip_seconds: float | None = None
    hits: int = 0


def etag_matches(if_none_match, etag):
    """Weak comparison, which RFC 9110 says If-None-Match uses: W/"x" matches "x"."""
    if if_none_match.strip() == "*":
        return True

    def opaque(tag):
        tag = tag.strip()
        return tag[2:] if tag.startswith("W/") else tag

    return any(opaque(t) == opaque(etag) for t in if_none_match.split(","))


def not_modified(route, headers):
    """Decide 304 the way RFC 9110 says: If-None-Match wins over If-Modified-Since."""
    if not route.honors_conditional:
        return False
    inm = headers.get("If-None-Match")
    if inm is not None:
        # When If-None-Match is present, If-Modified-Since must be ignored.
        return route.etag is not None and etag_matches(inm, route.etag)
    ims = headers.get("If-Modified-Since")
    if ims is not None and route.last_modified is not None:
        try:
            return parsedate_to_datetime(route.last_modified) <= parsedate_to_datetime(ims)
        except (TypeError, ValueError):
            return False
    return False


class FixtureServer:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.requests = []  # (path, headers) for tests to inspect
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server._handle(self)

            def log_message(self, *args):
                pass  # keep test and demo output quiet

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port 0 = pick a free port
        self._thread = threading.Thread(target=self._httpd.serve_forever, args=(0.05,), daemon=True)

    @property
    def base_url(self):
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def url(self, path):
        return self.base_url + path

    def set_routes(self, routes):
        with self._lock:
            self.routes = routes

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._httpd.shutdown()
        self._httpd.server_close()

    def _handle(self, req):
        with self._lock:
            route = self.routes.get(req.path)
            self.requests.append((req.path, dict(req.headers)))
            if route is not None:
                route.hits += 1
                hits = route.hits
        if route is None:
            self._send(req, 404, b"not found", {"Content-Type": "text/plain"})
            return
        if route.delay_seconds:
            time.sleep(route.delay_seconds)

        failing = route.status != 200 and (route.fail_times is None or hits <= route.fail_times)
        if failing:
            headers = {"Content-Type": "text/plain"}
            if route.retry_after is not None:
                headers["Retry-After"] = route.retry_after
            self._send(req, route.status, b"error", headers)
            return

        validators = {}
        if route.etag is not None:
            validators["ETag"] = route.etag
        if route.last_modified is not None:
            validators["Last-Modified"] = route.last_modified
        if not_modified(route, req.headers):
            self._send(req, 304, b"", validators)
            return
        self._send(req, 200, route.body, {"Content-Type": route.content_type, **validators}, route.drip_seconds)

    @staticmethod
    def _send(req, status, body, headers, drip_seconds=None):
        req.send_response(status)
        for name, value in headers.items():
            req.send_header(name, value)
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        try:
            if drip_seconds is None:
                if body:
                    req.wfile.write(body)
                return
            for i in range(len(body)):
                req.wfile.write(body[i:i + 1])
                req.wfile.flush()
                time.sleep(drip_seconds)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up (size cap, time limit); nothing to do


def load_manifest(feeds_dir):
    with open(Path(feeds_dir) / "manifest.json", encoding="utf-8") as f:
        return json.load(f)


def routes_for_round(manifest, feeds_dir, round_number):
    """Build /feeds/<feed_id> routes for one demo round from the manifest."""
    routes = {}
    for feed_id, feed in manifest["feeds"].items():
        spec = feed["rounds"][str(round_number)]
        body = (Path(feeds_dir) / spec["file"]).read_bytes() if spec["file"] else b""
        routes[f"/feeds/{feed_id}"] = Route(
            body=body,
            etag=spec["etag"],
            last_modified=spec["last_modified"],
            content_type=feed["content_type"],
            honors_conditional=feed["honors_conditional"],
            status=feed["status"],
        )
    return routes

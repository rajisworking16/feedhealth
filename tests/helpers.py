"""Small builders for test feeds."""

from datetime import datetime, timedelta, timezone

from fh import db, pipeline, poller
from fh.fixture_server import Route

AS_OF = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

MISSING = object()  # marker: leave this element out


def item(n, guid=None, title=None, pub=None, enclosure=None, extra=""):
    """An RSS <item>. Defaults give a valid weekly episode number n (n=1 newest)."""
    guid = f"urn:test:{n}" if guid is None else guid
    title = f"Episode {n}" if title is None else title
    pub = (AS_OF - timedelta(days=7 * n)).strftime("%a, %d %b %Y %H:%M:%S GMT") if pub is None else pub
    enclosure = f"https://audio.test.example/{n}.mp3" if enclosure is None else enclosure
    parts = ["<item>"]
    if title is not MISSING:
        parts.append(f"<title>{title}</title>")
    if guid is not MISSING:
        parts.append(f"<guid>{guid}</guid>")
    if pub is not MISSING:
        parts.append(f"<pubDate>{pub}</pubDate>")
    if enclosure is not MISSING:
        parts.append(f'<enclosure url="{enclosure}" type="audio/mpeg" length="1"/>')
    parts.append(extra)
    parts.append("</item>")
    return "".join(parts)


def feed(*items, channel_extra=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
        f"<title>Test show</title>{channel_extra}{''.join(items)}</channel></rss>"
    ).encode()


def weekly(count=6, **kwargs):
    return feed(*[item(n) for n in range(1, count + 1)], **kwargs)


class Harness:
    """Serve one feed body per round through the real fixture server and pipeline."""

    def __init__(self, server, client, cfg):
        self.server, self.client, self.cfg = server, client, cfg
        self.con = db.connect()
        self.round = 0

    def poll(self, body, etag=None, as_of=None, status=200):
        self.round += 1
        self.server.set_routes({"/f": Route(body=body, etag=etag, status=status)})
        as_of = as_of or AS_OF + timedelta(days=self.round - 1)
        self.as_of = as_of
        out = pipeline.poll_round(self.con, self.cfg, [("f", self.server.url("/f"))], f"r{self.round}", self.round,
                                  as_of, self.client, poller.HostPacer(0), sleep=lambda s: None,
                                  naive_arm=False)
        return out["f"]

    def rows(self, run=None):
        run = run or f"r{self.round}"
        return self.con.execute(
            "SELECT item_index, level, reason, other_reasons, guid FROM quarantine WHERE run_id = ? ORDER BY item_index",
            [run]).fetchall()

    def state(self):
        return pipeline.load_state(self.con, "f")

    def episode_count(self):
        return self.con.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]

    def health(self):
        """Health of the feed as of the last poll."""
        from fh import health
        return health.evaluate_feed(self.con, self.cfg, f"r{self.round}", "f", self.as_of)

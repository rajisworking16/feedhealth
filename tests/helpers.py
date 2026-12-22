"""Small builders for test feeds."""

from datetime import datetime, timedelta, timezone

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

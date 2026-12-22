"""Parse RSS payloads strictly.

lxml in strict mode, not feedparser. feedparser quietly repairs broken XML,
which would hide the very failures this project exists to catch.

Feeds are untrusted input, so the parser resolves no entities, loads no DTD,
never touches the network, and refuses payloads over a size cap.
"""

from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime

from lxml import etree

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM_NS = "http://www.w3.org/2005/Atom"

# Fields every episode must have. Each has its own quarantine reason code.
REQUIRED_FIELDS = ("guid", "pub_date", "enclosure")


class UnparseableFeed(Exception):
    """Not well-formed XML, or not a feed at all."""


@dataclass
class Item:
    index: int                 # position in the payload, 0 = first
    guid: str | None
    title: str | None
    pub_date_text: str | None
    pub_date: object           # aware UTC datetime, or None if missing or unreadable
    enclosure_url: str | None
    season: int | None
    raw: bytes                 # the item's own XML, kept for quarantine


@dataclass
class ParsedFeed:
    format: str                # "rss2", or "atom" (recognised but not supported)
    title: str | None
    complete: bool             # itunes:complete is Yes
    items: list = field(default_factory=list)


def make_parser():
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        recover=False,          # strict: broken XML raises instead of being repaired
        remove_comments=True,
    )


def _text(element):
    if element is None or element.text is None:
        return None
    text = element.text.strip()
    return text or None


def parse_pub_date(text):
    """RFC 822 date from <pubDate> -> aware UTC datetime, or None if unreadable."""
    if text is None:
        return None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        # parsedate_to_datetime returns naive for "-0000", which RFC 5322 says means UTC.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _season(element):
    text = _text(element)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_item(index, el):
    enclosure = el.find("enclosure")
    enclosure_url = enclosure.get("url").strip() if enclosure is not None and enclosure.get("url") else None
    pub_text = _text(el.find("pubDate"))
    return Item(
        index=index,
        guid=_text(el.find("guid")),
        title=_text(el.find("title")),
        pub_date_text=pub_text,
        pub_date=parse_pub_date(pub_text),
        enclosure_url=enclosure_url or None,
        season=_season(el.find(f"{{{ITUNES_NS}}}season")),
        raw=etree.tostring(el),
    )


def parse_feed(body, max_bytes):
    if body is None or not body.strip():
        raise UnparseableFeed("empty body")
    if len(body) > max_bytes:
        raise UnparseableFeed(f"payload over {max_bytes} bytes")
    try:
        root = etree.fromstring(body, make_parser())
    except etree.XMLSyntaxError as e:
        raise UnparseableFeed(f"not well-formed XML: {e}") from e

    if root.tag == f"{{{ATOM_NS}}}feed":
        return ParsedFeed(format="atom", title=None, complete=False, items=[])
    if root.tag != "rss":
        raise UnparseableFeed(f"root element is <{root.tag}>, not <rss>")
    channel = root.find("channel")
    if channel is None:
        raise UnparseableFeed("<rss> has no <channel>")

    complete_text = _text(channel.find(f"{{{ITUNES_NS}}}complete"))
    items = [parse_item(i, el) for i, el in enumerate(channel.findall("item"))]
    return ParsedFeed(
        format="rss2",
        title=_text(channel.find("title")),
        complete=(complete_text or "").lower() == "yes",
        items=items,
    )


def field_present(item, name):
    """Structural presence: is the element there with a value? A garbled date still counts."""
    if name == "guid":
        return item.guid is not None
    if name == "pub_date":
        return item.pub_date_text is not None
    if name == "enclosure":
        return item.enclosure_url is not None
    raise ValueError(name)

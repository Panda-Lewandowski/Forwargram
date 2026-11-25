"""Poll RSS and Atom feeds and post new entries to Telegram."""

import asyncio
import hashlib
import html
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree


MAX_FEED_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class Entry:
    key: str
    title: str
    link: str


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _child(element, name):
    return next((child for child in element if _local_name(child.tag) == name), None)


def _text(element, name):
    child = _child(element, name)
    return "" if child is None else "".join(child.itertext()).strip()


def _link(element):
    for child in element:
        if _local_name(child.tag) != "link":
            continue
        if child.get("href") and child.get("rel", "alternate") == "alternate":
            return child.get("href", "").strip()
        if child.text and child.text.strip():
            return child.text.strip()
    return ""


def parse_feed(content):
    root = ElementTree.fromstring(content)
    kind = _local_name(root.tag).lower()
    if kind == "rss":
        channel = _child(root, "channel")
        if channel is None:
            raise ValueError("RSS feed has no channel")
        source = _text(channel, "title")
        items = [child for child in channel if _local_name(child.tag) == "item"]
    elif kind == "feed":
        source = _text(root, "title")
        items = [child for child in root if _local_name(child.tag) == "entry"]
    elif kind == "rdf":
        channel = _child(root, "channel")
        source = _text(channel, "title") if channel is not None else ""
        items = [child for child in root if _local_name(child.tag) == "item"]
    else:
        raise ValueError(f"Unsupported feed format: {kind}")

    entries = []
    for item in items:
        title = _text(item, "title") or "Без заголовка"
        link = _link(item)
        if not link or urlparse(link).scheme not in {"http", "https"}:
            continue
        identifier = _text(item, "guid") or _text(item, "id") or link
        key = hashlib.sha256(identifier.encode("utf-8")).hexdigest()
        entries.append(Entry(key=key, title=title, link=link))
    return source, entries


def fetch_feed(url):
    request = Request(url, headers={"User-Agent": "Relaygram-RSS/1.0"})
    with urlopen(request, timeout=20) as response:
        content = response.read(MAX_FEED_BYTES + 1)
    if len(content) > MAX_FEED_BYTES:
        raise ValueError("Feed is larger than 5 MiB")
    return parse_feed(content)


def format_message(source, entry):
    return (
        f"<b>{html.escape((source or 'RSS')[:200])}</b>\n"
        f"{html.escape(entry.title[:500])}\n"
        f"{html.escape(entry.link)}"
    )


def read_feed_urls(path):
    urls = []
    seen = set()
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        url = raw_line.strip()
        if not url or url.startswith("#"):
            continue
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid RSS URL: {url}")
        if url not in seen:
            urls.append(url)
            seen.add(url)
    if not urls:
        raise ValueError(f"No RSS feeds in {path}")
    return urls


class RssState:
    def __init__(self, path):
        state_path = Path(path)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(state_path)
        self.db.execute("CREATE TABLE IF NOT EXISTS feeds (url TEXT PRIMARY KEY)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS seen ("
            "feed_url TEXT NOT NULL, entry_key TEXT NOT NULL, "
            "PRIMARY KEY (feed_url, entry_key))"
        )
        self.db.commit()

    def close(self):
        self.db.close()

    def initialized(self, url):
        return self.db.execute("SELECT 1 FROM feeds WHERE url = ?", (url,)).fetchone() is not None

    def initialize(self, url, entries):
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO seen (feed_url, entry_key) VALUES (?, ?)",
                ((url, entry.key) for entry in entries),
            )
            self.db.execute("INSERT OR IGNORE INTO feeds (url) VALUES (?)", (url,))

    def seen(self, url, key):
        return self.db.execute(
            "SELECT 1 FROM seen WHERE feed_url = ? AND entry_key = ?", (url, key)
        ).fetchone() is not None

    def mark_seen(self, url, key):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO seen (feed_url, entry_key) VALUES (?, ?)", (url, key)
            )


async def poll_feed(url, state, client, target_channel_id, send_latest_on_first_poll=False):
    source, entries = await asyncio.to_thread(fetch_feed, url)
    if not state.initialized(url):
        if send_latest_on_first_poll and entries:
            await client.send_message(
                target_channel_id,
                format_message(source or url, entries[0]),
                parse_mode="html",
                link_preview=True,
            )
        state.initialize(url, entries)
        print(f"RSS baseline saved: {source or url} ({len(entries)} entries)")
        return 1 if send_latest_on_first_poll and entries else 0

    sent = 0
    for entry in reversed(entries):
        if state.seen(url, entry.key):
            continue
        message = format_message(source or url, entry)
        await client.send_message(target_channel_id, message, parse_mode="html", link_preview=True)
        state.mark_seen(url, entry.key)
        sent += 1
    return sent


async def rss_worker(
    urls, state, client, target_channel_id, interval_seconds=900,
    send_latest_on_first_poll=False,
):
    try:
        while True:
            for url in urls:
                try:
                    sent = await poll_feed(
                        url, state, client, target_channel_id, send_latest_on_first_poll
                    )
                    if sent:
                        print(f"RSS sent: {url} ({sent} entries)")
                except Exception as exc:
                    print(f"RSS error for {url}: {exc}")
            await asyncio.sleep(interval_seconds)
    finally:
        state.close()

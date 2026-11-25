import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rss import RssState, parse_feed, poll_feed, read_feed_urls


RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Example News</title>
<item><guid>first</guid><title>First</title><link>https://example.com/first</link></item>
<item><guid>second</guid><title>Second</title><link>https://example.com/second</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Example Blog</title>
<entry><id>atom-1</id><title>A &amp; B</title>
<link rel="alternate" href="https://example.com/atom" /></entry>
</feed>"""


class FakeClient:
    def __init__(self):
        self.messages = []
        self.fail = False

    async def send_message(self, target, message, **kwargs):
        if self.fail:
            raise RuntimeError("send failed")
        self.messages.append((target, message, kwargs))


class FeedParsingTests(unittest.TestCase):
    def test_rss_and_atom(self):
        source, entries = parse_feed(RSS)
        self.assertEqual(source, "Example News")
        self.assertEqual([entry.title for entry in entries], ["First", "Second"])

        source, entries = parse_feed(ATOM)
        self.assertEqual(source, "Example Blog")
        self.assertEqual(entries[0].title, "A & B")

    def test_url_list_deduplicates_and_rejects_invalid_url(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feeds.txt"
            path.write_text("# comment\nhttps://example.com/feed\nhttps://example.com/feed\n")
            self.assertEqual(read_feed_urls(path), ["https://example.com/feed"])
            path.write_text("file:///etc/passwd\n")
            with self.assertRaises(ValueError):
                read_feed_urls(path)


class PollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pilot_sends_only_latest_entry_once(self):
        with tempfile.TemporaryDirectory() as directory:
            state = RssState(Path(directory) / "state.sqlite3")
            client = FakeClient()
            source, entries = parse_feed(RSS)
            url = "https://example.com/feed"
            with patch("rss.fetch_feed", return_value=(source, entries)):
                self.assertEqual(await poll_feed(url, state, client, 123, True), 1)
                self.assertEqual(await poll_feed(url, state, client, 123, True), 0)
            self.assertEqual(len(client.messages), 1)
            self.assertIn("First", client.messages[0][1])
            state.close()

    async def test_first_poll_baselines_then_sends_once_and_persists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            state = RssState(path)
            client = FakeClient()
            source, old_entries = parse_feed(RSS)
            _, new_entries = parse_feed(ATOM)
            url = "https://example.com/feed"
            with patch("rss.fetch_feed", side_effect=[(source, old_entries), (source, old_entries + new_entries)]):
                self.assertEqual(await poll_feed(url, state, client, 123), 0)
                self.assertEqual(await poll_feed(url, state, client, 123), 1)
            self.assertEqual(len(client.messages), 1)
            self.assertEqual(client.messages[0][0], 123)
            self.assertIn("A &amp; B", client.messages[0][1])
            state.close()

            state = RssState(path)
            with patch("rss.fetch_feed", return_value=(source, old_entries + new_entries)):
                self.assertEqual(await poll_feed(url, state, client, 123), 0)
            self.assertEqual(len(client.messages), 1)
            state.close()

    async def test_failed_send_is_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            state = RssState(Path(directory) / "state.sqlite3")
            client = FakeClient()
            url = "https://example.com/feed"
            source, old_entries = parse_feed(RSS)
            _, new_entries = parse_feed(ATOM)
            with patch("rss.fetch_feed", return_value=(source, old_entries)):
                await poll_feed(url, state, client, 123)
            client.fail = True
            with patch("rss.fetch_feed", return_value=(source, old_entries + new_entries)):
                with self.assertRaisesRegex(RuntimeError, "send failed"):
                    await poll_feed(url, state, client, 123)
            client.fail = False
            with patch("rss.fetch_feed", return_value=(source, old_entries + new_entries)):
                self.assertEqual(await poll_feed(url, state, client, 123), 1)
            state.close()

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import headlines


def feed(*entries):
    items = "".join(
        f"<item><title><![CDATA[{title}]]></title>"
        f"<pubDate>{format_datetime(date)}</pubDate>"
        "<description>Une description qui ne doit pas sortir.</description>"
        "<link>https://news.example.invalid/full-article</link></item>"
        for title, date in entries
    )
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


class HeadlinesTest(IsolatedAsyncioTestCase):
    def test_selects_recent_unique_titles_and_excludes_other_fields(self):
        now = datetime(2026, 12, 1, 17, tzinfo=timezone.utc)
        data = feed(
            ("Titre en double", now - timedelta(hours=5)),
            ("Un titre trop vieux", now - timedelta(hours=73)),
            ("<b>Le café &amp; le thé</b>", now),
            ("titre en double", now - timedelta(hours=2)),
            ("Un titre futur", now + timedelta(minutes=6)),
            ("Un titre plus ancien", now - timedelta(hours=6)),
        )
        self.assertEqual(
            headlines._parse_headlines(data, now, 2),
            [
                {"title": "Le café & le thé", "published_at": now.isoformat()},
                {
                    "title": "titre en double",
                    "published_at": (now - timedelta(hours=2)).isoformat(),
                },
            ],
        )

    def test_rejects_doctype_and_non_rss_document(self):
        now = datetime.now(timezone.utc)
        for data in (
            b'<!DOCTYPE rss [<!ENTITY x "external">]><rss><channel/></rss>',
            b"<html><channel/></html>",
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                headlines._parse_headlines(data, now, 3)

    async def test_general_bulletin_keeps_available_and_empty_sections(self):
        def publisher(url):
            if "/international/" in url:
                raise OSError("Publisher failed")
            if "/technologies/" in url:
                return feed()
            now = datetime.now(timezone.utc)
            return feed(
                ("Titre 1", now), ("Titre 2", now - timedelta(hours=1))
            )

        with patch.object(headlines, "_fetch_feed", side_effect=publisher):
            result = await headlines.call_tool({"category": "all"})
        france, international, technology = result["sections"]
        self.assertEqual(france["source"], "France 24")
        self.assertEqual(
            [x["title"] for x in france["headlines"]], ["Titre 1"]
        )
        self.assertIn("error", international)
        self.assertNotIn("error", technology)
        self.assertEqual(technology["headlines"], [])

    async def test_unknown_categories_and_urls_do_not_fetch(self):
        with patch.object(headlines, "_fetch_feed") as fetch:
            for arguments in (
                {"category": "https://example.invalid/rss"},
                {"category": []},
                {"category": "all", "url": "https://example.invalid/rss"},
            ):
                with self.subTest(arguments=arguments):
                    self.assertIn(
                        "error", await headlines.call_tool(arguments)
                    )
        fetch.assert_not_called()

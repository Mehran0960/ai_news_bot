from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from ai_video_factory.source_scout import (
    SourceScoutError, _extract_grounding_sources, _validate_research_report,
    parse_rss_metadata,
)


class RssMetadataTests(unittest.TestCase):
    def test_reads_only_allowlisted_metadata_and_ignores_article_body(self):
        xml = """<?xml version="1.0"?>
        <rss><channel>
          <item>
            <title>راهنمای خرید گوشی و بررسی باتری</title>
            <link>https://www.digikala.com/mag/phone-guide/?utm_source=test</link>
            <pubDate>Tue, 15 Dec 2026 10:00:00 GMT</pubDate>
            <category>راهنمای خرید</category>
            <description>متن مقاله نباید دریافت/ذخیره شود.</description>
            <content:encoded xmlns:content="http://purl.org/rss/1.0/modules/content/">
              <video>https://example.com/third-party.mp4</video>
              <p>متن کامل مقاله خارج از سیاست است.</p>
            </content:encoded>
          </item>
        </channel></rss>""".encode("utf-8")
        rows = parse_rss_metadata(
            xml, source_id="digikala_mag",
            now=datetime(2026, 12, 16, tzinfo=timezone.utc)
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "https://www.digikala.com/mag/phone-guide")
        self.assertNotIn("description", rows[0])
        self.assertNotIn("video", json.dumps(rows, ensure_ascii=False))
        self.assertNotIn("متن مقاله", json.dumps(rows, ensure_ascii=False))

    def test_rejects_non_allowlisted_host_and_old_article(self):
        xml = """<rss><channel>
        <item><title>گوشی جدید</title><link>https://bad.example/x</link>
        <pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item>
        </channel></rss>""".encode("utf-8")
        rows = parse_rss_metadata(
            xml, source_id="digikala_mag",
            now=datetime(2026, 12, 16, tzinfo=timezone.utc)
        )
        self.assertEqual(rows, [])

    def test_rejects_unknown_feed_source(self):
        with self.assertRaisesRegex(SourceScoutError, "not_allowlisted"):
            parse_rss_metadata(b"<rss/>", source_id="unknown")


class GroundingEvidenceTests(unittest.TestCase):
    def test_extracts_only_real_grounding_chunks(self):
        payload = {
            "candidates": [{
                "groundingMetadata": {
                    "webSearchQueries": ["battery life phone"],
                    "groundingChunks": [
                        {"web": {"title": "Official Android", "uri": "https://source.android.com/security"}},
                        {"web": {"title": "Google help", "uri": "https://support.google.com/android/"}},
                        {"web": {"title": "Bad", "uri": "http://unsafe.example"}},
                    ]
                }
            }]
        }
        chunks, queries = _extract_grounding_sources(payload)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(queries, ["battery life phone"])

    def test_requires_two_sources_in_actual_grounding_metadata(self):
        report = {
            "status": "ready", "selected_topic": "آموزش", "purpose": "راهنما",
            "audience": "کاربر", "editorial_angle": "نکته تازه",
            "sources": [{"id": "s1", "title": "Source", "url": "https://source.example/a", "verified_facts": ["fact"]}],
            "claims": [{"text": "fact", "source_ids": ["s1"]}]
        }
        with self.assertRaisesRegex(SourceScoutError, "fewer_than_two"):
            _validate_research_report(report, [{"title": "Source", "url": "https://source.example/a"}])

    def test_drops_non_grounded_urls_and_only_keeps_claims_with_grounded_source_ids(self):
        report = {
            "status": "ready", "selected_topic": "آموزش", "purpose": "راهنما",
            "audience": "کاربر", "editorial_angle": "نکته تازه",
            "sources": [
                {"id": "s1", "title": "One", "url": "https://a.example/one", "verified_facts": ["a"]},
                {"id": "s2", "title": "Two", "url": "https://fake.example/two", "verified_facts": ["b"]},
                {"id": "s3", "title": "Three", "url": "https://c.example/three", "verified_facts": ["c"]}
            ],
            "claims": [{"text": "claim", "source_ids": ["s1", "s2"]}]
        }
        grounding = [{"title": "One", "url": "https://a.example/one"}, {"title": "Three", "url": "https://c.example/three"}]
        clean = _validate_research_report(report, grounding)
        self.assertEqual({row["id"] for row in clean["sources"]}, {"s1", "s3"})
        self.assertEqual(clean["claims"][0]["source_ids"], ["s1"])

    def test_returns_grounded_source_pack_when_facts_map_to_grounded_urls(self):
        report = {
            "status": "ready", "selected_topic": "آموزش باتری", "purpose": "راهنمای کاربر",
            "audience": "کاربر گوشی", "editorial_angle": "آزمون ساده باتری",
            "sources": [
                {"id": "s1", "title": "One", "url": "https://a.example/one", "verified_facts": ["fact A"]},
                {"id": "s2", "title": "Two", "url": "https://b.example/two", "verified_facts": ["fact B"]}
            ],
            "claims": [{"text": "claim", "source_ids": ["s1", "s2"], "confidence": "high"}],
            "research_notes": ["حدود داده"]
        }
        grounding = [{"title": "One", "url": "https://a.example/one"}, {"title": "Two", "url": "https://b.example/two"}]
        clean = _validate_research_report(
            report, grounding, now=datetime(2026, 12, 16, tzinfo=timezone.utc)
        )
        self.assertEqual(len(clean["sources"]), 2)
        self.assertEqual(clean["claims"][0]["source_ids"], ["s1", "s2"])


if __name__ == "__main__":
    unittest.main()

"""Unit tests for the read-only Filo card schema diagnostics."""
import unittest

from affilio_radar.filo_single_video_edit_probe import (
    extract_card_schema_hits,
    summarize_video_card_model,
)


class CardSchemaProbeTests(unittest.TestCase):
    def test_extracts_only_bounded_source_windows(self):
        source = (
            "function Rt(){let a={type:`f`,startTime:[0,0,1],data:``,position:1};"
            "M.value.cards.push(a)} function Wt(){M.value.jost_save_cards=!0,Z(),Q()}"
        )
        hits = extract_card_schema_hits(source, ["function Rt", "function Wt"])
        self.assertEqual([item["token"] for item in hits], ["function Rt", "function Wt"])
        self.assertIn("startTime:[0,0,1]", hits[0]["snippet"])
        self.assertIn("jost_save_cards", hits[1]["snippet"])
        self.assertLessEqual(max(len(item["snippet"]) for item in hits), 3600)

    def test_model_summary_is_allowlisted_and_redacted(self):
        summary = summarize_video_card_model({
            "video_code": "abc123",
            "title": "Sample video",
            "duration": 90,
            "status_id": 1,
            "cards": [{
                "type": "f",
                "startTime": [0, 0, 1],
                "data": "",
                "position": 1,
            }],
            "unrelated_secret_field": "must-not-be-emitted",
        })
        self.assertEqual(summary["video_code"], "abc123")
        self.assertEqual(summary["card_count"], 1)
        self.assertEqual(summary["cards"][0]["type"], "f")
        self.assertEqual(summary["cards"][0]["start_time"], [0, 0, 1])
        self.assertNotIn("unrelated_secret_field", summary["video_keys"])
        self.assertNotIn("must-not-be-emitted", repr(summary))

    def test_missing_cards_are_reported_without_mutation(self):
        summary = summarize_video_card_model({"video_code": "x", "title": "No cards"})
        self.assertIsNone(summary["card_count"])
        self.assertEqual(summary["cards"], [])


if __name__ == "__main__":
    unittest.main()

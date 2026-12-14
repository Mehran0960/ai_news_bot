import unittest
from datetime import datetime, timezone

from filo_card_auto_apply import (
    collect_due_targets, select_related_video, build_auto_cards, assert_persisted_auto_cards,
)


class FiloCardAutoApplyTests(unittest.TestCase):
    def test_only_recent_submissions_are_due(self):
        state = {
            "published": {
                "p1": {"filo_video_code": "ABC12345", "filo_upload_status": "submitted_pending_approval",
                       "filo_submitted_at": "2026-12-14T01:00:00+00:00", "title": "گربه بازیگوش"},
                "p2": {"filo_video_code": "OLD12345", "filo_upload_status": "published",
                       "filo_submitted_at": "2026-12-13T23:59:00+00:00"},
                "p3": {"filo_video_code": "BAD12345", "filo_upload_status": "failed",
                       "filo_submitted_at": "2026-12-14T01:00:00+00:00"},
            }
        }
        due = collect_due_targets(state, {"processed": {}, "deferred": {}},
                                  datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc))
        self.assertEqual([x["video_code"] for x in due], ["ABC12345"])

    def test_related_video_requires_strong_topic_match(self):
        target = {"video_code": "ABC12345", "title": "گربه بازیگوش در خانه", "category_id": "cats", "user_id": 7}
        items = [
            {"video_code": "MATCH123", "title": "رفتار جالب گربه بازیگوش", "category_id": "cats",
             "user_id": 7, "duration": 30, "status_id": 1},
            {"video_code": "OTHER123", "title": "راهنمای خرید گوشی موبایل", "category_id": "phones",
             "user_id": 7, "duration": 30, "status_id": 1},
        ]
        self.assertEqual(select_related_video(target, items)["video_code"], "MATCH123")
        self.assertIsNone(select_related_video(target, [items[1]]))

    def test_cards_preserve_layout_and_verify(self):
        target = {"duration": 60}
        related = {"video_code": "MATCH123", "id": 2, "title": "گربه بازیگوش", "duration": 30, "image_path": "/x.jpg"}
        cards = build_auto_cards({"cards": []}, target, related)
        self.assertEqual([x["type"] for x in cards], ["v", "f"])
        self.assertLess(cards[0]["startTime"], cards[1]["startTime"])
        assert_persisted_auto_cards(cards, cards)

    def test_short_video_gets_no_card(self):
        self.assertEqual(build_auto_cards({"cards": []}, {"duration": 10}, None), [])


if __name__ == "__main__":
    unittest.main()

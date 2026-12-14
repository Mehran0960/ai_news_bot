import tempfile
import unittest
from pathlib import Path

from affilio_radar.filo_card_auto_apply import (
    normalize_text, tokens, relevance, load_targets, select_target_window, choose_card_times,
    to_start_time, free_position, _find_candidate,
)

class AutoCardTests(unittest.TestCase):
    def test_persian_normalization_and_tokens(self):
        self.assertEqual(normalize_text("كلیپ يک ویدئو"), "کلیپ یک ویدئو")
        self.assertIn("پالت", tokens("آهنگ جدید پروانه از پالت"))

    def test_relevance_is_conservative(self):
        self.assertTrue(relevance("اسپری خوشبوکننده خودرو", "بوگیر خودرو و ماشین")["acceptable"])
        self.assertFalse(relevance("معمای عددی", "اسپری خوشبوکننده خودرو")["acceptable"])

    def test_candidate_falls_back_to_any_public_offerchin_video_when_topics_differ(self):
        target = {"video_code": "Target1", "title": "معمای عددی", "user_id": 7}
        offerchin_video = {
            "video_code": "Offer01", "status_id": 1, "user_id": 7,
            "id": 101, "title": "اسپری خوشبوکننده خودرو",
            "image_path": "/media/offerchin.jpg", "duration": 30,
        }
        unrelated_account_video = {
            "video_code": "Other01", "status_id": 1, "user_id": 7,
            "id": 202, "title": "معمای عددی و تست هوش",
            "image_path": "/media/other.jpg", "duration": 30,
        }
        # Even a stronger title match is excluded unless its receipt belongs to OfferChin.\n        candidate, match = _find_candidate(
            target, [unrelated_account_video, offerchin_video],
            {"Target1", "Offer01"},
        )
        self.assertEqual(candidate["video_code"], "Offer01")
        self.assertFalse(match["acceptable"])

    def test_candidate_still_prefers_topic_match_within_offerchin(self):
        target = {"video_code": "Target1", "title": "اسپری خوشبوکننده خودرو"}
        unrelated = {
            "video_code": "Offer02", "status_id": 1, "id": 102,
            "title": "معمای عددی", "image_path": "/media/a.jpg", "duration": 25,
        }
        relevant = {
            "video_code": "Offer03", "status_id": 1, "id": 103,
            "title": "بوگیر خودرو و ماشین", "image_path": "/media/b.jpg", "duration": 25,
        }
        candidate, match = _find_candidate(
            target, [unrelated, relevant], {"Target1", "Offer02", "Offer03"},
        )
        self.assertEqual(candidate["video_code"], "Offer03")
        self.assertTrue(match["acceptable"])

    def test_card_times(self):
        self.assertIsNone(choose_card_times(12))
        self.assertEqual(choose_card_times(20), {"follow": 5, "video": 10})
        self.assertEqual(choose_card_times(30), {"follow": 7, "video": 19})
        self.assertIsNone(choose_card_times(8))
        self.assertEqual(to_start_time(3723), [1, 2, 3])

    def test_positions(self):
        self.assertEqual(free_position([{"position": 1}], 1), 0)
        self.assertEqual(free_position([{"position": i} for i in range(5)], 0), -1)

    def test_target_window_rotates_archive_and_keeps_recent_hot(self):
        records = [{"code": str(index), "at": 250 - index} for index in range(250)]
        window_one = select_target_window(records, 1)
        window_two = select_target_window(records, 2)
        self.assertEqual(len(window_one), 120)
        self.assertEqual([x["code"] for x in window_one[:24]], [str(i) for i in range(24)])
        self.assertEqual([x["code"] for x in window_two[:24]], [str(i) for i in range(24)])
        self.assertNotEqual(
            [x["code"] for x in window_one[24:]],
            [x["code"] for x in window_two[24:]],
        )

    def test_load_targets_only_approved_status_and_codes(self):
        payload = {
            "published": {
                "a": {"filo_video_code": "Abcde12", "filo_upload_status": "submitted_pending_approval",
                      "filo_submitted_at": "2026-12-13T10:00:00+00:00", "title": "A"},
                "b": {"filo_video_code": "", "filo_upload_status": "submitted_unconfirmed"},
                "c": {"filo_video_code": "bad code", "filo_upload_status": "published"},
                "d": {"filo_video_code": "Fghij34", "filo_upload_status": "skipped_stale_after_freshness_window"},
            },
            "editorial_delivery_history": [
                {
                    "title": "Editorial public Filo video",
                    "published_at": "2026-12-13T11:00:00+00:00",
                    "destinations": {"filo": {"status": "sent", "message_id": "Edt12345",
                                               "url": "https://ifilo.net/v/Edt12345"}},
                },
                {
                    "title": "Editorial pending review",
                    "published_at": "2026-12-13T12:00:00+00:00",
                    "destinations": {"filo": {"status": "manual_review", "message_id": "Pend12345",
                                               "url": "https://ifilo.net/v/Pend12345"}},
                },
                {
                    "title": "Editorial unknown outcome",
                    "published_at": "2026-12-13T13:00:00+00:00",
                    "destinations": {"filo": {"status": "pending", "url": "https://ifilo.net/v/Pend67890"}},
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(__import__("json").dumps(payload), encoding="utf-8")
            targets = load_targets(path)
            codes = {x["code"] for x in targets}
            self.assertEqual(codes, {"Abcde12", "Edt12345"})
            editorial = next(x for x in targets if x["code"] == "Edt12345")
            self.assertEqual(editorial["source"], "editorial")
            self.assertNotIn("Pend12345", codes)
            self.assertNotIn("Pend67890", codes)

if __name__ == "__main__":
    unittest.main()

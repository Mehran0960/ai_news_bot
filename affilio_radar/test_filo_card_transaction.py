"""Offline tests for the real-video backup preflight model normalization."""
import unittest

from affilio_radar.filo_card_transaction import normalize_edit_response


class CardTransactionModelTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "isRepublish": False,
            "isLockEdit": False,
            "video": {
                "id": 123,
                "video_code": "JViW1PF",
                "title": "Sample product video",
                "description": "Preserve exactly",
                "playlist_id": 0,
                "category_id": 4,
                "has_comment": 1,
                "allow_download": 1,
                "only_in_filo": 0,
                "status_id": 1,
                "made_for_kids": 0,
                "over18": 0,
                "can_republish": 1,
                "made_by_me": 1,
                "cards": [{"type": "f", "startTime": [0, 0, 1], "data": "", "position": 1}],
                "video_url": "https://example.invalid/video.mp4",
                "subtitle_file_name": "sub.srt",
                "duration": 12,
            },
        }

    def test_normalizes_complete_edit_model_and_preserves_flags(self):
        model = normalize_edit_response(self.payload, "JViW1PF")
        self.assertEqual(model["id"], 123)
        self.assertEqual(model["title"], "Sample product video")
        self.assertFalse(model["jost_save_cards"])
        self.assertEqual(model["cards"], self.payload["video"]["cards"])
        self.assertTrue(model["has_comment"])
        self.assertTrue(model["allow_download"])
        self.assertTrue(model["made_by_me"])
        self.assertFalse(model["made_for_kids"])
        self.assertFalse(model["over18"])
        self.assertEqual(model["subtitle_file_name"], "sub.srt")

    def test_rejects_locked_video(self):
        payload = {**self.payload, "isLockEdit": True}
        with self.assertRaisesRegex(RuntimeError, "locked"):
            normalize_edit_response(payload, "JViW1PF")

    def test_rejects_wrong_code_status_and_missing_id(self):
        with self.assertRaisesRegex(RuntimeError, "code_mismatch"):
            normalize_edit_response(self.payload, "wrong123")
        payload = {**self.payload, "video": {**self.payload["video"], "status_id": 11}}
        with self.assertRaisesRegex(RuntimeError, "status_1"):
            normalize_edit_response(payload, "JViW1PF")
        payload = {**self.payload, "video": {**self.payload["video"], "id": None}}
        with self.assertRaisesRegex(RuntimeError, "id_missing"):
            normalize_edit_response(payload, "JViW1PF")

    def test_rejects_over_capacity_existing_cards(self):
        payload = {**self.payload, "video": {**self.payload["video"], "cards": [{}, {}, {}, {}, {}, {}]}}
        with self.assertRaisesRegex(RuntimeError, "card_count_invalid"):
            normalize_edit_response(payload, "JViW1PF")


if __name__ == "__main__":
    unittest.main()

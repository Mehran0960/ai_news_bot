import unittest
from affilio_radar.filo_card_apply_pilot import (
    assert_pilot_target, build_follow_card, build_form_model, normalize_metadata,
)


class PilotTests(unittest.TestCase):
    def test_follow_card_shape(self):
        self.assertEqual(
            build_follow_card(5),
            {"type": "f", "startTime": [0, 0, 5], "data": "", "position": 1},
        )

    def test_form_model_preserves_flags_and_existing_cards(self):
        source = {
            "id": 123, "title": "Pilot", "description": "keep", "playlist_id": 2,
            "category_id": 4, "status_id": 1, "has_comment": 1, "allow_download": 1,
            "only_in_filo": 0, "made_for_kids": 0, "over18": 0, "can_republish": 1,
            "made_by_me": 1, "video_url": "https://example.invalid/video.mp4",
            "cards": [{"type": "v", "startTime": [0, 0, 5], "data": {"video_code": "abc"}, "position": 0}],\n            "playlist_id": None, "category_id": None,
            "subtitle_file_name": "sub.srt",
        }
        model = build_form_model(source, False)
        self.assertEqual(model["id"], 123)\n        self.assertEqual(model["playlist_id"], 0)\n        self.assertEqual(model["category_id"], 0)
        self.assertEqual(model["cards"], source["cards"])
        self.assertFalse(model["made_for_kids"])
        self.assertFalse(model["over18"])
        self.assertFalse(model["jost_save_cards"])

    def test_metadata_normalization(self):
        model = build_form_model({"id": 1, "playlist_id": 2, "has_comment": 1}, False)
        other = {**model, "playlist_id": "2", "has_comment": True}
        self.assertEqual(normalize_metadata(model), normalize_metadata(other))

    def test_fixed_target(self):
        assert_pilot_target("Mehran0960/ai_news_bot", "QO6tdMI", 5)
        with self.assertRaises(ValueError):
            assert_pilot_target("Mehran0960/Goushibaaz", "QO6tdMI", 5)
        with self.assertRaises(ValueError):
            assert_pilot_target("Mehran0960/ai_news_bot", "other", 5)
        with self.assertRaises(ValueError):
            assert_pilot_target("Mehran0960/ai_news_bot", "QO6tdMI", 30)


if __name__ == "__main__":
    unittest.main()

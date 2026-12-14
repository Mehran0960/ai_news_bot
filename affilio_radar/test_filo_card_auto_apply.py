import unittest

try:
    from .filo_card_auto_apply import (
    title_tokens, related_video_score, select_related_video,
    card_times, build_form_model, normalize_metadata, build_cards_to_add,
)
except ImportError:  # Running the suite from the affilio_radar directory.
    from filo_card_auto_apply import (
        title_tokens, related_video_score, select_related_video,
        card_times, build_form_model, normalize_metadata, build_cards_to_add,
    )


class AutomaticCardTests(unittest.TestCase):
    def setUp(self):
        self.target = {
            "id": 10, "video_code": "abc123", "user_id": 7, "category_id": 4,
            "title": "دوچرخه سواری هیجان انگیز در جنگل", "duration": 120,
            "status_id": 1,
        }
        self.related = {
            "id": 11, "video_code": "def456", "user_id": 7, "category_id": 4,
            "title": "دوچرخه سواری در طبیعت و جنگل", "duration": 90,
            "status_id": 1, "image_path": "/images/def456.jpg",
        }

    def test_persian_tokenization_ignores_stop_words(self):
        values = title_tokens("آشپزی در طبیعت و چالش")
        self.assertIn("آشپزی", values)
        self.assertNotIn("و", values)
        self.assertNotIn("در", values)

    def test_related_video_requires_same_account_and_relevance(self):
        self.assertIsNotNone(related_video_score(self.target, self.related))
        unrelated = {**self.related, "category_id": 9, "title": "آموزش زبان انگلیسی"}
        self.assertIsNone(related_video_score(self.target, unrelated))
        other_owner = {**self.related, "user_id": 8}
        self.assertIsNone(related_video_score(self.target, other_owner))
        self.assertEqual(select_related_video(self.target, [unrelated, self.related])["video_code"], "def456")

    def test_timing_stays_inside_video(self):
        self.assertEqual(card_times(120), {"follow": 30, "related": 91})
        with self.assertRaises(ValueError):
            card_times(12)

    def test_builds_both_cards_when_relevant_video_exists(self):
        additions = build_cards_to_add({"cards": []}, self.related, 120)
        self.assertEqual([card["type"] for card in additions], ["f", "v"])
        self.assertEqual(additions[0]["startTime"], [0, 0, 30])
        self.assertEqual(additions[1]["startTime"], [0, 0, 91])
        self.assertEqual(additions[1]["data"]["video_code"], "def456")

    def test_existing_follow_only_adds_related_video(self):
        existing_follow = {"type": "f", "startTime": [0, 0, 20], "data": "", "position": 1}
        additions = build_cards_to_add({"cards": [existing_follow]}, self.related, 120)
        self.assertEqual(len(additions), 1)
        self.assertEqual(additions[0]["type"], "v")

    def test_idempotency_for_existing_cards(self):
        existing = build_cards_to_add({"cards": []}, self.related, 120)
        self.assertEqual(build_cards_to_add({"cards": existing}, self.related, 120), [])

    def test_does_not_randomly_select_unrelated_video(self):
        unrelated = {**self.related, "category_id": 9, "title": "آموزش زبان انگلیسی"}
        self.assertEqual(build_cards_to_add({"cards": []}, None, 120)[0]["type"], "f")
        self.assertIsNone(select_related_video(self.target, [unrelated]))

    def test_enforces_five_card_cap(self):
        with self.assertRaises(ValueError):
            build_cards_to_add({"cards": [{}, {}, {}, {}, {}]}, self.related, 120)

    def test_form_metadata_normalization_preserves_existing_flags(self):
        source = {
            "id": 10, "video_code": "abc123", "title": "A test video",
            "description": "keep", "status_id": 1, "has_comment": 1,
            "allow_download": 1, "made_by_me": 1, "made_for_kids": 0,
            "over18": 0, "can_republish": 1, "cards": [],
        }
        model = build_form_model(source)
        self.assertFalse(model["made_for_kids"])
        self.assertFalse(model["over18"])
        self.assertTrue(model["made_by_me"])
        self.assertEqual(normalize_metadata(model), normalize_metadata({**model, "has_comment": True}))


if __name__ == "__main__":
    unittest.main()

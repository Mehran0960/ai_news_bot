import unittest

from repair_filo_past_video_flags import collect_offerchin_filo_videos


class OfferChinHistoricalFiloRepairTests(unittest.TestCase):
    def test_extracts_unique_offerchin_codes_from_nested_state(self):
        state = {
            "published": {
                "one": {
                    "filo_video_code": "Abc1234",
                    "filo_video_url": "https://ifilo.net/v/Abc1234",
                    "title": "ویدئوی اول",
                }
            },
            "history": [
                {
                    "filo_video_code": "Def5678",
                    "filo_video_url": "https://ifilo.net/v/Def5678",
                    "title": "ویدئوی دوم",
                },
                {
                    "filo_video_code": "Abc1234",
                    "filo_video_url": "https://ifilo.net/v/Abc1234",
                    "title": "ویدئوی تکراری",
                },
            ],
        }

        result = collect_offerchin_filo_videos(state)

        self.assertEqual([item["code"] for item in result], ["Abc1234", "Def5678"])
        self.assertEqual(result[0]["title"], "ویدئوی تکراری")
        self.assertEqual(result[1]["url"], "https://ifilo.net/v/Def5678")

    def test_ignores_non_filo_urls_and_mismatched_codes(self):
        state = {
            "bad_host": {
                "filo_video_code": "Abc1234",
                "filo_video_url": "https://example.com/v/Abc1234",
            },
            "mismatch": {
                "filo_video_code": "Other999",
                "filo_video_url": "https://ifilo.net/v/Abc1234",
            },
            "malformed": {
                "filo_video_code": "Abc1234",
                "filo_video_url": "https://ifilo.net/video/Abc1234",
            },
        }

        self.assertEqual(collect_offerchin_filo_videos(state), [])


if __name__ == "__main__":
    unittest.main()

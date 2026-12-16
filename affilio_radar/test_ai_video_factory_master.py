from __future__ import annotations

import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from ai_video_factory.master_video import (
    MasterVideoError, _candidate_segments, build_master_from_audio,
    validate_script,
)
from ai_video_factory.generate_script import ScriptGenerationError, load_source_pack
from ai_video_factory.tiny_ava_tts import synthesize_segments


def source_pack():
    return {
        "topic": "راهنمای خرید گوشی برای نیاز روزمره",
        "purpose": "آموزش تصمیم‌گیری بدون معرفی محصول یا عدد ساختگی",
        "audience": "خریدار فارسی‌زبان",
        "sources": [
            {
                "id": "android-help",
                "title": "راهنمای رسمی Android",
                "url": "https://support.google.com/android/",
                "verified_facts": ["تنظیمات دستگاه و به‌روزرسانی‌ها از بخش تنظیمات قابل بررسی‌اند."]
            },
            {
                "id": "android-security",
                "title": "امنیت Android",
                "url": "https://source.android.com/docs/security",
                "verified_facts": ["امنیت دستگاه به به‌روزرسانی و تنظیمات محافظتی وابسته است."]
            }
        ]
    }


def scene(index, seconds=8.0):
    return {
        "heading": f"بخش شماره {index}",
        "hook": f"این نکته مهم شماره {index} را از دست ندهید.",
        "topic_key": f"topic-{index}",
        "visual_type": "steps",
        "evidence_ids": ["android-help", "android-security"],
        "narration": (
            "برای تصمیم‌گیری بهتر، ابتدا نیاز واقعی خود را مشخص کنید. "
            "سپس گزینه‌ها را با معیارهای روشن مقایسه کنید و از انتخاب عجولانه دوری کنید. "
            "در پایان، اطلاعات رسمی و شرایط خدمات را دوباره بررسی کنید."
        ),
        "on_screen_points": ["نیاز واقعی را مشخص کنید", "گزینه‌ها را مقایسه کنید"],
        "scores": {"hook": .88, "standalone": .86, "completeness": .91, "clarity": .94}
    }


def spec():
    return {
        "title": "راهنمای تصمیم‌گیری بهتر هنگام خرید گوشی",
        "hook": "قبل از خرید، این سه بررسی را انجام دهید.",
        "description": "راهنمای عمومی و غیرمدل‌محور.",
        "sources": source_pack()["sources"],
        "scenes": [scene(1), scene(2), scene(3)],
        "closing_narration": "ممنون که این ویدئو را تماشا کردید."
    }


def write_test_wav(path: Path, duration: float = 8.0, sample_rate: int = 24000):
    frames = int(duration * sample_rate)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        raw = bytearray()
        for idx in range(frames):
            sample = int(800 * math.sin(2 * math.pi * 440 * idx / sample_rate))
            raw.extend(struct.pack("<h", sample))
        wav.writeframes(raw)


class SourcePackTests(unittest.TestCase):
    def test_requires_two_sources_with_verified_facts(self):
        pack = source_pack()
        self.assertEqual(len(load_source_pack_from_obj(pack)["sources"]), 2)

    def test_rejects_source_without_verified_facts(self):
        pack = source_pack()
        pack["sources"][0]["verified_facts"] = []
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sources.json"
            path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ScriptGenerationError, "verified_facts_required"):
                load_source_pack(path)


def load_source_pack_from_obj(pack):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "sources.json"
        path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
        return load_source_pack(path)


class ScriptGateTests(unittest.TestCase):
    def test_accepts_evidence_linked_script(self):
        checked = validate_script(spec())
        self.assertEqual(len(checked["scenes"]), 3)

    def test_rejects_scene_without_evidence_id(self):
        invalid = spec()
        invalid["scenes"][1]["evidence_ids"] = ["made-up-source"]
        with self.assertRaisesRegex(MasterVideoError, "evidence_ids_invalid"):
            validate_script(invalid)

    def test_rejects_scene_without_quality_scores(self):
        invalid = spec()
        invalid["scenes"][0].pop("scores")
        with self.assertRaisesRegex(MasterVideoError, "scores_required"):
            validate_script(invalid)

    def test_builds_candidates_from_complete_scene_groups(self):
        scenes = [scene(1), scene(2), scene(3)]
        timings = [
            {"start_seconds": 0.0, "end_seconds": 10.1},
            {"start_seconds": 10.1, "end_seconds": 20.2},
            {"start_seconds": 20.2, "end_seconds": 30.3},
        ]
        rows = _candidate_segments(scenes, timings)
        self.assertTrue(any(row["start_seconds"] == 0.0 and row["end_seconds"] == 30.3 for row in rows))
        self.assertTrue(all(20 <= row["end_seconds"] - row["start_seconds"] <= 60 for row in rows))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is unavailable")
class MasterRenderTests(unittest.TestCase):
    def test_renders_original_master_from_audio_and_custom_graphics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            wavs = []
            for index in range(1, 5):
                path = root / f"audio-{index}.wav"
                write_test_wav(path, 8.0 if index < 4 else 2.0)
                wavs.append(path)
            report = build_master_from_audio(
                spec(), wavs, root / "output", render_short_clips=False
            )
            master = root / "output" / "master_16x9.mp4"
            self.assertTrue(master.is_file() and master.stat().st_size > 10000)
            self.assertEqual(report["master_dimensions"], {"width": 1920, "height": 1080})
            self.assertEqual(report["visual_source"], "original_project_generated_vector_graphics")
            self.assertEqual(report["voice_model"]["license"], "CC-BY-4.0")
            self.assertEqual(report["publish_status"], "not_published")
            self.assertTrue((root / "output" / "video_description.txt").is_file())
            self.assertEqual(len(report["scene_timings"]), 3)


class TtsValidationTests(unittest.TestCase):
    def test_rejects_unsupported_voice_without_downloading_weights(self):
        with self.assertRaisesRegex(ValueError, "voice_must_be_one_of"):
            synthesize_segments(["سلام، این یک آزمون است."], "/tmp/unused", voice="unknown")

    def test_rejects_empty_narration_without_downloading_weights(self):
        with self.assertRaisesRegex(ValueError, "narration_texts_must_be_nonempty"):
            synthesize_segments([], "/tmp/unused")


if __name__ == "__main__":
    unittest.main()

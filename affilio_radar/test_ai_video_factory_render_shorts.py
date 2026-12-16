from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_factory.render_shorts import (
    VideoFactoryError, load_manifest, probe_video, render_manifest, select_candidates
)


def candidate(clip_id, start, end, topic="topic-a", scores=None):
    return {
        "id": clip_id, "start_seconds": start, "end_seconds": end,
        "title": f"عنوان {clip_id}", "hook": f"قلاب {clip_id}",
        "topic_key": topic,
        "scores": scores or {
            "hook": 0.95, "standalone": 0.95,
            "completeness": 0.95, "clarity": 0.95
        }
    }


def rights():
    return {
        "basis": "owned", "commercial_use": True, "derivatives_allowed": True,
        "audio_cleared": True, "evidence_ref": "generation-record-001"
    }


class ManifestTests(unittest.TestCase):
    def write(self, payload):
        folder = tempfile.TemporaryDirectory()
        path = Path(folder.name) / "manifest.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.addCleanup(folder.cleanup)
        return path

    def test_loads_valid_manifest(self):
        path = self.write({
            "source_id": "master-001", "source_duration_seconds": 180,
            "rights": rights(), "segments": [candidate("clip-1", 10, 40)]
        })
        loaded = load_manifest(path)
        self.assertEqual(loaded["source_id"], "master-001")
        self.assertEqual(loaded["source_duration_seconds"], 180.0)

    def test_rejects_missing_rights_evidence(self):
        path = self.write({"source_id": "master-001", "segments": [candidate("x", 1, 31)]})
        with self.assertRaisesRegex(VideoFactoryError, "source_rights_evidence_required"):
            load_manifest(path)

    def test_rejects_unlicensed_commercial_use(self):
        bad = rights()
        bad["commercial_use"] = False
        path = self.write({"source_id": "master-001", "rights": bad,
                           "segments": [candidate("x", 1, 31)]})
        with self.assertRaisesRegex(VideoFactoryError, "commercial_use_not_cleared"):
            load_manifest(path)

    def test_rejects_missing_source_id(self):
        path = self.write({"rights": rights(), "segments": [candidate("x", 1, 31)]})
        with self.assertRaisesRegex(VideoFactoryError, "source_id_required"):
            load_manifest(path)


class CandidateSelectionTests(unittest.TestCase):
    def test_selects_highest_scoring_and_prefers_topic_diversity(self):
        manifest = {"source_duration_seconds": 240, "segments": [
            candidate("clip-a", 0, 30, "a"),
            candidate("clip-b", 40, 70, "a"),
            candidate("clip-c", 80, 110, "b", {
                "hook": .90, "standalone": .90, "completeness": .90, "clarity": .90
            })
        ]}
        selected, counts = select_candidates(manifest, max_clips=2)
        self.assertEqual([x.clip_id for x in selected], ["clip-a", "clip-c"])
        self.assertEqual(counts["selected"], 2)

    def test_rejects_overlapping_near_duplicates(self):
        manifest = {"source_duration_seconds": 120, "segments": [
            candidate("a", 10, 50, "a"), candidate("b", 15, 55, "b")
        ]}
        selected, counts = select_candidates(manifest)
        self.assertEqual(len(selected), 1)
        self.assertEqual(counts["selected"], 1)

    def test_rejects_low_quality_and_invalid_scores(self):
        low = candidate("low", 10, 40, "low", {
            "hook": .2, "standalone": .2, "completeness": .2, "clarity": .2
        })
        invalid = candidate("invalid", 50, 80, "invalid", {
            "hook": 1.2, "standalone": .9, "completeness": .9, "clarity": .9
        })
        selected, counts = select_candidates({"segments": [low, invalid]})
        self.assertEqual(selected, [])
        self.assertEqual(counts["below_score"], 1)
        self.assertEqual(counts["rejected"], 1)

    def test_enforces_duration_and_source_bounds(self):
        manifest = {"source_duration_seconds": 45, "segments": [
            candidate("short", 1, 10), candidate("past-end", 20, 50, "b")
        ]}
        selected, counts = select_candidates(manifest)
        self.assertEqual(selected, [])
        self.assertEqual(counts["rejected"], 2)

    def test_deduplicates_ids_and_sanitizes_filename(self):
        rows = [candidate("safe/clip", 1, 31, "a"), candidate("safe/clip", 40, 70, "b")]
        selected, counts = select_candidates({"segments": rows})
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].clip_id, "safe-clip")
        self.assertEqual(counts["rejected"], 1)

    def test_rejects_non_finite_scores(self):
        bad = candidate("nan", 1, 31)
        bad["scores"]["hook"] = float("nan")
        selected, counts = select_candidates({"segments": [bad]})
        self.assertEqual(selected, [])
        self.assertEqual(counts["rejected"], 1)


@unittest.skipUnless(shutil.which("ffprobe"), "ffprobe is unavailable")
class ProbeTests(unittest.TestCase):
    def test_rejects_missing_file(self):
        with self.assertRaisesRegex(VideoFactoryError, "source_video_missing_or_empty"):
            probe_video("/no/such/video.mp4")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are unavailable")
    def test_renders_vertical_clip_and_never_marks_it_published(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "master.mp4"
            manifest_path = root / "manifest.json"
            output = root / "out"
            subprocess.run([
                shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100:duration=4",
                "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(source)
            ], check=True, capture_output=True, timeout=60)
            manifest_path.write_text(json.dumps({
                "source_id": "synthetic-owned-test",
                "source_duration_seconds": 4,
                "rights": rights(),
                "segments": [candidate("clip-01", 0.2, 3.8)]
            }), encoding="utf-8")
            report = render_manifest(
                source, manifest_path, output,
                min_duration=3, max_duration=4, min_score=0.7
            )
            rendered = probe_video(output / "clip-01.mp4")
            self.assertEqual((rendered["width"], rendered["height"]), (1080, 1920))
            self.assertEqual(report["publish_status"], "not_published")
            self.assertEqual(report["clips"][0]["status"], "rendered")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Render standalone vertical clips from an owned/licensed long-form master.

An upstream transcript analyser supplies candidate time ranges and quality scores.
This module validates the rights evidence, selects non-overlapping candidates,
and renders 9:16 MP4 artifacts. It does not discover, download, generate, or
publish source videos. Destination adapters must remain separate.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

WIDTH, HEIGHT, FPS = 1080, 1920, 30
WEIGHTS = {"hook": 0.30, "standalone": 0.30, "completeness": 0.22, "clarity": 0.18}
SCORE_FIELDS = tuple(WEIGHTS)
SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")


class VideoFactoryError(RuntimeError):
    """Raised when source media, rights, or a candidate fails a required gate."""


@dataclass(frozen=True)
class ClipCandidate:
    clip_id: str
    start_seconds: float
    end_seconds: float
    title: str
    hook: str
    topic_key: str
    scores: dict[str, float]
    composite_score: float

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _safe_id(value: str) -> str:
    result = SAFE_ID.sub("-", value.strip()).strip("-_")[:64]
    if not result:
        raise VideoFactoryError("clip_id_invalid")
    return result


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Load a manifest and fail closed when commercial derivative rights are unclear."""
    file_path = Path(path)
    if not file_path.is_file():
        raise VideoFactoryError("manifest_file_not_found")
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise VideoFactoryError(f"manifest_read_failed:{type(exc).__name__}") from exc
    if not isinstance(payload, dict) or not str(payload.get("source_id") or "").strip():
        raise VideoFactoryError("source_id_required")

    rights = payload.get("rights")
    if not isinstance(rights, dict):
        raise VideoFactoryError("source_rights_evidence_required")
    if str(rights.get("basis") or "").lower() not in {"owned", "licensed"}:
        raise VideoFactoryError("source_rights_basis_invalid")
    for key, error in (
        ("commercial_use", "commercial_use_not_cleared"),
        ("derivatives_allowed", "derivatives_not_cleared"),
        ("audio_cleared", "source_audio_rights_not_cleared"),
    ):
        if rights.get(key) is not True:
            raise VideoFactoryError(error)
    if not str(rights.get("evidence_ref") or "").strip():
        raise VideoFactoryError("source_rights_evidence_ref_required")

    rows = payload.get("segments")
    if not isinstance(rows, list) or not rows:
        raise VideoFactoryError("segments_must_be_nonempty_list")
    if payload.get("source_duration_seconds") is not None:
        duration = _number(payload["source_duration_seconds"])
        if duration is None or duration <= 0:
            raise VideoFactoryError("source_duration_seconds_invalid")
        payload["source_duration_seconds"] = duration
    return payload


def _candidate(
    row: Any, source_duration: float | None, min_duration: float, max_duration: float
) -> tuple[ClipCandidate | None, str | None]:
    if not isinstance(row, dict):
        return None, "candidate_not_object"
    raw_id = str(row.get("id") or "").strip()
    if not raw_id:
        return None, "clip_id_missing"
    try:
        clip_id = _safe_id(raw_id)
    except VideoFactoryError:
        return None, "clip_id_invalid"

    start, end = _number(row.get("start_seconds")), _number(row.get("end_seconds"))
    if start is None or end is None or start < 0 or end <= start:
        return None, "time_range_invalid"
    duration = end - start
    if duration < min_duration or duration > max_duration:
        return None, "duration_outside_limits"
    if source_duration is not None and end > source_duration + 0.25:
        return None, "segment_exceeds_source_duration"

    title, hook = str(row.get("title") or "").strip(), str(row.get("hook") or "").strip()
    if not title or len(title) > 120 or not hook or len(hook) > 240:
        return None, "title_or_hook_invalid"
    raw_scores = row.get("scores")
    if not isinstance(raw_scores, dict):
        return None, "scores_missing"
    scores: dict[str, float] = {}
    for key in SCORE_FIELDS:
        score = _number(raw_scores.get(key))
        if score is None or not 0 <= score <= 1:
            return None, f"score_{key}_invalid"
        scores[key] = score
    composite = sum(scores[key] * WEIGHTS[key] for key in SCORE_FIELDS)
    return ClipCandidate(
        clip_id, start, end, title, hook,
        str(row.get("topic_key") or "").strip().casefold(),
        scores, round(composite, 4)
    ), None


def _overlap_ratio(a: ClipCandidate, b: ClipCandidate) -> float:
    overlap = max(0.0, min(a.end_seconds, b.end_seconds) - max(a.start_seconds, b.start_seconds))
    return overlap / min(a.duration_seconds, b.duration_seconds)


def select_candidates(
    manifest: dict[str, Any], *, max_clips: int = 5, min_duration: float = 20.0,
    max_duration: float = 60.0, min_score: float = 0.72,
    max_overlap_ratio: float = 0.20,
) -> tuple[list[ClipCandidate], dict[str, int]]:
    """Rank semantic candidates, favor topic diversity, and reject overlapping cuts."""
    if max_clips < 1:
        raise ValueError("max_clips_must_be_positive")
    if min_duration <= 0 or max_duration < min_duration:
        raise ValueError("duration_limits_invalid")
    if not 0 <= min_score <= 1 or not 0 <= max_overlap_ratio < 1:
        raise ValueError("selection_threshold_invalid")

    source_duration = _number(manifest.get("source_duration_seconds"))
    counters = {"input": 0, "valid": 0, "below_score": 0, "rejected": 0, "selected": 0}
    valid: list[ClipCandidate] = []
    seen: set[str] = set()
    rows = manifest.get("segments")
    if not isinstance(rows, list):
        raise VideoFactoryError("segments_must_be_list")

    for row in rows:
        counters["input"] += 1
        item, _reason = _candidate(row, source_duration, min_duration, max_duration)
        if item is None or item.clip_id in seen:
            counters["rejected"] += 1
            continue
        seen.add(item.clip_id)
        counters["valid"] += 1
        if item.composite_score < min_score:
            counters["below_score"] += 1
            continue
        valid.append(item)

    ranked = sorted(
        valid,
        key=lambda item: (
            -item.composite_score, -item.scores["standalone"],
            -item.scores["completeness"], item.start_seconds, item.clip_id
        ),
    )
    selected: list[ClipCandidate] = []
    deferred: list[ClipCandidate] = []
    topics: set[str] = set()

    def fits(item: ClipCandidate) -> bool:
        return all(_overlap_ratio(item, old) < max_overlap_ratio for old in selected)

    for item in ranked:
        if len(selected) >= max_clips:
            break
        if not fits(item):
            counters["rejected"] += 1
        elif item.topic_key and item.topic_key in topics:
            deferred.append(item)
        else:
            selected.append(item)
            if item.topic_key:
                topics.add(item.topic_key)

    for item in deferred:
        if len(selected) >= max_clips:
            break
        if fits(item):
            selected.append(item)

    selected.sort(key=lambda item: item.start_seconds)
    counters["selected"] = len(selected)
    return selected, counters


def _binary(name: str, explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    resolved = shutil.which(name)
    if not resolved:
        raise VideoFactoryError(f"{name}_not_found")
    return resolved


def probe_video(path: str | Path, *, ffprobe: str | None = None) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.is_file() or file_path.stat().st_size <= 0:
        raise VideoFactoryError("source_video_missing_or_empty")
    command = [
        _binary("ffprobe", ffprobe), "-v", "error", "-show_streams",
        "-show_format", "-of", "json", str(file_path)
    ]
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        payload = json.loads(result.stdout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise VideoFactoryError(f"source_probe_failed:{type(exc).__name__}") from exc
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        raise VideoFactoryError("source_streams_missing")
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    try:
        duration = float(payload["format"]["duration"])
        width, height = int(video["width"]), int(video["height"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise VideoFactoryError("source_probe_metadata_invalid") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise VideoFactoryError("source_duration_invalid")
    if not video or width <= 0 or height <= 0:
        raise VideoFactoryError("source_video_stream_required")
    if not audio:
        raise VideoFactoryError("source_audio_stream_required")
    return {"duration_seconds": duration, "width": width, "height": height}


def render_clip(
    source_path: str | Path, item: ClipCandidate, output_path: str | Path,
    *, ffmpeg: str | None = None,
) -> Path:
    """Render a 9:16 version while fitting the complete original frame in view."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    filter_graph = (
        "[0:v]split=2[background][foreground];"
        f"[background]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH}:{HEIGHT},boxblur=24:12,eq=brightness=-0.18:saturation=0.82[bg];"
        f"[foreground]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[v]"
    )
    command = [
        _binary("ffmpeg", ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{item.start_seconds:.3f}", "-i", str(source_path),
        "-t", f"{item.duration_seconds:.3f}", "-filter_complex", filter_graph,
        "-map", "[v]", "-map", "0:a:0", "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-af", "loudnorm=I=-16:LRA=11:TP=-1.5",
        "-movflags", "+faststart", "-shortest", str(target)
    ]
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True,
                                encoding="utf-8", timeout=1800)
    except subprocess.TimeoutExpired as exc:
        raise VideoFactoryError("ffmpeg_render_timed_out") from exc
    if result.returncode != 0:
        detail = " | ".join((result.stderr or "").strip().splitlines()[-8:])[-1200:]
        raise VideoFactoryError(f"ffmpeg_render_failed:{detail or result.returncode}")
    if not target.is_file() or target.stat().st_size <= 0:
        raise VideoFactoryError("rendered_clip_missing_or_empty")
    return target


def render_manifest(
    source_path: str | Path, manifest_path: str | Path, output_dir: str | Path,
    *, max_clips: int = 5, min_duration: float = 20.0, max_duration: float = 60.0,
    min_score: float = 0.72, dry_run: bool = False,
    ffmpeg: str | None = None, ffprobe: str | None = None,
) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    source = probe_video(source_path, ffprobe=ffprobe)
    declared = _number(manifest.get("source_duration_seconds"))
    if declared is not None and abs(declared - source["duration_seconds"]) > 2.0:
        raise VideoFactoryError("manifest_source_duration_mismatch")
    manifest["source_duration_seconds"] = source["duration_seconds"]
    selected, counts = select_candidates(
        manifest, max_clips=max_clips, min_duration=min_duration,
        max_duration=max_duration, min_score=min_score
    )
    if not selected:
        raise VideoFactoryError("no_candidate_passed_selection_gates")

    output = Path(output_dir)
    if not dry_run:
        output.mkdir(parents=True, exist_ok=True)
    clips: list[dict[str, Any]] = []
    for item in selected:
        filename = f"{item.clip_id}.mp4"
        row = {
            "clip_id": item.clip_id, "title": item.title, "hook": item.hook,
            "topic_key": item.topic_key, "start_seconds": item.start_seconds,
            "end_seconds": item.end_seconds, "duration_seconds": round(item.duration_seconds, 3),
            "scores": item.scores, "composite_score": item.composite_score,
            "output_file": filename, "status": "selected_only" if dry_run else "rendered"
        }
        if not dry_run:
            target = render_clip(source_path, item, output / filename, ffmpeg=ffmpeg)
            rendered = probe_video(target, ffprobe=ffprobe)
            if (rendered["width"], rendered["height"]) != (WIDTH, HEIGHT):
                raise VideoFactoryError("rendered_clip_dimensions_invalid")
            if abs(rendered["duration_seconds"] - item.duration_seconds) > 1.25:
                raise VideoFactoryError("rendered_clip_duration_mismatch")
            row["file_size_bytes"] = target.stat().st_size
        clips.append(row)

    report = {
        "source_id": manifest["source_id"],
        "rights_evidence_ref": manifest["rights"]["evidence_ref"],
        "source_duration_seconds": round(source["duration_seconds"], 3),
        "source_dimensions": {"width": source["width"], "height": source["height"]},
        "output_dimensions": {"width": WIDTH, "height": HEIGHT},
        "selection": counts, "dry_run": dry_run,
        "publish_status": "not_published", "clips": clips
    }
    if not dry_run:
        (output / "render_manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render standalone 9:16 clips from owned/licensed video.")
    parser.add_argument("--source", required=True, help="Owned/licensed source MP4")
    parser.add_argument("--manifest", required=True, help="Candidate timecodes and rights-evidence JSON")
    parser.add_argument("--output-dir", default="video_artifacts/ai_video_factory")
    parser.add_argument("--max-clips", type=int, default=5)
    parser.add_argument("--min-duration", type=float, default=20.0)
    parser.add_argument("--max-duration", type=float, default=60.0)
    parser.add_argument("--min-score", type=float, default=0.72)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ffmpeg")
    parser.add_argument("--ffprobe")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = render_manifest(
            args.source, args.manifest, args.output_dir, max_clips=args.max_clips,
            min_duration=args.min_duration, max_duration=args.max_duration,
            min_score=args.min_score, dry_run=args.dry_run,
            ffmpeg=args.ffmpeg, ffprobe=args.ffprobe
        )
    except (VideoFactoryError, OSError, ValueError) as exc:
        print(f"AI_VIDEO_FACTORY_RENDER_FAILED reason={exc}", file=sys.stderr)
        return 2
    rendered = sum(row["status"] == "rendered" for row in report["clips"])
    print(
        f"AI_VIDEO_FACTORY_RENDER_SUMMARY source_id={report['source_id']} "
        f"selected={report['selection']['selected']} rendered={rendered} "
        f"dry_run={str(args.dry_run).lower()} publish_status=not_published"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

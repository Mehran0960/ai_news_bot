#!/usr/bin/env python3
"""Create an original Persian 16:9 master video and derive 9:16 clips.

The master is authored by this project from a sourced script, locally generated
Persian narration, and original vector/typographic scenes. It does not download
or republish other creators' videos. Stock footage is deliberately not required
for the initial production path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont, features

try:
    from .render_shorts import render_manifest
except ImportError:  # direct script execution
    from render_shorts import render_manifest

WIDTH, HEIGHT, FPS = 1920, 1080, 25
VOICE_MODEL = "mehdi-hf/tiny-ava"
VOICE_MODEL_URL = "https://huggingface.co/mehdi-hf/tiny-ava"
VOICE_MODEL_LICENSE = "CC-BY-4.0"
VOICE_ATTRIBUTION = "Powered by tiny-ava (Mehdi Allahyari / OncillaAI)"
FONT_LICENSE = "SIL Open Font License 1.1"
ROOT = Path(__file__).resolve().parents[1]
FONT_HEADING = ROOT / "assets" / "fonts" / "Lalezar-Regular.ttf"
FONT_BODY = ROOT / "assets" / "fonts" / "Vazirmatn-ExtraBold.ttf"
RAQM = False
try:
    RAQM = bool(features.check_feature("raqm"))
except Exception:
    pass


class MasterVideoError(RuntimeError):
    """Raised when a source pack, narration, or master render fails a gate."""


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9\u0600-\u06FF_-]+", "-", str(value or "").strip())
    slug = slug.strip("-_")[:64]
    return slug or "original-video"


def _source_is_valid(source: Any) -> bool:
    if not isinstance(source, dict):
        return False
    source_id = str(source.get("id") or "").strip()
    title = str(source.get("title") or "").strip()
    url = str(source.get("url") or "").strip()
    facts = source.get("verified_facts")
    parsed = urlparse(url)
    return bool(
        source_id and title and parsed.scheme == "https" and parsed.netloc
        and isinstance(facts, list) and facts
        and all(isinstance(item, str) and item.strip() for item in facts)
    )


def validate_script(spec: Any) -> dict:
    """Fail closed on unsourced scripts, thin outlines, and non-independent scenes."""
    if not isinstance(spec, dict):
        raise MasterVideoError("script_spec_must_be_object")
    title = str(spec.get("title") or "").strip()
    hook = str(spec.get("hook") or "").strip()
    if not title or len(title) > 110 or not hook or len(hook) > 240:
        raise MasterVideoError("title_or_hook_invalid")
    if len(title) < 8:
        raise MasterVideoError("title_too_short")
    sources = spec.get("sources")
    if not isinstance(sources, list) or not sources or not all(_source_is_valid(x) for x in sources):
        raise MasterVideoError("at_least_one_valid_https_source_required")
    scenes = spec.get("scenes")
    if not isinstance(scenes, list) or len(scenes) < 3 or len(scenes) > 20:
        raise MasterVideoError("scene_count_must_be_3_to_20")
    valid_source_ids = {str(item["id"]) for item in sources}
    validated: list[dict] = []
    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise MasterVideoError(f"scene_{index}_must_be_object")
        heading = str(scene.get("heading") or "").strip()
        narration = str(scene.get("narration") or "").strip()
        bullets = scene.get("on_screen_points")
        if not heading or len(heading) > 100 or not narration or len(narration) < 80:
            raise MasterVideoError(f"scene_{index}_heading_or_narration_invalid")
        if not isinstance(bullets, list) or len(bullets) < 2 or len(bullets) > 4:
            raise MasterVideoError(f"scene_{index}_requires_2_to_4_on_screen_points")
        bullet_texts = [str(x).strip() for x in bullets]
        if any(not x or len(x) > 90 for x in bullet_texts):
            raise MasterVideoError(f"scene_{index}_bullet_invalid")
        evidence_ids = scene.get("evidence_ids")
        if (
            not isinstance(evidence_ids, list) or not evidence_ids
            or any(str(value) not in valid_source_ids for value in evidence_ids)
        ):
            raise MasterVideoError(f"scene_{index}_evidence_ids_invalid")
        scores = scene.get("scores")
        if not isinstance(scores, dict):
            raise MasterVideoError(f"scene_{index}_scores_required")
        clean_scores: dict[str, float] = {}
        for key in ("hook", "standalone", "completeness", "clarity"):
            value = _num(scores.get(key))
            if value is None or not 0 <= value <= 1:
                raise MasterVideoError(f"scene_{index}_score_{key}_invalid")
            clean_scores[key] = value
        scene_copy = dict(scene)
        scene_copy.update({
            "heading": heading,
            "narration": narration,
            "on_screen_points": bullet_texts,
            "scores": clean_scores,
            "topic_key": _safe_slug(str(scene.get("topic_key") or heading)).casefold(),
            "evidence_ids": [str(value) for value in evidence_ids],
            "visual_type": str(scene.get("visual_type") or "steps").strip().lower(),
            "hook": str(scene.get("hook") or narration[:160]).strip(),
        })
        validated.append(scene_copy)
    clean = dict(spec)
    clean.update({"title": title, "hook": hook, "sources": sources, "scenes": validated})
    clean["description"] = str(spec.get("description") or "").strip()
    clean["closing_narration"] = str(
        spec.get("closing_narration") or "ممنون که این ویدئو را تماشا کردید. برای بررسی دقیق‌تر، منابع معرفی‌شده را مطالعه کنید."
    ).strip()
    return clean


def _font(path: Path, size: int) -> ImageFont.ImageFont:
    engine = ImageFont.Layout.RAQM if RAQM else ImageFont.Layout.BASIC
    if path.is_file():
        try:
            return ImageFont.truetype(str(path), size=size, layout_engine=engine)
        except OSError:
            pass
    return ImageFont.load_default()


def _rtl(text: str) -> str:
    if RAQM:
        return str(text)
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(str(text)), base_dir="R")
    except Exception:
        return str(text)


def _rtl_kwargs() -> dict:
    return {"direction": "rtl"} if RAQM else {}


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int, max_lines: int = 2) -> list[str]:
    words = str(text or "").split()
    if not words:
        return []
    result: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), _rtl(candidate), font=font, **_rtl_kwargs())
        if not current or bbox[2] - bbox[0] <= width:
            current = candidate
        else:
            result.append(current)
            current = word
            if len(result) >= max_lines:
                current = ""
                break
    if current and len(result) < max_lines:
        result.append(current)
    if len(result) == max_lines and len(" ".join(words)) > len(" ".join(result)):
        last = result[-1]
        suffix = "…"
        while last:
            bbox = draw.textbbox((0, 0), _rtl(last + suffix), font=font, **_rtl_kwargs())
            if bbox[2] - bbox[0] <= width:
                break
            last = last[:-1].rstrip()
        result[-1] = (last + suffix) if last else suffix
    return result


def _draw_right(draw: ImageDraw.ImageDraw, text: str, xy: tuple[int, int], font, fill, *, anchor="ra") -> None:
    draw.text(xy, _rtl(text), font=font, fill=fill, anchor=anchor, align="right", **_rtl_kwargs())


def render_scene_image(
    spec: dict, scene: dict, index: int, total: int, output_path: str | Path,
    *, closing: bool = False,
) -> Path:
    """Create an original 16:9 infographic slide, without third-party imagery."""
    canvas = Image.new("RGB", (WIDTH, HEIGHT), (11, 22, 38))
    draw = ImageDraw.Draw(canvas)
    # Original graphic system: panels, numbered nodes, lines and accent blocks.
    draw.rounded_rectangle((62, 54, WIDTH - 62, HEIGHT - 54), radius=42,
                           fill=(18, 35, 57), outline=(46, 75, 105), width=3)
    draw.rounded_rectangle((1250, 110, 1784, 182), radius=22,
                           fill=(29, 57, 86), outline=(70, 111, 145), width=2)
    _draw_right(draw, "آفِرچین | ویدئوی اختصاصی", (1738, 156),
                _font(FONT_BODY, 30), (221, 236, 248))
    if closing:
        heading = "منابع و مجوزها"
        title = "این ویدئو با محتوای اختصاصی ساخته شده است"
        bullets = [str(x.get("title") or "منبع") for x in spec["sources"][:4]]
        bullets.append(f"گویندگی: {VOICE_ATTRIBUTION}")
        bullets.append("تصاویر و نمودارها: طراحی اختصاصی آفِرچین")
    else:
        heading = str(scene["heading"])
        title = spec["title"] if index == 1 else heading
        bullets = scene["on_screen_points"]

    title_font = _font(FONT_HEADING, 70 if len(title) < 48 else 58)
    body_font = _font(FONT_BODY, 34)
    _draw_right(draw, f"{index:02d} / {total:02d}", (1738, 246),
                _font(FONT_BODY, 28), (122, 176, 208))
    title_lines = _wrap(draw, title, title_font, 1000, 2)
    y = 302
    for line in title_lines:
        _draw_right(draw, line, (1738, y), title_font, (250, 252, 255))
        y += 86

    sub_font = _font(FONT_BODY, 30)
    _draw_right(draw, heading, (1738, max(y + 24, 492)), sub_font, (90, 206, 195))
    y = max(y + 96, 565)
    for bullet_index, bullet in enumerate(bullets[:5], start=1):
        draw.ellipse((1686, y + 3, 1720, y + 37), fill=(242, 170, 72))
        draw.text((1703, y + 20), str(bullet_index), font=_font(FONT_BODY, 20),
                  fill=(13, 26, 42), anchor="mm")
        lines = _wrap(draw, bullet, body_font, 880, 2)
        for line in lines:
            _draw_right(draw, line, (1648, y + 20), body_font, (215, 228, 239))
            y += 52
        y += 24

    # A reusable but original diagram panel; no quantitative values are fabricated.
    draw.rounded_rectangle((178, 285, 1030, 830), radius=36,
                           fill=(23, 47, 72), outline=(56, 95, 126), width=3)
    visual_type = "credits" if closing else scene.get("visual_type", "steps")
    labels = bullets[:4] or ["موضوع", "بررسی", "نتیجه"]
    if visual_type == "compare" and len(labels) >= 2:
        for col, label in enumerate(labels[:2]):
            x1 = 220 + col * 410
            draw.rounded_rectangle((x1, 420, x1 + 350, 680), radius=28,
                                   fill=(34 + col * 8, 73, 101), outline=(102, 160, 180), width=2)
            _draw_right(draw, "مقایسه", (x1 + 310, 480), _font(FONT_BODY, 26), (110, 216, 202))
            _draw_right(draw, label, (x1 + 310, 580), _font(FONT_HEADING, 31), (248, 250, 255))
    elif visual_type == "timeline":
        draw.line((300, 555, 900, 555), fill=(96, 154, 184), width=10)
        for node, label in enumerate(labels[:4]):
            x = 330 + node * 190
            draw.ellipse((x - 24, 531, x + 24, 579), fill=(242, 170, 72))
            _draw_right(draw, label, (x + 80, 650), _font(FONT_BODY, 22), (229, 239, 247))
    else:
        for node, label in enumerate(labels[:4]):
            y_node = 375 + node * 108
            draw.rounded_rectangle((260, y_node, 930, y_node + 78), radius=22,
                                   fill=(31, 65, 94), outline=(74, 120, 151), width=2)
            draw.ellipse((285, y_node + 18, 326, y_node + 59), fill=(90, 206, 195))
            draw.text((305, y_node + 38), str(node + 1), font=_font(FONT_BODY, 23),
                      fill=(10, 28, 44), anchor="mm")
            _draw_right(draw, label, (890, y_node + 50), _font(FONT_BODY, 25),
                        (238, 246, 250))

    draw.line((126, 918, WIDTH - 126, 918), fill=(51, 79, 105), width=2)
    footer = "تصویرسازی و تدوین اختصاصی | محتوای مرجع در توضیحات ویدئو"
    draw.text((WIDTH - 134, 966), _rtl(footer), font=_font(FONT_BODY, 24),
              fill=(134, 167, 193), anchor="ra", **_rtl_kwargs())
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, format="PNG", optimize=True)
    return out


def _wav_duration(path: str | Path) -> float:
    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getnframes() <= 0 or wav.getframerate() <= 0:
                raise MasterVideoError("narration_wav_invalid")
            return wav.getnframes() / float(wav.getframerate())
    except (wave.Error, OSError) as exc:
        raise MasterVideoError(f"narration_wav_unreadable:{Path(path).name}") from exc


def _ffmpeg(path: str | None = None) -> str:
    if path:
        return path
    binary = shutil.which("ffmpeg")
    if not binary:
        raise MasterVideoError("ffmpeg_not_found")
    return binary


def _run(command: list[str], stage: str, timeout: int = 1800) -> None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise MasterVideoError(f"{stage}_timeout") from exc
    if result.returncode:
        tail = " | ".join((result.stderr or "").splitlines()[-8:])[-1400:]
        raise MasterVideoError(f"{stage}_failed:{tail or result.returncode}")


def render_audio_scene(
    image_path: Path, audio_path: Path, output_path: Path,
    *, ffmpeg: str | None = None, still_seconds: float = 0.55,
) -> float:
    """Render one original infographic scene synchronized to its own narration."""
    audio_duration = _wav_duration(audio_path)
    duration = audio_duration + max(0.25, float(still_seconds))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        _ffmpeg(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-loop", "1", "-framerate", str(FPS), "-i", str(image_path),
        "-i", str(audio_path),
        "-vf", f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
               f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p",
        "-map", "0:v:0", "-map", "1:a:0", "-af",
        "aformat=sample_rates=48000:channel_layouts=stereo,apad=pad_dur=0.25",
        "-t", f"{duration:.3f}", "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
        str(output_path),
    ]
    _run(command, "scene_render")
    return duration


def _write_silence(path: Path, duration: float = 3.2, sample_rate: int = 24000) -> None:
    import struct
    frames = int(duration * sample_rate)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(struct.pack("<h", 0) * frames)


def _candidate_segments(scenes: list[dict], timings: list[dict]) -> list[dict]:
    """Build 20–60 second cuts from adjacent, complete scene units."""
    candidates: list[dict] = []
    total_scenes = len(scenes)
    for start_idx in range(total_scenes):
        for end_idx in range(start_idx, min(total_scenes, start_idx + 4)):
            start = timings[start_idx]["start_seconds"]
            end = timings[end_idx]["end_seconds"]
            duration = end - start
            if not 20 <= duration <= 60:
                continue
            group = scenes[start_idx : end_idx + 1]
            score_keys = ("hook", "standalone", "completeness", "clarity")
            scores = {
                key: round(
                    sum(float(item["scores"][key]) for item in group) / len(group), 4
                )
                for key in score_keys
            }
            scores["hook"] = round(float(group[0]["scores"]["hook"]), 4)
            headings = "؛ ".join(item["heading"] for item in group)
            title = headings[:118].rstrip()
            hook = str(group[0]["hook"] or group[0]["narration"][:160])[:240]
            candidates.append({
                "id": f"scene_{start_idx + 1:02d}_{end_idx + 1:02d}",
                "start_seconds": round(start, 3),
                "end_seconds": round(end, 3),
                "title": title,
                "hook": hook,
                "topic_key": group[0]["topic_key"],
                "scores": scores,
            })
    return candidates


def _description(spec: dict) -> str:
    lines = [
        spec["title"], "",
        spec.get("description") or spec["hook"], "",
        "منابع مطالعه و راستی‌آزمایی:",
    ]
    for source in spec["sources"]:
        lines.append(f"- {source['title']}: {source['url']}")
    lines.extend([
        "",
        f"گویندگی فارسی با مدل {VOICE_MODEL} ({VOICE_MODEL_LICENSE}).",
        VOICE_ATTRIBUTION + " — " + VOICE_MODEL_URL,
        "تصویرسازی و نمودارها: تولید اختصاصی این پروژه؛ بدون استفاده از ویدئوی سازندگان دیگر.",
    ])
    return "\n".join(lines) + "\n"


def build_master_from_audio(
    spec: Any,
    narration_files: Sequence[str | Path],
    output_dir: str | Path,
    *,
    ffmpeg: str | None = None,
    max_shorts: int = 5,
    render_short_clips: bool = True,
) -> dict:
    """Build the master, credit card and optionally Shorts using synthesized WAV files."""
    data = validate_script(spec)
    if len(narration_files) != len(data["scenes"]) + 1:
        raise MasterVideoError("one_wav_per_scene_plus_closing_required")
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    frames_dir = output / "frames"
    audio_dir = output / "audio"
    segment_dir = output / "segments"
    for folder in (frames_dir, audio_dir, segment_dir):
        folder.mkdir(parents=True, exist_ok=True)

    scene_videos: list[Path] = []
    timings: list[dict] = []
    current = 0.0
    for index, (scene, narration_file) in enumerate(zip(data["scenes"], narration_files[:-1]), start=1):
        audio_path = Path(narration_file)
        if not audio_path.is_file() or audio_path.stat().st_size <= 44:
            raise MasterVideoError(f"narration_file_missing_or_empty:{index}")
        image_path = frames_dir / f"scene_{index:02d}.png"
        segment_path = segment_dir / f"scene_{index:02d}.mp4"
        render_scene_image(data, scene, index, len(data["scenes"]) + 1, image_path)
        duration = render_audio_scene(image_path, audio_path, segment_path, ffmpeg=ffmpeg)
        timings.append({
            "scene_index": index,
            "start_seconds": round(current, 3),
            "end_seconds": round(current + duration, 3),
            "duration_seconds": round(duration, 3),
        })
        current += duration
        scene_videos.append(segment_path)

    closing_audio = Path(narration_files[-1])
    if not closing_audio.is_file() or closing_audio.stat().st_size <= 44:
        raise MasterVideoError("closing_narration_file_missing_or_empty")
    closing_image = frames_dir / "closing_credits.png"
    closing_segment = segment_dir / "closing_credits.mp4"
    render_scene_image(data, {"heading": "منابع و مجوزها", "on_screen_points": []},
                       len(data["scenes"]) + 1, len(data["scenes"]) + 1,
                       closing_image, closing=True)
    closing_duration = render_audio_scene(closing_image, closing_audio, closing_segment, ffmpeg=ffmpeg)
    scene_videos.append(closing_segment)
    current += closing_duration

    concat_file = output / "concat_list.txt"
    concat_file.write_text(
        "".join(f"file '{path.resolve().as_posix()}'\n" for path in scene_videos),
        encoding="utf-8"
    )
    master_path = output / "master_16x9.mp4"
    _run([
        _ffmpeg(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy", "-movflags", "+faststart", str(master_path)
    ], "master_concat")
    if not master_path.is_file() or master_path.stat().st_size <= 0:
        raise MasterVideoError("master_file_missing_or_empty")

    source_digest = hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    source_id = f"offerchin-original-{_safe_slug(data['title'])}-{source_digest}"
    candidate_rows = _candidate_segments(data["scenes"], timings)
    clip_manifest = {
        "source_id": source_id,
        "source_duration_seconds": round(current, 3),
        "rights": {
            "basis": "owned",
            "commercial_use": True,
            "derivatives_allowed": True,
            "audio_cleared": True,
            "evidence_ref": f"{source_id}:original-script+tiny-ava-CC-BY-4.0+OFL-font",
        },
        "segments": candidate_rows,
    }
    (output / "clip_candidates.json").write_text(
        json.dumps(clip_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )
    (output / "video_description.txt").write_text(_description(data), encoding="utf-8")

    short_report = {"selection": {"selected": 0}, "clips": [], "publish_status": "not_published"}
    if candidate_rows and render_short_clips:
        try:
            short_report = render_manifest(
                master_path, output / "clip_candidates.json", output / "shorts",
                max_clips=max_shorts, min_duration=20, max_duration=60, min_score=0.72
            )
        except Exception as exc:
            # The long-form master is a useful artifact even when the candidate
            # pool is too small; record the issue rather than invalidating the master.
            short_report = {
                "selection": {"selected": 0},
                "clips": [],
                "publish_status": "not_published",
                "shorts_error": f"{type(exc).__name__}:{str(exc)[:300]}",
            }
    elif candidate_rows and not render_short_clips:
        short_report = {
            "selection": {"selected": 0},
            "candidate_count": len(candidate_rows),
            "clips": [],
            "publish_status": "not_published",
            "render_skipped": True,
        }

    report = {
        "source_id": source_id,
        "title": data["title"],
        "master_file": master_path.name,
        "master_duration_seconds": round(current, 3),
        "master_dimensions": {"width": WIDTH, "height": HEIGHT},
        "scene_timings": timings,
        "source_references": data["sources"],
        "voice_model": {
            "id": VOICE_MODEL, "url": VOICE_MODEL_URL,
            "license": VOICE_MODEL_LICENSE, "required_attribution": VOICE_ATTRIBUTION,
        },
        "font_license": FONT_LICENSE,
        "visual_source": "original_project_generated_vector_graphics",
        "shorts": short_report,
        "publish_status": "not_published",
    }
    (output / "master_manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )
    return report


def create_master(
    spec_path: str | Path,
    output_dir: str | Path,
    *,
    voice: str = "parisa",
    speed: float = 1.0,
    cache_dir: str | Path | None = None,
    browser_executable: str | None = None,
    ffmpeg: str | None = None,
    max_shorts: int = 5,
) -> dict:
    try:
        from .tiny_ava_tts import synthesize_segments
    except ImportError:  # direct script execution
        from tiny_ava_tts import synthesize_segments
    spec_file = Path(spec_path)
    try:
        spec = json.loads(spec_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MasterVideoError(f"script_spec_read_failed:{type(exc).__name__}") from exc
    data = validate_script(spec)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    texts = [scene["narration"] for scene in data["scenes"]]
    texts.append(data["closing_narration"])
    results = synthesize_segments(
        texts, output / "audio", voice=voice, speed=speed,
        cache_dir=cache_dir, browser_executable=browser_executable
    )
    narration_files = [output / "audio" / row["file"] for row in results]
    return build_master_from_audio(
        data, narration_files, output, ffmpeg=ffmpeg, max_shorts=max_shorts
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build an original Persian 16:9 master and derivative vertical clips."
    )
    parser.add_argument("--spec", required=True, help="Sourced Persian script JSON")
    parser.add_argument("--output-dir", default="video_artifacts/ai_video_factory")
    parser.add_argument("--voice", choices=("parisa", "mana"), default="parisa")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--cache-dir")
    parser.add_argument("--browser-executable")
    parser.add_argument("--ffmpeg")
    parser.add_argument("--max-shorts", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        report = create_master(
            args.spec, args.output_dir, voice=args.voice, speed=args.speed,
            cache_dir=args.cache_dir, browser_executable=args.browser_executable,
            ffmpeg=args.ffmpeg, max_shorts=args.max_shorts
        )
    except (MasterVideoError, OSError, ValueError, RuntimeError) as exc:
        print(f"AI_VIDEO_MASTER_FAILED reason={exc}", file=sys.stderr)
        return 2
    print(
        f"AI_VIDEO_MASTER_SUMMARY source_id={report['source_id']} "
        f"duration={report['master_duration_seconds']} "
        f"shorts={report['shorts'].get('selection', {}).get('selected', 0)} "
        f"publish_status=not_published"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

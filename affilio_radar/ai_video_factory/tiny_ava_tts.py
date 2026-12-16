#!/usr/bin/env python3
"""Commercially-attributable Persian TTS adapter using the tiny-ava v2 browser demo.

The model and demo assets are downloaded from a pinned upstream commit into a
local cache. No model weights or upstream application code are committed here.
The browser runs headlessly; generated WAVs are saved as local build artifacts.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
import wave
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable, Sequence
from functools import partial

import requests

UPSTREAM_COMMIT = "188fd27c7df8a3672f06ccc172885916256b87e6"
UPSTREAM_RAW = (
    "https://raw.githubusercontent.com/mallah yari/tiny-ava/"
    + UPSTREAM_COMMIT + "/"
).replace("mallah yari", "mallahyari")

# The pinned file sizes catch truncated downloads and accidental HTML error pages.
ASSETS = {
    "index.html": ("demo/index.html", 21084),
    "worker.js": ("demo/worker.js", 18479),
    "assets/tiny-ava-v2.onnx": ("demo/assets/tiny-ava-v2.onnx", 36034045),
    "assets/lexicon_en.tsv": ("demo/assets/lexicon_en.tsv", 3454357),
    "assets/g2p/g2p_encoder.onnx": ("demo/assets/g2p/g2p_encoder.onnx", 3459754),
    "assets/g2p/g2p_decoder.onnx": ("demo/assets/g2p/g2p_decoder.onnx", 5305604),
}
MODEL_ID = "mehdi-hf/tiny-ava"
MODEL_LICENSE = "CC-BY-4.0"
REQUIRED_ATTRIBUTION = "Powered by tiny-ava (Mehdi Allahyari / OncillaAI)"
MODEL_URL = "https://huggingface.co/mehdi-hf/tiny-ava"
VOICES = {"parisa", "mana"}


class TinyAvaError(RuntimeError):
    """Raised when the pinned TTS runtime or browser synthesis fails."""


def cache_directory(cache_dir: str | Path | None = None) -> Path:
    if cache_dir:
        return Path(cache_dir).expanduser().resolve()
    configured = os.getenv("AI_VIDEO_TTS_CACHE", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path.home() / ".cache" / "offerchin-ai-video" / f"tiny-ava-{UPSTREAM_COMMIT}"


def prepare_runtime(
    cache_dir: str | Path | None = None,
    *,
    session: requests.Session | None = None,
    timeout: tuple[int, int] = (20, 600),
) -> Path:
    """Download only the small static demo and licensed ONNX assets, once per cache."""
    root = cache_directory(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    http = session or requests.Session()
    http.headers.setdefault("User-Agent", "OfferChin-AI-Video-Factory/1.0")
    for relative, (upstream_path, expected_size) in ASSETS.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size == expected_size:
            continue
        temporary = target.with_suffix(target.suffix + ".part")
        url = UPSTREAM_RAW + upstream_path
        try:
            with http.get(url, stream=True, timeout=timeout) as response:
                response.raise_for_status()
                content_type = str(response.headers.get("content-type", "")).lower()
                if "text/html" in content_type:
                    raise TinyAvaError(f"upstream_returned_html:{upstream_path}")
                written = 0
                with temporary.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > expected_size:
                            raise TinyAvaError(f"upstream_asset_too_large:{upstream_path}")
                        handle.write(chunk)
            if written != expected_size:
                raise TinyAvaError(
                    f"upstream_asset_size_mismatch:{upstream_path}:{written}:{expected_size}"
                )
            temporary.replace(target)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            if isinstance(exc, TinyAvaError):
                raise
            raise TinyAvaError(
                f"upstream_asset_download_failed:{upstream_path}:{type(exc).__name__}"
            ) from exc
    return root


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getnchannels() < 1 or wav.getframerate() <= 0:
                raise TinyAvaError("tts_wav_metadata_invalid")
            frames, rate = wav.getnframes(), wav.getframerate()
            if frames <= 0:
                raise TinyAvaError("tts_wav_is_empty")
            return frames / float(rate)
    except (wave.Error, OSError) as exc:
        raise TinyAvaError(f"tts_output_is_not_valid_wav:{path.name}") from exc


def _serve_directory(root: Path) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    handler = partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, thread, f"http://{host}:{port}/index.html"


def synthesize_segments(
    texts: Sequence[str] | Iterable[str],
    output_dir: str | Path,
    *,
    voice: str = "parisa",
    speed: float = 1.0,
    cache_dir: str | Path | None = None,
    browser_executable: str | None = None,
    timeout_ms: int = 240000,
) -> list[dict]:
    """Synthesize Persian narration WAVs with one loaded local model/browser session."""
    selected_voice = str(voice or "parisa").strip().lower()
    if selected_voice not in VOICES:
        raise ValueError(f"voice_must_be_one_of:{','.join(sorted(VOICES))}")
    if not 0.7 <= float(speed) <= 1.4:
        raise ValueError("speed_must_be_between_0_7_and_1_4")
    normalized_texts = [str(x or "").strip() for x in texts]
    if not normalized_texts or any(not x for x in normalized_texts):
        raise ValueError("narration_texts_must_be_nonempty")

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise TinyAvaError("playwright_python_package_required") from exc

    root = prepare_runtime(cache_dir)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    server, thread, page_url = _serve_directory(root)
    results: list[dict] = []
    try:
        with sync_playwright() as playwright:
            launch_args = ["--no-sandbox", "--disable-dev-shm-usage", "--autoplay-policy=no-user-gesture-required"]
            launch_kwargs = {"headless": True, "args": launch_args}
            if browser_executable:
                launch_kwargs["executable_path"] = browser_executable
            browser = playwright.chromium.launch(**launch_kwargs)
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            page.set_default_timeout(timeout_ms)
            page.goto(page_url, wait_until="domcontentloaded", timeout=60000)

            # Load the ~46 MB voice + G2P bundle once. All subsequent narration chunks
            # reuse the same initialized ONNX sessions and in-browser asset cache.
            page.locator("#dlmodel").click()
            page.wait_for_function(
                """() => {
                    const go = document.querySelector('#go');
                    const status = document.querySelector('#status');
                    return go && !go.disabled && status &&
                           (status.textContent || '').includes('Ready');
                }""",
                timeout=timeout_ms,
            )
            page.locator(f'.vbtn[data-voice="{selected_voice}"]').click()
            page.locator("#speed").fill(str(float(speed)))

            for index, text in enumerate(normalized_texts, start=1):
                target = output / f"narration_{index:02d}.wav"
                page.locator("#text").fill(text)
                page.locator("#go").click()
                page.wait_for_function(
                    """() => {
                        const go = document.querySelector('#go');
                        const status = document.querySelector('#status');
                        return go && !go.disabled && status &&
                               (status.textContent || '').startsWith('Done in');
                    }""",
                    timeout=timeout_ms,
                )
                with page.expect_download(timeout=60000) as download_info:
                    page.locator("#dl").click()
                download = download_info.value
                download.save_as(str(target))
                duration = _wav_duration(target)
                results.append({
                    "index": index,
                    "file": target.name,
                    "duration_seconds": round(duration, 3),
                    "voice": selected_voice,
                    "model_id": MODEL_ID,
                    "model_license": MODEL_LICENSE,
                    "attribution": REQUIRED_ATTRIBUTION,
                    "model_url": MODEL_URL,
                    "upstream_commit": UPSTREAM_COMMIT,
                })
            context.close()
            browser.close()
    except Exception as exc:
        for path in output.glob("narration_*.wav"):
            if path.stat().st_size == 0:
                path.unlink(missing_ok=True)
        if isinstance(exc, TinyAvaError):
            raise
        raise TinyAvaError(f"browser_tts_failed:{type(exc).__name__}:{str(exc)[:240]}") from exc
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate Persian WAV narration using tiny-ava v2.")
    parser.add_argument("--text-file", action="append", required=True, help="UTF-8 text file; repeat for each scene")
    parser.add_argument("--output-dir", default="video_artifacts/ai_video_factory/audio")
    parser.add_argument("--voice", choices=sorted(VOICES), default="parisa")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--cache-dir")
    parser.add_argument("--browser-executable")
    args = parser.parse_args(argv)
    texts = [Path(p).read_text(encoding="utf-8") for p in args.text_file]
    try:
        rows = synthesize_segments(
            texts, args.output_dir, voice=args.voice, speed=args.speed,
            cache_dir=args.cache_dir, browser_executable=args.browser_executable
        )
    except (TinyAvaError, OSError, ValueError) as exc:
        print(f"AI_VIDEO_TTS_FAILED reason={exc}", file=sys.stderr)
        return 2
    for row in rows:
        print(
            f"AI_VIDEO_TTS_SEGMENT index={row['index']} duration={row['duration_seconds']} "
            f"voice={row['voice']} model={row['model_id']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

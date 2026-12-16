#!/usr/bin/env python3
"""Generate a sourced Persian video script through Gemini's current REST API.

This module does not perform web research by itself. It accepts a curated source
pack containing checked facts and source URLs; every scene must point back to
one or more source IDs. No paid fallback or alternate provider is attempted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

import requests

DEFAULT_MODEL = "gemini-3.5-flash-lite"
API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class ScriptGenerationError(RuntimeError):
    """Raised when source evidence or Gemini-generated JSON is invalid."""


def load_source_pack(path: str | Path) -> dict:
    file_path = Path(path)
    try:
        pack = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ScriptGenerationError(f"source_pack_read_failed:{type(exc).__name__}") from exc
    if not isinstance(pack, dict):
        raise ScriptGenerationError("source_pack_must_be_object")
    for field in ("topic", "purpose", "audience"):
        if not str(pack.get(field) or "").strip():
            raise ScriptGenerationError(f"source_pack_{field}_required")
    sources = pack.get("sources")
    if not isinstance(sources, list) or len(sources) < 2:
        raise ScriptGenerationError("at_least_two_verified_sources_required")
    ids: set[str] = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ScriptGenerationError("source_entry_must_be_object")
        source_id = str(source.get("id") or "").strip()
        title = str(source.get("title") or "").strip()
        url = str(source.get("url") or "").strip()
        facts = source.get("verified_facts")
        if not source_id or source_id in ids or not title or not url.startswith("https://"):
            raise ScriptGenerationError("source_identity_or_url_invalid")
        if not isinstance(facts, list) or not facts or any(not str(x).strip() for x in facts):
            raise ScriptGenerationError(f"source_{source_id}_verified_facts_required")
        ids.add(source_id)
    return pack


def _prompt(pack: dict) -> str:
    evidence = json.dumps(pack, ensure_ascii=False, indent=2)
    return f"""
تو نویسنده و دبیر یک کانال فارسی آموزشی هستی. بر اساس بسته شواهد زیر یک سناریوی
اصیل، دقیق، جذاب و قابل تبدیل به ویدئوی بلند تولید کن.

قواعد قطعی:
- فقط از verified_facts همین بسته استفاده کن. آمار، قیمت، تاریخ، رتبه، مشخصات یا ادعای
  تازه‌ای از خودت نساز. در صورت ابهام، ادعا را حذف یا با قید عدم قطعیت بیان کن.
- متن را با جمله‌بندی مستقل خودت بنویس؛ متن منبع را کپی نکن.
- برای هر scene، evidence_ids را با شناسه منبع/منابع پشتیبان همان بخش پر کن.
- اگر ادعایی پشتوانه ندارد، آن را در narration نیاور.
- فارسی روان و طبیعی بنویس؛ از مقدمه‌های کلیشه‌ای، تکرار، اغراق، وعده قطعی و تیتر زرد دوری کن.
- برای هر scene یک نکته مستقل بساز که بعداً بتوان از آن کلیپ کوتاه جدا کرد.
- ویدئوی مادر باید حدود ۴ تا ۸ دقیقه روایت داشته باشد؛ ۵ تا ۹ scene بساز و narration هر scene را
  به اندازه کافی کامل بنویس. صرفاً چند جمله کوتاه تولید نکن.
- برای هر scene دو تا چهار نکته کوتاه روی تصویر بنویس.
- برای هر scene چهار امتیاز بین ۰ و ۱ بده: hook، standalone، completeness و clarity.
  امتیاز بالا فقط وقتی بده که بخش واقعاً شروع جذاب، پیام مستقل، پایان کامل و بیان روشن داشته باشد.
- JSON معتبر و بدون markdown یا توضیح خارج از JSON برگردان.

ساختار خروجی:
{{
  "title": "عنوان",
  "hook": "قلاب آغازین",
  "description": "توضیح کوتاه",
  "closing_narration": "جمله پایان",
  "scenes": [
    {{
      "heading": "تیتر بخش",
      "hook": "شروع کوتاه همین بخش",
      "topic_key": "موضوع لاتین کوتاه",
      "visual_type": "steps|compare|timeline|checklist|generic",
      "evidence_ids": ["source-id"],
      "narration": "متن کامل و مستقل گویندگی فارسی",
      "on_screen_points": ["نکته اول", "نکته دوم"],
      "scores": {{
        "hook": 0.9,
        "standalone": 0.9,
        "completeness": 0.9,
        "clarity": 0.9
      }}
    }}
  ]
}}

بسته شواهد:
{evidence}
""".strip()


def _extract_text(response: dict) -> str:
    candidates = response.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ScriptGenerationError("gemini_returned_no_candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    texts = [
        str(part.get("text") or "")
        for part in (parts or [])
        if isinstance(part, dict) and str(part.get("text") or "").strip()
    ]
    if not texts:
        raise ScriptGenerationError("gemini_returned_no_text")
    return "\n".join(texts).strip()


def generate_script(
    source_pack: dict,
    *,
    api_key: str | None = None,
    model: str | None = None,
    session: requests.Session | None = None,
    timeout: tuple[int, int] = (20, 180),
) -> dict:
    key = str(api_key or os.getenv("AI_VIDEO_GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise ScriptGenerationError("AI_VIDEO_GEMINI_API_KEY_or_GEMINI_API_KEY_missing")
    selected_model = str(model or os.getenv("AI_VIDEO_GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if not selected_model or "/" in selected_model or ":" in selected_model:
        raise ScriptGenerationError("gemini_model_name_invalid")

    url = f"{API_ROOT}/{selected_model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": _prompt(source_pack)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.35,
            "maxOutputTokens": 10000,
        },
    }
    http = session or requests.Session()
    try:
        response = http.post(
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        if response.status_code >= 400:
            # Never include headers or key values in diagnostics.
            reason = response.text[:500].replace(key, "[REDACTED]")
            raise ScriptGenerationError(
                f"gemini_api_http_{response.status_code}:{reason}"
            )
        body = response.json()
    except requests.RequestException as exc:
        raise ScriptGenerationError(f"gemini_api_request_failed:{type(exc).__name__}") from exc
    except ValueError as exc:
        raise ScriptGenerationError("gemini_api_returned_invalid_json") from exc

    text = _extract_text(body)
    try:
        draft = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ScriptGenerationError("gemini_script_json_invalid") from exc
    if not isinstance(draft, dict):
        raise ScriptGenerationError("generated_script_must_be_object")
    # Keep the original researched sources verbatim; the model cannot invent a
    # replacement bibliography or silently change the cited destination.
    draft["sources"] = source_pack["sources"]
    draft["topic"] = source_pack["topic"]
    draft["target_audience"] = source_pack["audience"]
    if not isinstance(draft.get("scenes"), list):
        raise ScriptGenerationError("generated_scenes_missing")
    try:
        from .master_video import validate_script
    except ImportError:  # direct script execution
        from master_video import validate_script
    return validate_script(draft)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate an evidence-linked Persian video script.")
    parser.add_argument("--source-pack", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model")
    args = parser.parse_args(argv)
    try:
        pack = load_source_pack(args.source_pack)
        result = generate_script(pack, model=args.model)
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (ScriptGenerationError, OSError, ValueError, RuntimeError) as exc:
        print(f"AI_VIDEO_SCRIPT_FAILED reason={exc}", file=sys.stderr)
        return 2
    print(
        f"AI_VIDEO_SCRIPT_READY title={result['title'][:72]} "
        f"scenes={len(result['scenes'])} sources={len(result['sources'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

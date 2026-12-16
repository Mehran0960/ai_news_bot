#!/usr/bin/env python3
"""Build a Persian video source pack from allowlisted RSS metadata and Gemini Search grounding.

RSS supplies discovery metadata only: title, canonical URL, date and category.
Article bodies, images, audio and videos are deliberately ignored. The facts in the
source pack must map to URLs that Gemini actually returned in groundingMetadata.
This command creates private JSON research artifacts; it never publishes content.
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse, urlunparse

import requests

DEFAULT_MODEL = "gemini-3.5-flash-lite"
API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
MAX_FEED_BYTES = 2_500_000
ALLOWED_FEEDS = {
    "digikala_mag": {"url": "https://www.digikala.com/mag/feed/", "host": "www.digikala.com", "prefix": "/mag/"},
    "zoomit": {"url": "https://www.zoomit.ir/feed/", "host": "www.zoomit.ir", "prefix": "/"},
}
PURCHASE_TERMS = (
    "خرید", "راهنمای", "مقایسه", "بررسی", "گوشی", "موبایل", "لپ‌تاپ", "لپ تاپ",
    "هدفون", "تلویزیون", "باتری", "شارژ", "دوربین", "حافظه", "ساعت هوشمند",
    "تبلت", "گجت", "گارانتی", "سازگاری", "قیمت",
)
EXCLUDE_TERMS = ("سیاست", "انتخابات", "جنگ", "فوتبال", "بازیگر", "سلبریتی", "شایعه", "بورس", "ارز", "رمزارز", "پزشکی", "درمان", "دارو", "ورزش")


class SourceScoutError(RuntimeError):
    """Raised when source discovery or grounded evidence fails a required gate."""


def _utc(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            parsed = email.utils.parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _canonical_url(raw_url: str, host: str, prefix: str) -> str | None:
    try:
        parsed = urlparse(str(raw_url or "").strip())
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.hostname != host or not parsed.path.startswith(prefix):
        return None
    return urlunparse(("https", host, parsed.path.rstrip("/") or "/", "", "", ""))


def _xml_text(node: ET.Element | None) -> str:
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _parse_pub_date(item: ET.Element) -> datetime | None:
    for child in list(item):
        if child.tag.rsplit("}", 1)[-1].lower() in {"pubdate", "published", "updated", "date"}:
            value = _utc(_xml_text(child))
            if value:
                return value
    return None


def parse_rss_metadata(
    xml_bytes: bytes, *, source_id: str, max_items: int = 20,
    now: datetime | None = None, max_age_days: int = 45,
) -> list[dict]:
    """Parse only RSS title/link/date/category; ignore description and content/media fields."""
    cfg = ALLOWED_FEEDS.get(source_id)
    if not cfg:
        raise SourceScoutError("rss_source_not_allowlisted")
    if len(xml_bytes) > MAX_FEED_BYTES:
        raise SourceScoutError("rss_feed_too_large")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise SourceScoutError("rss_xml_invalid") from exc
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff = current.astimezone(timezone.utc) - timedelta(days=max_age_days)
    rows, seen = [], set()
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1].lower() not in {"item", "entry"}:
            continue
        title, link, category = "", "", ""
        for child in list(item):
            name = child.tag.rsplit("}", 1)[-1].lower()
            if name == "title" and not title:
                title = _xml_text(child)
            elif name == "link" and not link:
                link = str(child.attrib.get("href") or _xml_text(child)).strip()
            elif name == "category" and not category:
                category = str(child.attrib.get("term") or _xml_text(child)).strip()
            # Description/content:encoded/enclosure/media are never copied to output.
        url = _canonical_url(link, cfg["host"], cfg["prefix"])
        if not title or not url or url in seen:
            continue
        published = _parse_pub_date(item)
        if published and (published < cutoff or published > current.astimezone(timezone.utc) + timedelta(days=1)):
            continue
        lowered = title.casefold()
        if any(term in lowered for term in EXCLUDE_TERMS):
            continue
        relevance = sum(1 for term in PURCHASE_TERMS if term in lowered)
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        rows.append({
            "candidate_id": digest, "feed_source": source_id, "title": title[:240],
            "url": url, "published_at": published.isoformat() if published else None,
            "category": category[:100], "metadata_relevance": relevance,
        })
        seen.add(url)
    rows.sort(key=lambda row: (
        -int(row["metadata_relevance"]),
        -(_utc(row.get("published_at")).timestamp() if row.get("published_at") else 0),
        row["candidate_id"],
    ))
    return rows[:max(1, min(100, int(max_items)))]


def fetch_rss_candidates(
    *, session: requests.Session | None = None, now: datetime | None = None,
    max_age_days: int = 45, max_items_per_feed: int = 20,
    timeout: tuple[int, int] = (15, 45),
) -> tuple[list[dict], list[dict]]:
    http = session or requests.Session()
    http.headers.setdefault("User-Agent", "OfferChin-AI-Video-Research/1.0")
    all_rows, status = [], []
    for source_id, cfg in ALLOWED_FEEDS.items():
        try:
            response = http.get(cfg["url"], timeout=timeout)
            response.raise_for_status()
            rows = parse_rss_metadata(
                response.content, source_id=source_id, max_items=max_items_per_feed,
                now=now, max_age_days=max_age_days
            )
            all_rows.extend(rows)
            status.append({"source": source_id, "status": "ok", "candidate_count": len(rows), "feed_url": cfg["url"]})
        except Exception as exc:
            status.append({"source": source_id, "status": "error", "error_type": type(exc).__name__, "feed_url": cfg["url"]})
    if not all_rows:
        raise SourceScoutError("no_allowed_rss_feed_returned_usable_candidates")
    unique = {}
    for row in all_rows:
        unique.setdefault(row["url"], row)
    candidates = list(unique.values())
    candidates.sort(key=lambda row: (
        -int(row["metadata_relevance"]),
        -(_utc(row.get("published_at")).timestamp() if row.get("published_at") else 0),
    ))
    return candidates, status


def _research_prompt(topic: str, purpose: str, audience: str, candidates: list[dict]) -> str:
    metadata = json.dumps(candidates, ensure_ascii=False, indent=2)
    return f"""
با جست‌وجوی واقعی وب و با استفاده از ابزار Google Search، برای یک ویدئوی آموزشی فارسی
مستقل بستهٔ شواهد تولید کن.
موضوع پیشنهادی: {topic}
هدف: {purpose}
مخاطب: {audience}

نامزدهای RSS زیر فقط metadata هستند؛ متن، تصویر و ویدئوی مقاله‌ها را کپی نکن:
{metadata}

قواعد سخت:
- حتماً ابزار Google Search را واقعاً اجرا کن؛ فقط از حافظهٔ مدل جواب نده.
- برای موضوعات خرید/فناوری، ابتدا منابع رسمی سازندگان/مستندات فنی/نهادهای رسمی و سپس رسانه‌های معتبر را بررسی کن.
- فقط منابعی را در خروجی بنویس که در grounding sources همین پاسخ حضور دارند؛ URL یا عنوان منبع را جعل نکن.
- حداقل ۲ و ترجیحاً ۳ تا ۶ منبع مستقل لازم است. اگر مدرک کافی نیست status برابر insufficient_evidence بده.
- هر fact دقیق، کوتاه، قابل بررسی، دارای منبع پشتیبان و در محدودهٔ موضوع باشد؛ قیمت/موجودی/قانون/نسخه نرم‌افزار/آمار متغیر را فقط با منبع و تاریخ به‌روز درج کن.
- اگر منبع‌ها تعارض دارند، تعارض را توضیح بده و از نتیجه‌گیری قطعی خودداری کن.
- متن مقاله را کپی یا طولانی بازنویسی نکن؛ فقط factهای کوچک و ضروری را برای سناریوی اصیل استخراج کن.
- هیچ ویدئوی شخص ثالث یا موسیقی/تصویر آرشیوی پیشنهاد نکن.
- فقط یک JSON معتبر، بدون markdown و بدون متن خارج از JSON برگردان.

ساختار خروجی:
{{
  "status": "ready|insufficient_evidence",
  "selected_topic": "موضوع مشخص و محدود",
  "purpose": "فایدهٔ دقیق برای مخاطب",
  "audience": "مخاطب",
  "editorial_angle": "زاویهٔ اصیل و متفاوت ویدئو",
  "sources": [
    {{
      "id": "source-1",
      "title": "عنوان دقیق منبع",
      "url": "https://...",
      "publisher": "ناشر",
      "published_at": "ISO-8601 یا null",
      "verified_facts": ["واقعیت قابل بررسی"],
      "limitations": ["محدودیت/قید/شرط"]
    }}
  ],
  "claims": [
    {{"text": "ادعای دقیق برای سناریو", "source_ids": ["source-1"], "confidence": "high|medium"}}
  ],
  "research_notes": ["نکتهٔ عدم قطعیت یا زمینه"]
}}

فقط از منابع واقعی‌ای استفاده کن که ابزار Search در این پاسخ بازیابی کرده است.
""".strip()


def _response_text(payload: dict) -> str:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise SourceScoutError("gemini_research_no_candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    text_parts = [str(x.get("text") or "").strip() for x in (parts or []) if isinstance(x, dict) and str(x.get("text") or "").strip()]
    if not text_parts:
        raise SourceScoutError("gemini_research_no_text")
    return "\n".join(text_parts).strip()


def _extract_grounding_sources(payload: dict) -> tuple[list[dict], list[str]]:
    chunks, queries = [], []
    for candidate in payload.get("candidates", []) or []:
        metadata = candidate.get("groundingMetadata") or candidate.get("grounding_metadata") or {}
        for query in metadata.get("webSearchQueries") or metadata.get("web_search_queries") or []:
            if str(query).strip():
                queries.append(str(query).strip())
        for chunk in metadata.get("groundingChunks") or metadata.get("grounding_chunks") or []:
            web = chunk.get("web") if isinstance(chunk, dict) else None
            if not isinstance(web, dict):
                continue
            url = str(web.get("uri") or web.get("url") or "").strip()
            parsed = urlparse(url)
            if parsed.scheme == "https" and parsed.netloc and not any(row["url"] == url for row in chunks):
                chunks.append({"title": str(web.get("title") or "")[:240], "url": url})
    return chunks, queries


def _validate_research_report(report: Any, grounding_sources: list[dict], *, now: datetime | None = None) -> dict:
    if not isinstance(report, dict):
        raise SourceScoutError("research_output_must_be_object")
    if report.get("status") != "ready":
        raise SourceScoutError("research_report_insufficient_evidence")
    for field in ("selected_topic", "purpose", "audience", "editorial_angle"):
        if not str(report.get(field) or "").strip():
            raise SourceScoutError(f"research_{field}_missing")
    grounded_by_url = {row["url"]: row for row in grounding_sources}
    raw_sources = report.get("sources")
    if not isinstance(raw_sources, list):
        raise SourceScoutError("research_sources_missing")
    clean_sources, source_ids = [], set()
    for source in raw_sources:
        if not isinstance(source, dict):
            continue
        source_id, url = str(source.get("id") or "").strip(), str(source.get("url") or "").strip()
        if not source_id or source_id in source_ids or url not in grounded_by_url:
            continue
        facts = source.get("verified_facts")
        cleaned_facts = [str(x).strip()[:500] for x in facts if str(x).strip()] if isinstance(facts, list) else []
        if not cleaned_facts:
            continue
        pubdate = _utc(source.get("published_at"))
        clean_sources.append({
            "id": source_id, "title": str(source.get("title") or grounded_by_url[url]["title"])[:240],
            "url": url, "publisher": str(source.get("publisher") or "")[:120],
            "published_at": pubdate.isoformat() if pubdate else None,
            "verified_facts": cleaned_facts[:8],
            "limitations": [str(x).strip()[:400] for x in (source.get("limitations") or []) if str(x).strip()][:8],
        })
        source_ids.add(source_id)
    if len(clean_sources) < 2:
        raise SourceScoutError("fewer_than_two_sources_verified_by_grounding_metadata")
    clean_claims = []
    for claim in report.get("claims") or []:
        if not isinstance(claim, dict):
            continue
        refs = [str(x) for x in (claim.get("source_ids") or []) if str(x) in source_ids]
        text_value = str(claim.get("text") or "").strip()
        if text_value and refs:
            clean_claims.append({
                "text": text_value[:600], "source_ids": refs,
                "confidence": "high" if claim.get("confidence") == "high" else "medium",
            })
    if not clean_claims:
        raise SourceScoutError("research_claims_without_grounded_sources")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return {
        "topic": str(report["selected_topic"]).strip()[:240],
        "purpose": str(report["purpose"]).strip()[:500],
        "audience": str(report["audience"]).strip()[:180],
        "editorial_angle": str(report["editorial_angle"]).strip()[:600],
        "sources": clean_sources, "claims": clean_claims,
        "research_notes": [str(x).strip()[:500] for x in (report.get("research_notes") or []) if str(x).strip()][:12],
        "researched_at": current.astimezone(timezone.utc).isoformat(),
        "grounding_sources": grounding_sources,
    }


def research_with_gemini(
    topic: str, purpose: str, audience: str, candidates: list[dict], *,
    api_key: str | None = None, model: str | None = None,
    session: requests.Session | None = None, timeout: tuple[int, int] = (25, 240),
    now: datetime | None = None,
) -> dict:
    key = str(api_key or os.getenv("AI_VIDEO_GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise SourceScoutError("AI_VIDEO_GEMINI_API_KEY_or_GEMINI_API_KEY_missing")
    selected_model = str(model or os.getenv("AI_VIDEO_GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if not selected_model or "/" in selected_model or ":" in selected_model:
        raise SourceScoutError("gemini_model_name_invalid")
    url = f"{API_ROOT}/{selected_model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": _research_prompt(topic, purpose, audience, candidates)}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 10000},
    }
    http = session or requests.Session()
    try:
        response = http.post(
            url, headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload, timeout=timeout,
        )
        if response.status_code >= 400:
            detail = str(response.text or "")[:700].replace(key, "[REDACTED]")
            raise SourceScoutError(f"gemini_research_http_{response.status_code}:{detail}")
        body = response.json()
    except requests.RequestException as exc:
        raise SourceScoutError(f"gemini_research_request_failed:{type(exc).__name__}") from exc
    except ValueError as exc:
        raise SourceScoutError("gemini_research_response_invalid_json") from exc
    grounded_sources, search_queries = _extract_grounding_sources(body)
    if len(grounded_sources) < 2:
        raise SourceScoutError("google_search_grounding_returned_fewer_than_two_sources")
    raw_text = _response_text(body).strip()
    lines = raw_text.splitlines()
    if lines and lines[0].strip().startswith(chr(96) * 3):
        lines = lines[1:]
    if lines and lines[-1].strip() == chr(96) * 3:
        lines = lines[:-1]
    try:
        report = json.loads("\n".join(lines).strip())
    except json.JSONDecodeError as exc:
        raise SourceScoutError("grounded_research_output_not_valid_json") from exc
    clean = _validate_research_report(report, grounded_sources, now=now)
    clean["search_queries"] = search_queries
    clean["model"] = selected_model
    clean["grounding_tool"] = "Google Search grounding via Gemini generateContent"
    return clean


def build_source_pack(
    topic: str, purpose: str, audience: str, *,
    session: requests.Session | None = None, api_key: str | None = None,
    model: str | None = None, max_candidates: int = 12,
) -> tuple[dict, dict]:
    candidates, feed_status = fetch_rss_candidates(session=session)
    selected_candidates = candidates[:max(2, min(30, int(max_candidates)))]
    chosen_topic = str(topic or "").strip()
    if not chosen_topic or chosen_topic.casefold() == "auto":
        chosen_topic = selected_candidates[0]["title"]
    report = research_with_gemini(
        chosen_topic, purpose, audience, selected_candidates,
        api_key=api_key, model=model, session=session
    )
    report["discovery_mode"] = "rss_auto" if str(topic or "").strip().casefold() == "auto" else "user_topic"
    source_pack = {
        "topic": report["topic"], "purpose": report["purpose"],
        "audience": report["audience"], "sources": report["sources"],
        "research_notes": report["research_notes"], "editorial_angle": report["editorial_angle"],
        "claims": report["claims"], "researched_at": report["researched_at"],
        "search_queries": report["search_queries"], "model": report["model"],
        "grounding_tool": report["grounding_tool"],
    }
    report["rss_feed_status"] = feed_status
    report["rss_candidates_checked"] = len(selected_candidates)
    return source_pack, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Discover a topic and build a grounded Persian source pack.")
    parser.add_argument("--topic", default="auto", help="Use auto for highest-ranked recent RSS topic, or pass a specific topic")
    parser.add_argument("--purpose", default="راهنمای کاربردی و مستقل برای تصمیم‌گیری آگاهانه مخاطب")
    parser.add_argument("--audience", default="مخاطب فارسی‌زبان علاقه‌مند به فناوری و خرید")
    parser.add_argument("--output", default="video_artifacts/ai_video_factory/source_pack.json")
    parser.add_argument("--report", default="video_artifacts/ai_video_factory/research_report.json")
    parser.add_argument("--model")
    parser.add_argument("--max-candidates", type=int, default=12)
    args = parser.parse_args(argv)
    try:
        pack, report = build_source_pack(
            args.topic, args.purpose, args.audience,
            model=args.model, max_candidates=args.max_candidates
        )
        output, report_path = Path(args.output), Path(args.report)
        output.parent.mkdir(parents=True, exist_ok=True)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (SourceScoutError, OSError, ValueError) as exc:
        print(f"AI_VIDEO_SOURCE_SCOUT_FAILED reason={exc}", file=sys.stderr)
        return 2
    print(
        f"AI_VIDEO_SOURCE_PACK_READY topic={pack['topic'][:100]} "
        f"sources={len(pack['sources'])} claims={len(pack['claims'])} publish_status=not_published"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

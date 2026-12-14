#!/usr/bin/env python3
"""Guarded, non-blocking post-publication Filo card automation for OfferChin."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import sys
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

from filo_uploader import FILO_ORIGIN, _login
from filo_card_apply_pilot import (
    VAULT,
    PILOT_REPOSITORY,
    _http_json,
    get_oidc_token,
    normalize_metadata,
    read_edit_model,
    put_edit_model,
)

STATE_PATH = ROOT / "state.json"
VALID_STATUSES = {
    "published", "submitted_pending_approval", "submitted_unconfirmed",
    "submit_result_unconfirmed", "public_verified",
}
STOPWORDS = {
    "و", "در", "به", "از", "با", "برای", "این", "آن", "یک", "را", "که", "تا",
    "اما", "یا", "هم", "های", "جدید", "مدل", "حجم", "عدد", "قسمت", "شماره",
    "the", "and", "with", "for", "from", "new", "video",
}
FAMILIES = {
    "food": ["نخود", "عدس", "لپه", "لوبیا", "برنج", "غذا", "خوراک", "آشپزی", "شیرینی", "کیک", "food", "cooking"],
    "beauty": ["مو", "پوست", "عطر", "آرایش", "کرم", "ریمل", "شامپو", "سرم", "زیبایی", "beauty", "makeup"],
    "automotive": ["خودرو", "ماشین", "موتور", "رانندگی", "اتومبیل", "بوگیر", "خوشبوکننده", "car", "auto"],
    "electronics": ["موبایل", "گوشی", "لپتاپ", "کامپیوتر", "هدفون", "شارژر", "تبلت", "electronics", "technology"],
    "home": ["خانه", "آشپزخانه", "ظرف", "مبلمان", "دکور", "نظافت", "خانه‌داری", "home", "kitchen"],
    "books": ["کتاب", "رمان", "نویسنده", "انتشارات", "مطالعه", "book", "novel"],
    "sport": ["ورزش", "تمرین", "فیتنس", "بدنسازی", "عضله", "دویدن", "fitness", "workout", "sport"],
    "animals": ["حیوان", "سگ", "گربه", "پرنده", "ماهی", "جانور", "animal", "pet"],
}

def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    # Normalize Arabic variants without decomposing Persian U+0626 (ئ).
    text = text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    # Strip standalone Arabic vowel marks; keep U+0626 intact.
    text = re.sub(r"[\u064B-\u0653\u0655-\u065F\u0670]", "", text)
    return re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).strip()

def tokens(value: Any) -> set[str]:
    return {token for token in normalize_text(value).split()
            if len(token) > 2 and token not in STOPWORDS}

def family_for(value: Any) -> set[str]:
    text = normalize_text(value)
    return {family for family, terms in FAMILIES.items()
            if any(normalize_text(term) in text for term in terms)}

def relevance(target_title: Any, candidate_title: Any) -> dict[str, Any]:
    target = tokens(target_title)
    candidate = tokens(candidate_title)
    shared = target & candidate
    union = len(target | candidate) or 1
    same_family = bool(family_for(target_title) & family_for(candidate_title))
    jaccard = len(shared) / union
    acceptable = (same_family and (len(shared) >= 1 or len(family_for(target_title)) == 1)) or (
        len(shared) >= 2 and jaccard >= 0.18
    )
    return {
        "acceptable": acceptable,
        "score": len(shared) * 2 + (4 if same_family else 0) + jaccard,
        "shared": len(shared),
        "same_family": same_family,
    }

def extract_code(value: Any) -> str:
    match = re.search(r"/(?:v|video)/([A-Za-z0-9_-]{5,40})", str(value or ""))
    return match.group(1) if match else ""

def parse_timestamp(value: Any) -> float:
    if not value:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0

def select_target_window(
    records: list[dict[str, Any]],
    run_number: int = 1,
    hot_limit: int = 24,
    chunk_size: int = 96,
) -> list[dict[str, Any]]:
    hot = records[:hot_limit]
    older = records[hot_limit:]
    if not older:
        return hot
    chunk_count = (len(older) + chunk_size - 1) // chunk_size
    bucket = (max(1, int(run_number)) - 1) % chunk_count
    start = bucket * chunk_size
    return [*hot, *older[start:start + chunk_size]]

def load_project_records(path: Path = STATE_PATH) -> list[dict[str, Any]]:
    """Load project-owned product and confirmed editorial Filo video receipts."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []

    records: list[dict[str, Any]] = []
    published = state.get("published") if isinstance(state, dict) else {}
    if isinstance(published, dict):
        for record in published.values():
            if not isinstance(record, dict):
                continue
            status = str(record.get("filo_upload_status") or "").strip()
            code = str(record.get("filo_video_code") or extract_code(record.get("filo_video_url"))).strip()
            if status not in VALID_STATUSES or not re.fullmatch(r"[A-Za-z0-9_-]{5,40}", code):
                continue
            records.append({
                "code": code,
                "title": str(record.get("title") or ""),
                "at": parse_timestamp(record.get("filo_submitted_at") or record.get("filo_uploaded_at")),
                "source": "product",
            })

    # Editorial Filo delivery receipts are stored separately from product offers.
    # Only a "sent" receipt means the uploader verified a public Filo result.
    # manual_review, pending, retry, and unknown outcomes are never edit targets.
    editorial_history = state.get("editorial_delivery_history") if isinstance(state, dict) else []
    if isinstance(editorial_history, list):
        for event in editorial_history:
            if not isinstance(event, dict):
                continue
            destinations = event.get("destinations")
            filo_receipt = destinations.get("filo") if isinstance(destinations, dict) else None
            if not isinstance(filo_receipt, dict) or str(filo_receipt.get("status") or "").strip() != "sent":
                continue
            code = str(
                filo_receipt.get("message_id") or extract_code(filo_receipt.get("url"))
            ).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{5,40}", code):
                continue
            records.append({
                "code": code,
                "title": str(event.get("title") or ""),
                "at": parse_timestamp(event.get("published_at")),
                "source": "editorial",
            })

    records.sort(key=lambda item: item["at"], reverse=True)
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in records:
        if item["code"] in seen:
            continue
        seen.add(item["code"])
        result.append(item)
    return result


def load_targets(path: Path = STATE_PATH) -> list[dict[str, Any]]:
    records = load_project_records(path)
    try:
        run_number = int(os.environ.get("GITHUB_RUN_NUMBER", "1"))
    except ValueError:
        run_number = 1
    return select_target_window(records, run_number)

def choose_card_times(duration: Any) -> dict[str, int | None] | None:
    try:
        seconds = int(float(duration))
    except (TypeError, ValueError, OverflowError):
        return None
    # Filo rejects cards placed too close to the end of short videos.
    # Keep a conservative 10-second tail; skip videos too short for that margin.
    if seconds < 15:
        return None
    latest = seconds - 10
    follow = max(5, min(30, int(seconds * 0.25), latest))
    related = min(90, latest, max(follow + 2, int(seconds * 0.65)))
    return {"follow": follow, "video": related if related > follow else None}

def to_start_time(seconds: int) -> list[int]:
    value = max(0, int(seconds))
    return [value // 3600, (value % 3600) // 60, value % 60]

def free_position(cards: list[dict], preferred: int) -> int:
    occupied = {
        int(card.get("position")) for card in cards
        if isinstance(card, dict) and str(card.get("position", "")).lstrip("-").isdigit()
    }
    if preferred not in occupied:
        return preferred
    return next((position for position in range(5) if position not in occupied), -1)

def _public_video_rows(page, project_codes: set[str]) -> list[dict]:
    rows: list[dict] = []
    for page_number in range(1, 7):
        result = page.evaluate(
            """async ({pageNumber}) => {
              const response = await fetch('/api/v1/my/videos', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
                body: JSON.stringify({status: 1, page: pageNumber, rowCount: 24, title: ''})
              });
              return {status: response.status, body: await response.json()};
            }""",
            {"pageNumber": page_number},
        )
        if result.get("status") != 200:
            raise RuntimeError("filo_my_videos_http_" + str(result.get("status")))
        items = (result.get("body") or {}).get("items") or []
        if not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            code = str(item.get("video_code") or item.get("videoCode") or "")
            if code in project_codes and int(item.get("status_id") or 0) == 1:
                rows.append(item)
        if len(items) < 24:
            break
    seen: set[str] = set()
    unique = []
    for item in rows:
        code = str(item.get("video_code") or item.get("videoCode") or "")
        if code and code not in seen:
            seen.add(code)
            unique.append(item)
    return unique

def _has_follow(cards: list[dict]) -> bool:
    return any(isinstance(card, dict) and card.get("type") == "f" for card in cards)

def _has_video(cards: list[dict]) -> bool:
    return any(isinstance(card, dict) and card.get("type") == "v" for card in cards)

def _find_candidate(target: dict, rows: list[dict], project_codes: set[str]) -> tuple[dict | None, dict | None]:
    """Choose a public OfferChin video; topic match is preferred, not mandatory.

    Both target and recommendation must belong to this project's own Filo
    publication receipts. Relevance only ranks eligible project videos, so a
    topic mismatch never expands the pool to unrelated projects or account videos.
    """
    target_code = str(target.get("video_code") or target.get("videoCode") or "")
    ranked = []
    for index, item in enumerate(rows):
        code = str(item.get("video_code") or item.get("videoCode") or "")
        if not code or code == target_code or code not in project_codes or int(item.get("status_id") or 0) != 1:
            continue
        if target.get("user_id") is not None and item.get("user_id") is not None:
            if str(target["user_id"]) != str(item["user_id"]):
                continue
        if not item.get("id") or not item.get("title") or not item.get("image_path") or not item.get("duration"):
            continue
        match = relevance(target.get("title"), item.get("title"))
        # Keep relevant videos first. If none match, fall back to the first
        # complete, public video from OfferChin rather than returning no card.
        ranked.append((bool(match["acceptable"]), float(match["score"]), -index, item, match))
    ranked.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    if not ranked:
        return None, None
    return ranked[0][3], ranked[0][4]

def _vault_backup(token: str, video_code: str, transaction_id: str, snapshot: dict) -> None:
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    status, _ = _http_json(
        VAULT + "/v1/backups", method="POST", headers=headers,
        payload={
            "repository": PILOT_REPOSITORY,
            "videoCode": video_code,
            "transactionId": transaction_id,
            "snapshot": snapshot,
        },
    )
    if status != 201:
        raise RuntimeError("vault_backup_create_failed")
    query = urlencode({"repository": PILOT_REPOSITORY, "videoCode": video_code})
    read_status, read_body = _http_json(
        VAULT + "/v1/backups/" + transaction_id + "?" + query,
        headers={"Authorization": "Bearer " + token},
    )
    if read_status != 200 or read_body.get("snapshot") != snapshot:
        raise RuntimeError("vault_backup_round_trip_mismatch")

def _verify_video_card(cards: list[dict], expected: dict) -> None:
    related_code = str(expected["data"].get("video_code") or "")
    matches = [
        card for card in cards if isinstance(card, dict) and card.get("type") == "v"
        and isinstance(card.get("data"), dict)
        and str(card["data"].get("video_code") or "") == related_code
    ]
    if len(matches) != 1:
        raise AssertionError("saved_video_card_missing_or_duplicate")
    actual = matches[0]
    if actual.get("startTime") != expected.get("startTime"):
        raise AssertionError("saved_video_card_time_mismatch")
    if int(actual.get("position", -1)) != int(expected.get("position", -2)):
        raise AssertionError("saved_video_card_position_mismatch")
    for field in ("title", "duration", "image_path"):
        if str(actual["data"].get(field) or "") != str(expected["data"].get(field) or ""):
            raise AssertionError("saved_video_card_" + field + "_mismatch")

def _apply_one(page, target_code: str, project_rows: list[dict], project_codes: set[str]) -> dict:
    edit_page = page.goto(FILO_ORIGIN + "/video/edit?c=" + target_code,
                          wait_until="domcontentloaded", timeout=30_000)
    if edit_page is None or edit_page.status >= 400:
        return {"result": "target_edit_page_unavailable"}
    title_field = page.locator("input[name='title']")
    title_field.wait_for(state="visible", timeout=20_000)
    body, snapshot = read_edit_model(page, target_code)
    video = body.get("video") or {}
    actual_code = str(video.get("video_code") or video.get("videoCode") or "")
    if actual_code != target_code:
        raise RuntimeError("filo_edit_video_identity_mismatch")
    if body.get("isLockEdit") is True or int(video.get("status_id") or 0) != 1:
        return {"result": "target_not_public_or_locked"}
    if not str(video.get("title") or "").strip() or int(video.get("duration") or 0) < 10:
        return {"result": "target_title_or_duration_invalid"}
    if title_field.input_value().strip() != str(video.get("title") or "").strip():
        raise RuntimeError("filo_edit_form_title_mismatch")
    cards = snapshot.get("cards") if isinstance(snapshot.get("cards"), list) else []
    if len(cards) > 5:
        raise RuntimeError("existing_card_count_invalid")
    needs_follow = not _has_follow(cards)
    needs_video = not _has_video(cards)
    if not needs_follow and not needs_video:
        return {"result": "already_complete"}
    times = choose_card_times(video.get("duration"))
    if not times:
        return {"result": "target_too_short"}
    candidate, match = (None, None)
    if needs_video and times["video"] is not None:
        candidate, match = _find_candidate(video, project_rows, project_codes)
    additions = []
    remaining = 5 - len(cards)
    if needs_follow and remaining > 0:
        position = free_position(cards + additions, 1)
        if position >= 0:
            additions.append({
                "type": "f",
                "startTime": to_start_time(times["follow"]),
                "data": "",
                "position": position,
            })
            remaining -= 1
    video_card = None
    if needs_video and candidate and remaining > 0 and times["video"] is not None:
        position = free_position(cards + additions, 0)
        if position >= 0:
            video_card = {
                "type": "v",
                "startTime": to_start_time(times["video"]),
                "data": dict(candidate),
                "position": position,
            }
            additions.append(video_card)
    if not additions:
        return {"result": "no_safe_card_change"}

    token = get_oidc_token()
    run_id = os.environ.get("GITHUB_RUN_ID", "manual")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    transaction_id = f"offerchin-auto-{run_id}-{attempt}-{target_code}"
    _vault_backup(token, target_code, transaction_id, snapshot)
    updated = {**snapshot, "cards": [*cards, *additions], "jost_save_cards": True}
    try:
        page._filo_card_write_guard["enabled"] = True
        put_edit_model(page, updated)
        verified_body, verified = read_edit_model(page, target_code)
        if normalize_metadata(verified) != normalize_metadata(snapshot):
            raise AssertionError("metadata_changed")
        if len(verified["cards"]) != len(updated["cards"]):
            raise AssertionError("card_count_mismatch")
        if verified["cards"][:len(cards)] != cards:
            raise AssertionError("preexisting_cards_changed")
        if any(card.get("type") == "f" for card in additions):
            if not _has_follow(verified["cards"]):
                raise AssertionError("saved_follow_card_missing")
        if video_card:
            _verify_video_card(verified["cards"], video_card)
        return {
            "result": "saved_and_verified",
            "video_code": target_code,
            "video_title": str(video.get("title") or "")[:160],
            "cards_added": [
                {"type": card["type"], "start_time": card["startTime"], "position": card["position"],
                 "related_video_code": card["data"].get("video_code") if card["type"] == "v" else None}
                for card in additions
            ],
            "related_video_title": str(candidate.get("title") or "")[:160] if candidate else "",
            "relevance": {
                "score": round(float(match["score"]), 3),
                "shared_terms": int(match["shared"]),
                "same_topic_family": bool(match["same_family"]),
                "topic_match_acceptable": bool(match["acceptable"]),
            } if match else None,
            "transaction_id": transaction_id,
            "card_count": len(verified["cards"]),
            "encrypted_backup_retained": True,
            "metadata_preserved": True,
        }
    except Exception as verification_error:
        try:
            page._filo_card_write_guard["enabled"] = True
            put_edit_model(page, {**snapshot, "jost_save_cards": True})
            _, restored = read_edit_model(page, target_code)
            if restored["cards"] != cards or normalize_metadata(restored) != normalize_metadata(snapshot):
                raise RuntimeError("rollback_verification_mismatch")
            raise RuntimeError(
                "verification_failed_but_original_model_restored:"
                + type(verification_error).__name__ + "; backup=" + transaction_id
            )
        except Exception as rollback_error:
            if str(rollback_error).startswith("verification_failed_but_original_model_restored:"):
                raise
            raise RuntimeError("CRITICAL_ROLLBACK_FAILED:" + str(rollback_error)[:140] + "; backup=" + transaction_id)

def main() -> None:
    if os.environ.get("GITHUB_REPOSITORY") != PILOT_REPOSITORY:
        raise RuntimeError("repository_not_allowlisted")
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("auto_cards_must_run_on_main")
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise RuntimeError("filo_credentials_missing")
    targets = load_targets()
    if not targets:
        print(json.dumps({"result": "no_project_publications_in_state", "repository": PILOT_REPOSITORY}))
        return
    project_codes = {item["code"] for item in targets}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="fa-IR", viewport={"width": 1365, "height": 1000})
        page = context.new_page()
        page.set_default_timeout(15_000)
        try:
            _login(page, username, password)
            page._filo_card_write_guard = {"enabled": False, "count": 0}
            def guard_api(route):
                request = route.request
                method = request.method.upper()
                path = __import__("urllib.parse", fromlist=["urlparse"]).urlparse(request.url).path
                read_post = method == "POST" and path in {
                    "/api/v1/video/edit", "/api/v1/playlist/get-my-list", "/api/v1/my/videos"
                }
                if method in {"GET", "HEAD", "OPTIONS"} or read_post:
                    route.continue_()
                elif method == "PUT" and path == "/api/v1/video/edit" and page._filo_card_write_guard["enabled"] and page._filo_card_write_guard["count"] < 2:
                    page._filo_card_write_guard["count"] += 1
                    route.continue_()
                else:
                    route.abort()
            page.route("**/api/**", guard_api)
            project_rows = _public_video_rows(page, project_codes)
            for target in targets:
                try:
                    result = _apply_one(page, target["code"], project_rows, project_codes)
                    if result.get("result") == "saved_and_verified":
                        print(json.dumps({"repository": PILOT_REPOSITORY, **result}, ensure_ascii=False))
                        return
                except Exception as exc:
                    message = str(exc)
                    if message.startswith("CRITICAL_ROLLBACK_FAILED:") or message.startswith("verification_failed_but_original_model_restored:"):
                        raise
                    print(json.dumps({
                        "target_code": target["code"],
                        "result": "target_skipped",
                        "reason": message[:100],
                    }, ensure_ascii=False))
            print(json.dumps({
                "result": "no_eligible_target",
                "repository": PILOT_REPOSITORY,
                "inspected_targets": len(targets),
            }))
        finally:
            context.close()
            browser.close()

if __name__ == "__main__":
    main()

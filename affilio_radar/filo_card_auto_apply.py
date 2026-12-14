#!/usr/bin/env python3
"""Guarded post-publication Filo cards for OfferChin."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
from filo_uploader import FILO_ORIGIN, _login  # noqa: E402
from filo_card_apply_pilot import build_form_model, normalize_metadata  # noqa: E402

REPOSITORY = "Mehran0960/ai_news_bot"
VAULT = "https://filo-card-rollback-vault.m-hoseyni-6966.workers.dev"
STATE_PATH = ROOT / "state.json"
CARD_STATE_PATH = ROOT / "filo_card_automation_state.json"
CUTOFF = datetime.fromisoformat("2026-12-14T00:00:00+00:00")
DEFER_SECONDS = 6 * 60 * 60
MAX_TARGET_CHECKS = 12
VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9]{6,16}$")
STOP_WORDS = {
    "برای", "این", "آن", "یک", "از", "با", "در", "به", "تا", "و", "یا", "که", "را",
    "می", "شود", "شد", "است", "های", "تر", "the", "and", "for", "with", "from",
    "this", "that", "your", "you", "are", "how", "what", "video", "clip", "model",
}


def parse_dt(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def read_json(path: Path, fallback: dict) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else fallback
    except Exception:
        return fallback


def read_card_state() -> dict:
    state = read_json(CARD_STATE_PATH, {})
    if not isinstance(state.get("processed"), dict):
        state["processed"] = {}
    if not isinstance(state.get("deferred"), dict):
        state["deferred"] = {}
    state["schema_version"] = 1
    return state


def collect_due_targets(project_state: dict, card_state: dict, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    published = project_state.get("published") or {}
    if not isinstance(published, dict):
        return []
    targets = []
    for product_id, record in published.items():
        if not isinstance(record, dict):
            continue
        code = str(record.get("filo_video_code") or "").strip()
        if not VIDEO_CODE_RE.fullmatch(code):
            continue
        status = str(record.get("filo_upload_status") or "")
        if status not in {
            "published", "public_verified", "submitted_pending_approval",
            "submitted_unconfirmed", "upload_result_unknown",
        }:
            continue
        submitted_at = parse_dt(record.get("filo_submitted_at") or record.get("filo_upload_started_at"))
        if submitted_at is None or submitted_at < CUTOFF or submitted_at > now:
            continue
        if code in card_state["processed"]:
            continue
        deferred = card_state["deferred"].get(code) or {}
        checked_at = parse_dt(deferred.get("checked_at"))
        if checked_at and (now - checked_at).total_seconds() < DEFER_SECONDS:
            continue
        targets.append({
            "video_code": code,
            "product_id": str(product_id),
            "submitted_at": submitted_at,
            "title": str(record.get("title") or "")[:180],
        })
    targets.sort(key=lambda item: (item["submitted_at"], item["video_code"]))
    return targets[:MAX_TARGET_CHECKS]


def tokens(value: object) -> set[str]:
    normalized = str(value or "").lower().replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    words = re.findall(r"[a-z0-9\u0600-\u06ff]{3,}", normalized)
    return {word for word in words if word not in STOP_WORDS}


def select_related_video(target: dict, items: list[dict]) -> dict | None:
    target_tokens = tokens(target.get("title"))
    target_category = str(target.get("category_id") or target.get("categoryId") or "").strip()
    target_user = str(target.get("user_id") or "").strip()
    scored = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or int(item.get("status_id") or 0) != 1:
            continue
        code = str(item.get("video_code") or item.get("videoCode") or "").strip()
        if not VIDEO_CODE_RE.fullmatch(code) or code == str(target.get("video_code") or ""):
            continue
        if int(item.get("duration") or 0) < 8:
            continue
        if target_user and item.get("user_id") is not None and target_user != str(item.get("user_id")):
            continue
        overlap = target_tokens.intersection(tokens(item.get("title")))
        category = str(item.get("category_id") or item.get("categoryId") or "").strip()
        same_category = bool(target_category and category and target_category == category)
        if len(overlap) < 2 and not (same_category and len(overlap) >= 1):
            continue
        scored.append((len(overlap) + int(same_category), len(overlap), item))
    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    if not scored:
        return None
    if len(scored) > 1 and scored[0][:2] == scored[1][:2]:
        return None
    return scored[0][2]


def to_start_time(seconds: int) -> list[int]:
    value = max(0, int(seconds))
    return [value // 3600, (value % 3600) // 60, value % 60]


def build_auto_cards(snapshot: dict, target: dict, related: dict | None) -> list[dict]:
    cards = snapshot.get("cards") if isinstance(snapshot.get("cards"), list) else []
    if len(cards) > 5:
        raise ValueError("existing_card_count_invalid")
    duration = int(target.get("duration") or 0)
    if duration < 12:
        return []
    additions = []
    follow_time = max(5, min(duration - 5, int(duration * 0.76)))
    has_follow = any(isinstance(card, dict) and card.get("type") == "f" for card in cards)
    has_video = any(isinstance(card, dict) and card.get("type") == "v" for card in cards)
    if not has_follow:
        additions.append({"type": "f", "startTime": to_start_time(follow_time), "data": "", "position": 1})
    if related and not has_video and duration >= 24 and len(cards) + len(additions) < 5:
        video_time = max(5, int(duration * 0.42))
        if follow_time - video_time >= 5 and video_time < duration - 5:
            additions.insert(0, {
                "type": "v", "startTime": to_start_time(video_time),
                "data": deepcopy(related), "position": 0,
            })
    return additions[:max(0, 5 - len(cards))]


def assert_persisted_auto_cards(actual: list[dict], expected: list[dict]) -> None:
    for card in expected:
        code = str((card.get("data") or {}).get("video_code") or "") if card.get("type") == "v" else ""
        matches = [
            item for item in actual if isinstance(item, dict)
            and item.get("type") == card.get("type")
            and item.get("startTime") == card.get("startTime")
            and int(item.get("position", -1)) == int(card.get("position", -2))
            and (card.get("type") != "v" or str((item.get("data") or {}).get("video_code") or "") == code)
        ]
        if len(matches) != 1:
            raise AssertionError("auto_card_missing_or_duplicate")
        if card.get("type") == "v":
            data = matches[0].get("data") or {}
            expected_data = card.get("data") or {}
            for key in ("title", "duration", "image_path"):
                if str(data.get(key) or "") != str(expected_data.get(key) or ""):
                    raise AssertionError("auto_video_card_" + key + "_mismatch")
        elif matches[0].get("data") != "":
            raise AssertionError("auto_follow_card_data_mismatch")


def has_due_candidates() -> bool:
    return bool(collect_due_targets(read_json(STATE_PATH, {}), read_card_state()))


def write_card_state(state: dict) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    CARD_STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def http_json(url: str, method: str = "GET", headers: dict | None = None, payload: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request_headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    request_headers.update(headers or {})
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=25) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {}
        worker_error = body.get("error") if isinstance(body, dict) else None
        if isinstance(worker_error, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", worker_error):
            raise RuntimeError(f"http_{exc.code}_{worker_error}") from None
        raise RuntimeError(f"http_{exc.code}") from None
    except (URLError, TimeoutError):
        raise RuntimeError("network_request_failed") from None


def get_oidc_token() -> str:
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not request_url or not request_token:
        raise RuntimeError("github_oidc_environment_missing")
    parsed = urllib.parse.urlsplit(request_url)
    query = [(key, value) for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True) if key != "audience"]
    query.append(("audience", "filo-card-rollback-vault"))
    url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment))
    status, body = http_json(url, headers={"Authorization": "bearer " + request_token})
    if status != 200 or not body.get("value"):
        raise RuntimeError("github_oidc_token_missing")
    return str(body["value"])


def vault_backup(token: str, video_code: str, transaction_id: str, snapshot: dict) -> None:
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    status, _ = http_json(
        VAULT + "/v1/backups", method="POST", headers=headers,
        payload={
            "repository": REPOSITORY,
            "videoCode": video_code,
            "transactionId": transaction_id,
            "snapshot": snapshot,
        },
    )
    if status != 201:
        raise RuntimeError("vault_backup_create_failed")
    query = urllib.parse.urlencode({"repository": REPOSITORY, "videoCode": video_code})
    read_status, read_body = http_json(
        VAULT + "/v1/backups/" + transaction_id + "?" + query,
        headers={"Authorization": "Bearer " + token},
    )
    if read_status != 200 or read_body.get("snapshot") != snapshot:
        raise RuntimeError("vault_backup_round_trip_mismatch")


def read_edit_model(page, video_code: str) -> tuple[dict, dict]:
    result = page.evaluate(
        """async ({code}) => {
          const response = await fetch('/api/v1/video/edit', {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
            body: JSON.stringify({c: code, id: ''})
          });
          return {status: response.status, body: await response.json()};
        }""",
        {"code": video_code},
    )
    if result.get("status") != 200:
        raise RuntimeError("filo_edit_read_http_" + str(result.get("status")))
    body = result.get("body") or {}
    video = body.get("video")
    actual_code = str((video or {}).get("video_code") or (video or {}).get("videoCode") or "")
    if actual_code != video_code:
        raise RuntimeError("filo_edit_video_identity_mismatch")
    return body, build_form_model(video, body.get("isRepublish"))


def read_my_videos(page) -> list[dict]:
    result = page.evaluate(
        """async () => {
          const response = await fetch('/api/v1/my/videos', {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
            body: JSON.stringify({status: 1, page: 1, rowCount: 50, title: ''})
          });
          return {status: response.status, body: await response.json()};
        }"""
    )
    if result.get("status") != 200:
        raise RuntimeError("filo_my_videos_http_" + str(result.get("status")))
    body = result.get("body") or {}
    return body.get("items") if isinstance(body.get("items"), list) else []


def put_edit_model(page, payload: dict) -> None:
    result = page.evaluate(
        """async ({payload}) => {
          const response = await fetch('/api/v1/video/edit', {
            method: 'PUT',
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
            body: JSON.stringify(payload)
          });
          return {status: response.status, body: await response.json()};
        }""",
        {"payload": payload},
    )
    body = result.get("body") or {}
    if result.get("status") != 200 or body.get("s") not in (True, 1):
        raise RuntimeError("filo_edit_write_rejected")


def run_auto_apply() -> None:
    if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
        raise RuntimeError("repository_not_allowlisted")
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("transaction_must_run_on_main")
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise RuntimeError("filo_credentials_missing")

    project_state = read_json(STATE_PATH, {})
    card_state = read_card_state()
    targets = collect_due_targets(project_state, card_state)
    if not targets:
        print(json.dumps({"result": "no_due_candidate", "repository": REPOSITORY}))
        return

    deferred_count = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="fa-IR", viewport={"width": 1365, "height": 1000})
        page = context.new_page()
        page.set_default_timeout(15_000)
        try:
            _login(page, username, password)
            write_guard = {"enabled": False, "count": 0}

            def guard_api(route):
                request = route.request
                method = request.method.upper()
                request_path = urllib.parse.urlparse(request.url).path
                read_post = method == "POST" and request_path in {
                    "/api/v1/video/edit", "/api/v1/playlist/get-my-list", "/api/v1/my/videos"
                }
                if method in {"GET", "HEAD", "OPTIONS"} or read_post:
                    route.continue_()
                elif method == "PUT" and request_path == "/api/v1/video/edit" and write_guard["enabled"] and write_guard["count"] < 2:
                    write_guard["count"] += 1
                    route.continue_()
                else:
                    route.abort()

            page.route("**/api/**", guard_api)
            for target in targets:
                code = target["video_code"]
                try:
                    edit_page = page.goto(
                        FILO_ORIGIN + "/video/edit?c=" + urllib.parse.quote(code),
                        wait_until="domcontentloaded",
                        timeout=30_000,
                    )
                    if edit_page is None or edit_page.status >= 400:
                        raise RuntimeError("filo_edit_page_unavailable")
                    title_field = page.locator("input[name='title']")
                    title_field.wait_for(state="visible", timeout=20_000)
                    body, snapshot = read_edit_model(page, code)
                    video = body["video"]
                    if body.get("isLockEdit") is True or int(video.get("status_id") or 0) != 1:
                        card_state["deferred"][code] = {
                            "checked_at": datetime.now(timezone.utc).isoformat(),
                            "reason": "edit_locked" if body.get("isLockEdit") is True else "not_public",
                        }
                        deferred_count += 1
                        continue
                    if not str(video.get("title") or "").strip():
                        raise RuntimeError("filo_video_title_missing")
                    if title_field.input_value().strip() != str(video.get("title") or "").strip():
                        raise RuntimeError("filo_edit_form_title_mismatch")
                    if len(snapshot.get("cards") or []) > 5:
                        raise RuntimeError("existing_card_count_invalid")

                    related_video = select_related_video(video, read_my_videos(page))
                    additions = build_auto_cards(snapshot, video, related_video)
                    if not additions:
                        current_cards = snapshot.get("cards") or []
                        has_follow = any(isinstance(card, dict) and card.get("type") == "f" for card in current_cards)
                        has_video = any(isinstance(card, dict) and card.get("type") == "v" for card in current_cards)
                        if has_follow and not has_video and related_video is None and int(video.get("duration") or 0) >= 24 and len(current_cards) < 5:
                            card_state["deferred"][code] = {
                                "checked_at": datetime.now(timezone.utc).isoformat(),
                                "reason": "no_relevant_public_related_video_yet",
                            }
                            deferred_count += 1
                            continue
                        card_state["processed"][code] = {
                            "status": "no_change_needed",
                            "processed_at": datetime.now(timezone.utc).isoformat(),
                            "product_id": target["product_id"],
                            "reason": "card_limit_or_all_available_cards_already_present",
                        }
                        card_state["deferred"].pop(code, None)
                        write_card_state(card_state)
                        print(json.dumps({
                            "result": "no_change_needed", "repository": REPOSITORY,
                            "videoCode": code, "cardCount": len(current_cards),
                        }))
                        return

                    token = get_oidc_token()
                    transaction_id = "offerchin-auto-" + str(os.environ["GITHUB_RUN_ID"]) + "-" + str(os.environ["GITHUB_RUN_ATTEMPT"])
                    vault_backup(token, code, transaction_id, snapshot)
                    updated = {**snapshot, "cards": [*(snapshot.get("cards") or []), *additions], "jost_save_cards": True}
                    write_guard["enabled"] = True
                    try:
                        put_edit_model(page, updated)
                        _, verified = read_edit_model(page, code)
                        if verified.get("cards") != updated["cards"]:
                            raise AssertionError("saved_card_array_mismatch")
                        if normalize_metadata(verified) != normalize_metadata(snapshot):
                            raise AssertionError("metadata_changed")
                        assert_persisted_auto_cards(verified["cards"], additions)
                        awaiting_related = (
                            int(video.get("duration") or 0) >= 24
                            and not any(isinstance(card, dict) and card.get("type") == "v" for card in verified["cards"])
                            and len(verified["cards"]) < 5
                        )
                        related_code = next(
                            (str(card["data"].get("video_code") or "") for card in additions
                             if card.get("type") == "v" and isinstance(card.get("data"), dict)),
                            None,
                        )
                        if awaiting_related:
                            card_state["processed"].pop(code, None)
                            card_state["deferred"][code] = {
                                "checked_at": datetime.now(timezone.utc).isoformat(),
                                "reason": "follow_saved_waiting_for_relevant_related_video",
                            }
                        else:
                            card_state["processed"][code] = {
                                "status": "saved_and_verified",
                                "processed_at": datetime.now(timezone.utc).isoformat(),
                                "product_id": target["product_id"],
                                "added_types": [card["type"] for card in additions],
                                "related_video_code": related_code,
                                "transaction_id": transaction_id,
                            }
                            card_state["deferred"].pop(code, None)
                        write_card_state(card_state)
                        print(json.dumps({
                            "result": "saved_and_verified",
                            "repository": REPOSITORY,
                            "videoCode": code,
                            "addedTypes": [card["type"] for card in additions],
                            "relatedVideoCode": related_code,
                            "awaitingRelatedVideo": awaiting_related,
                            "cardCount": len(verified["cards"]),
                            "backupRetained": True,
                            "metadataPreserved": True,
                        }, ensure_ascii=False))
                        return
                    except Exception as verification_error:
                        try:
                            put_edit_model(page, {**snapshot, "jost_save_cards": True})
                            _, restored = read_edit_model(page, code)
                            if restored.get("cards") != snapshot.get("cards"):
                                raise RuntimeError("rollback_card_array_mismatch")
                            if normalize_metadata(restored) != normalize_metadata(snapshot):
                                raise RuntimeError("rollback_metadata_mismatch")
                            raise RuntimeError(
                                "verification_failed_but_original_model_restored:"
                                + type(verification_error).__name__ + "; backup=" + transaction_id
                            )
                        except Exception as rollback_error:
                            if str(rollback_error).startswith("verification_failed_but_original_model_restored:"):
                                raise
                            raise RuntimeError(
                                "CRITICAL_ROLLBACK_FAILED:" + str(rollback_error) + "; backup=" + transaction_id
                            )
                except Exception as exc:
                    message = str(exc)
                    if "not_public" in message or "edit_locked" in message:
                        card_state["deferred"][code] = {
                            "checked_at": datetime.now(timezone.utc).isoformat(),
                            "reason": message[:120],
                        }
                        deferred_count += 1
                        continue
                    raise
            write_card_state(card_state)
            print(json.dumps({
                "result": "no_public_target_ready",
                "repository": REPOSITORY,
                "checked": len(targets),
                "deferred": deferred_count,
            }))
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    if "--check-due" in sys.argv:
        due = has_due_candidates()
        print(json.dumps({"due": due}))
        raise SystemExit(0 if due else 1)
    try:
        run_auto_apply()
    except Exception as exc:
        print("FILO_CARD_AUTO_APPLY_FAILED " + str(exc)[:300], file=sys.stderr)
        raise

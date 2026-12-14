#!/usr/bin/env python3
"""Safe post-publication Filo follow/video cards for OfferChin."""
from __future__ import annotations

import copy
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:
    from .filo_uploader import FILO_ORIGIN, _login
except ImportError:  # Running the file directly from the workflow.
    from filo_uploader import FILO_ORIGIN, _login

VAULT = "https://filo-card-rollback-vault.m-hoseyni-6966.workers.dev"
PILOT_REPOSITORY = "Mehran0960/ai_news_bot"
VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
STOP_WORDS = {
    "و", "در", "به", "از", "با", "برای", "که", "این", "آن", "یک", "را",
    "تا", "روی", "اما", "یا", "هم", "های", "ها", "the", "and", "for",
    "with", "from", "this", "that", "your", "you", "are", "how", "what",
    "video", "فیلم", "ویدئو", "ویدیو",
}


def title_tokens(value: object) -> set[str]:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    return {
        token for token in re.findall(r"[\w\u200c]{2,}", text, flags=re.UNICODE)
        if len(token) >= 2 and token not in STOP_WORDS
    }


def related_video_score(target: dict | None, candidate: dict | None) -> float | None:
    if not isinstance(target, dict) or not isinstance(candidate, dict):
        return None
    target_code = str(target.get("video_code") or target.get("videoCode") or "")
    candidate_code = str(candidate.get("video_code") or candidate.get("videoCode") or "")
    if not VIDEO_CODE_RE.fullmatch(candidate_code) or candidate_code == target_code:
        return None
    if str(candidate.get("status_id") or "") != "1":
        return None
    if not str(candidate.get("title") or "").strip():
        return None
    target_user = target.get("user_id")
    candidate_user = candidate.get("user_id")
    if target_user is not None and candidate_user is not None and str(target_user) != str(candidate_user):
        return None

    left = title_tokens(" ".join(str(target.get(key) or "") for key in ("title", "category_name")))
    right = title_tokens(" ".join(str(candidate.get(key) or "") for key in ("title", "category_name")))
    overlap = len(left & right)
    union = len(left | right)
    jaccard = overlap / union if union else 0.0
    same_category = (
        int(target.get("category_id") or 0) > 1
        and int(target.get("category_id") or 0) == int(candidate.get("category_id") or 0)
    )
    if not ((overlap >= 2 and jaccard >= 0.12) or (same_category and overlap >= 1)):
        return None
    return round(jaccard * 5 + overlap * 0.15 + (1.0 if same_category else 0.0), 3)


def select_related_video(target: dict, rows: list[dict]) -> dict | None:
    ranked = []
    for video in rows if isinstance(rows, list) else []:
        if not isinstance(video, dict):
            continue
        score = related_video_score(target, video)
        if score is not None:
            ranked.append((score, str(video.get("create_date") or video.get("created_at") or ""), video))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    selected = copy.deepcopy(ranked[0][2])
    selected["_card_relevance_score"] = ranked[0][0]
    return selected


def card_times(duration: object) -> dict[str, int | None]:
    try:
        length = int(float(duration or 0))
    except (TypeError, ValueError, OverflowError):
        length = 0
    if length < 18:
        raise ValueError("video_too_short_for_cards")
    latest = length - 8
    follow = max(5, min(30, int(length * 0.28)))
    related = max(follow + 5, min(latest, int(length * 0.76)))
    return {"follow": min(follow, latest), "related": related if related > follow else None}


def build_form_model(video: dict, is_republish: bool = False) -> dict:
    if not isinstance(video, dict):
        raise ValueError("edit_video_model_missing")
    return {
        "id": video.get("id"),
        "title": video.get("title") or "",
        "description": video.get("description") or "",
        "playlist_id": video.get("playlist_id") or 0,
        "category_id": video.get("category_id") or 0,
        "status_id": video.get("status_id") or "",
        "has_comment": bool(video.get("has_comment")),
        "allow_download": bool(video.get("allow_download")),
        "only_in_filo": int(video.get("only_in_filo") or 0),
        "lat": 0,
        "lng": 0,
        "image_name": "",
        "made_for_kids": bool(video.get("made_for_kids")),
        "over18": bool(video.get("over18")),
        "can_republish": bool(video.get("can_republish")),
        "made_by_me": bool(video.get("made_by_me")),
        "is_republish": bool(is_republish),
        "video_url": video.get("video_url") or "",
        "cards": copy.deepcopy(video.get("cards")) if isinstance(video.get("cards"), list) else [],
        "jost_save_cards": False,
        "subtitle_file_name": video.get("subtitle_file_name") or video.get("subtitleFileName") or "",
    }


def normalize_metadata(model: dict) -> dict:
    return {
        "id": str(model.get("id") or ""),
        "title": str(model.get("title") or ""),
        "description": str(model.get("description") or ""),
        "playlist_id": str(model.get("playlist_id") or 0),
        "category_id": str(model.get("category_id") or 0),
        "status_id": str(model.get("status_id") or ""),
        "has_comment": bool(model.get("has_comment")),
        "allow_download": bool(model.get("allow_download")),
        "only_in_filo": int(model.get("only_in_filo") or 0),
        "lat": float(model.get("lat") or 0),
        "lng": float(model.get("lng") or 0),
        "image_name": str(model.get("image_name") or ""),
        "made_for_kids": bool(model.get("made_for_kids")),
        "over18": bool(model.get("over18")),
        "can_republish": bool(model.get("can_republish")),
        "made_by_me": bool(model.get("made_by_me")),
        "is_republish": bool(model.get("is_republish")),
        "video_url": str(model.get("video_url") or ""),
        "subtitle_file_name": str(model.get("subtitle_file_name") or ""),
    }


def build_cards_to_add(snapshot: dict, related_video: dict | None, duration: object) -> list[dict]:
    cards = snapshot.get("cards") if isinstance(snapshot.get("cards"), list) else []
    if len(cards) > 5:
        raise ValueError("existing_card_count_invalid")
    times = card_times(duration)
    additions: list[dict] = []
    if not any(isinstance(card, dict) and card.get("type") == "f" for card in cards):
        additions.append({
            "type": "f", "startTime": [0, 0, times["follow"]],
            "data": "", "position": 1,
        })

    if related_video and times["related"] is not None and len(cards) + len(additions) < 5:
        related_code = str(related_video.get("video_code") or related_video.get("videoCode") or "")
        duplicate = any(
            isinstance(card, dict) and card.get("type") == "v"
            and isinstance(card.get("data"), dict)
            and str(card["data"].get("video_code") or card["data"].get("videoCode") or "") == related_code
            for card in cards
        )
        if related_code and not duplicate:
            data = copy.deepcopy(related_video)
            data.pop("_card_relevance_score", None)
            additions.append({
                "type": "v", "startTime": [0, 0, times["related"]],
                "data": data, "position": 0,
            })
    if len(cards) + len(additions) > 5:
        raise ValueError("maximum_card_count_reached")
    return additions


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None,
               headers: dict | None = None, timeout: int = 15) -> tuple[int, dict]:
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_headers = {"Accept": "application/json"}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw else {}
            return int(response.status), parsed if isinstance(parsed, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {}
        return int(exc.code), parsed if isinstance(parsed, dict) else {}


def get_oidc_token() -> str:
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not request_url or not request_token:
        raise RuntimeError("github_oidc_environment_missing")
    separator = "&" if "?" in request_url else "?"
    url = request_url + separator + urllib.parse.urlencode({"audience": "filo-card-rollback-vault"})
    status, payload = _http_json(url, headers={"Authorization": "bearer " + request_token})
    if status != 200 or not payload.get("value"):
        raise RuntimeError("github_oidc_token_request_" + str(status))
    return str(payload["value"])


def vault_backup(token: str, video_code: str, transaction_id: str, snapshot: dict) -> None:
    headers = {"Authorization": "Bearer " + token}
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    status, _ = _http_json(
        VAULT + "/v1/backups", method="POST",
        payload={"repository": repository, "videoCode": video_code,
                 "transactionId": transaction_id, "snapshot": snapshot},
        headers=headers,
    )
    if status != 201:
        raise RuntimeError("vault_backup_create_failed_" + str(status))
    query = urllib.parse.urlencode({"repository": repository, "videoCode": video_code})
    status, payload = _http_json(
        VAULT + "/v1/backups/" + transaction_id + "?" + query,
        headers=headers,
    )
    if status != 200 or payload.get("snapshot") != snapshot:
        raise RuntimeError("vault_backup_round_trip_mismatch")


def read_edit_model(page, video_code: str) -> tuple[dict, dict]:
    result = page.evaluate(
        """async ({code}) => {
          const response = await fetch('/api/v1/video/edit', {
            method: 'POST', credentials: 'include',
            headers: {'Content-Type':'application/json','Accept':'application/json'},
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
    return body, build_form_model(video, bool(body.get("isRepublish")))


def list_account_videos(page) -> list[dict]:
    rows: list[dict] = []
    for page_number in range(1, 4):
        result = page.evaluate(
            """async ({pageNumber}) => {
              const response = await fetch('/api/v1/my/videos', {
                method: 'POST', credentials: 'include',
                headers: {'Content-Type':'application/json','Accept':'application/json'},
                body: JSON.stringify({status: 1, page: pageNumber, rowCount: 24, title: ''})
              });
              return {status: response.status, body: await response.json()};
            }""",
            {"pageNumber": page_number},
        )
        if result.get("status") != 200:
            raise RuntimeError("filo_account_video_list_http_" + str(result.get("status")))
        payload = result.get("body") or {}
        data = payload.get("data", payload.get("d", payload))
        items = data if isinstance(data, list) else (
            data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else
            data.get("l") if isinstance(data, dict) and isinstance(data.get("l"), list) else
            data.get("v") if isinstance(data, dict) and isinstance(data.get("v"), list) else
            payload.get("items", [])
        )
        if not isinstance(items, list):
            items = []
        rows.extend(item for item in items if isinstance(item, dict))
        if len(items) < 24:
            break
    return rows


def put_edit_model(page, payload: dict) -> None:
    result = page.evaluate(
        """async ({payload}) => {
          const response = await fetch('/api/v1/video/edit', {
            method: 'PUT', credentials: 'include',
            headers: {'Content-Type':'application/json','Accept':'application/json'},
            body: JSON.stringify(payload)
          });
          return {status: response.status, body: await response.json()};
        }""",
        {"payload": payload},
    )
    body = result.get("body") or {}
    if result.get("status") != 200 or body.get("s") not in (True, 1):
        raise RuntimeError("filo_edit_write_rejected")


def main() -> None:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    video_code = os.environ.get("VIDEO_CODE", "").strip()
    if repository != PILOT_REPOSITORY:
        raise RuntimeError("automatic_card_repo_not_allowlisted")
    if not VIDEO_CODE_RE.fullmatch(video_code):
        raise RuntimeError("video_code_invalid")
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("automatic_card_requires_main")
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise RuntimeError("filo_credentials_missing")

    from playwright.sync_api import sync_playwright

    browser = None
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
                pathname = urllib.parse.urlparse(request.url).path
                read_post = method == "POST" and pathname in {
                    "/api/v1/video/edit", "/api/v1/my/videos", "/api/v1/playlist/get-my-list"
                }
                if method in {"GET", "HEAD", "OPTIONS"} or read_post:
                    route.continue_()
                elif method == "PUT" and pathname == "/api/v1/video/edit" and write_guard["enabled"] and write_guard["count"] < 2:
                    write_guard["count"] += 1
                    route.continue_()
                else:
                    route.abort()

            page.route("**/api/**", guard_api)
            edit_page = page.goto(FILO_ORIGIN + "/video/edit?c=" + urllib.parse.quote(video_code),
                                  wait_until="domcontentloaded", timeout=30_000)
            if edit_page is None or edit_page.status >= 400:
                raise RuntimeError("filo_edit_page_unavailable")
            title_field = page.locator("input[name='title']")
            title_field.wait_for(state="visible", timeout=20_000)

            body, snapshot = read_edit_model(page, video_code)
            video = body.get("video") or {}
            if body.get("isLockEdit") is True:
                raise RuntimeError("filo_video_edit_locked")
            if str(video.get("status_id") or "") != "1":
                raise RuntimeError("filo_video_not_public")
            if not str(video.get("title") or "").strip():
                raise RuntimeError("filo_video_title_missing")
            if str(title_field.input_value()).strip() != str(video.get("title") or "").strip():
                raise RuntimeError("filo_edit_form_title_mismatch")

            related_video = select_related_video(video, list_account_videos(page))
            additions = build_cards_to_add(snapshot, related_video, video.get("duration"))
            if not additions:
                print(json.dumps({
                    "result": "already_complete_or_no_relevant_video",
                    "repository": repository, "videoCode": video_code,
                    "videoTitle": str(video.get("title") or "")[:180],
                    "relatedVideoCode": (related_video or {}).get("video_code") or (related_video or {}).get("videoCode"),
                    "cardCount": len(snapshot["cards"]), "changed": False,
                }, ensure_ascii=False))
                return

            token = get_oidc_token()
            transaction_id = "offerchin-auto-cards-" + os.environ.get("GITHUB_RUN_ID", "manual") + "-" + os.environ.get("GITHUB_RUN_ATTEMPT", "1")
            vault_backup(token, video_code, transaction_id, snapshot)
            updated = {**snapshot, "cards": [*snapshot["cards"], *additions], "jost_save_cards": True}

            write_guard["enabled"] = True
            try:
                put_edit_model(page, updated)
                _, verified = read_edit_model(page, video_code)
                if verified["cards"] != updated["cards"]:
                    raise RuntimeError("saved_card_array_mismatch")
                if normalize_metadata(verified) != normalize_metadata(snapshot):
                    raise RuntimeError("metadata_changed")
                print(json.dumps({
                    "result": "saved_and_verified",
                    "repository": repository, "videoCode": video_code,
                    "videoTitle": str(video.get("title") or "")[:180],
                    "relatedVideoCode": (related_video or {}).get("video_code") or (related_video or {}).get("videoCode"),
                    "addedCards": [{
                        "type": card["type"], "startTime": card["startTime"], "position": card["position"],
                        "relatedVideoCode": (card.get("data") or {}).get("video_code") if card["type"] == "v" else None,
                    } for card in additions],
                    "cardCount": len(verified["cards"]),
                    "encryptedBackupRetained": True, "metadataPreserved": True,
                    "published": False, "deleted": False,
                }, ensure_ascii=False))
            except Exception as verify_error:
                restore = {**snapshot, "jost_save_cards": True}
                try:
                    put_edit_model(page, restore)
                    _, restored = read_edit_model(page, video_code)
                    if restored["cards"] != snapshot["cards"] or normalize_metadata(restored) != normalize_metadata(snapshot):
                        raise RuntimeError("rollback_verification_mismatch")
                    raise RuntimeError("verification_failed_but_original_model_restored:" + type(verify_error).__name__ + "; backup=" + transaction_id)
                except Exception as rollback_error:
                    if str(rollback_error).startswith("verification_failed_but_original_model_restored:"):
                        raise
                    raise RuntimeError("CRITICAL_ROLLBACK_FAILED:" + str(rollback_error) + "; backup=" + transaction_id)
        finally:
            context.clear_cookies()
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("FILO_AUTO_CARD_FAILED " + str(error).replace("\n", " ")[:220])
        raise

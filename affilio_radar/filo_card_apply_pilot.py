#!/usr/bin/env python3
"""One-video OfferChin Filo follow-card pilot with encrypted rollback."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from copy import deepcopy
from pathlib import Path
from urllib.error import HTTPError, URLError
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
import sys
sys.path.insert(0, str(ROOT))
from filo_uploader import FILO_ORIGIN, FILO_UPLOAD_PATH, _login  # noqa: E402

VAULT = "https://filo-card-rollback-vault.m-hoseyni-6966.workers.dev"
PILOT_REPOSITORY = "Mehran0960/ai_news_bot"
PILOT_VIDEO_CODE = "QO6tdMI"
PILOT_START_SECONDS = 5
VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")


def build_form_model(video: dict, is_republish: bool) -> dict:
    if not isinstance(video, dict):
        raise ValueError("edit_video_model_missing")
    return {
        "id": video.get("id"),
        "title": video.get("title") or "",
        "description": video.get("description") or "",
        "playlist_id": video.get("playlist_id") if video.get("playlist_id") is not None else 0,
        "category_id": video.get("category_id") if video.get("category_id") is not None else 0,
        "status_id": video.get("status_id") if video.get("status_id") is not None else "",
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
        "cards": deepcopy(video.get("cards")) if isinstance(video.get("cards"), list) else [],
        "jost_save_cards": False,
        "subtitle_file_name": video.get("subtitle_file_name") or video.get("subtitleFileName") or "",
    }


def build_follow_card(start_seconds: int) -> dict:
    seconds = int(start_seconds)
    if seconds < 5 or seconds > 86399:
        raise ValueError("invalid_follow_card_time")
    return {"type": "f", "startTime": [0, 0, seconds], "data": "", "position": 1}


def assert_pilot_target(repository: str, video_code: str, start_seconds: int) -> None:
    if repository != PILOT_REPOSITORY:
        raise ValueError("pilot_repo_not_allowlisted")
    if video_code != PILOT_VIDEO_CODE:
        raise ValueError("pilot_video_code_not_allowlisted")
    if int(start_seconds) != PILOT_START_SECONDS:
        raise ValueError("pilot_time_not_allowlisted")


def normalize_metadata(model: dict) -> dict:
    return {
        "id": str(model.get("id") or ""),
        "title": str(model.get("title") or ""),
        "description": str(model.get("description") or ""),
        "playlist_id": str(model.get("playlist_id", 0)),
        "category_id": str(model.get("category_id", 0)),
        "status_id": str(model.get("status_id") or ""),
        "has_comment": bool(model.get("has_comment")),
        "allow_download": bool(model.get("allow_download")),
        "only_in_filo": int(model.get("only_in_filo") or 0),
        "lat": int(model.get("lat") or 0),
        "lng": int(model.get("lng") or 0),
        "image_name": str(model.get("image_name") or ""),
        "made_for_kids": bool(model.get("made_for_kids")),
        "over18": bool(model.get("over18")),
        "can_republish": bool(model.get("can_republish")),
        "made_by_me": bool(model.get("made_by_me")),
        "is_republish": bool(model.get("is_republish")),
        "video_url": str(model.get("video_url") or ""),
        "subtitle_file_name": str(model.get("subtitle_file_name") or ""),
    }


def _http_json(url: str, method: str = "GET", headers: dict | None = None, payload: dict | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request_headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
    request_headers.update(headers or {})
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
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
        content_type = exc.headers.get_content_type() if exc.headers else "unknown"
        raise RuntimeError(f"http_{exc.code}_{content_type}") from None
    except (URLError, TimeoutError):
        raise RuntimeError("network_request_failed") from None


def get_oidc_token() -> str:
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not request_url or not request_token:
        raise RuntimeError("github_oidc_environment_missing")
    parsed = urllib.parse.urlsplit(request_url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(key, value) for key, value in query if key != "audience"]
    query.append(("audience", "filo-card-rollback-vault"))
    url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment))
    status, body = _http_json(url, headers={"Authorization": "bearer " + request_token})
    if status != 200 or not body.get("value"):
        raise RuntimeError("github_oidc_token_missing")
    return body["value"]


def vault_backup(token: str, transaction_id: str, snapshot: dict) -> None:
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    status, _ = _http_json(
        VAULT + "/v1/backups", method="POST", headers=headers,
        payload={
            "repository": PILOT_REPOSITORY,
            "videoCode": PILOT_VIDEO_CODE,
            "transactionId": transaction_id,
            "snapshot": snapshot,
        },
    )
    if status != 201:
        raise RuntimeError("vault_backup_create_failed")
    query = urllib.parse.urlencode({"repository": PILOT_REPOSITORY, "videoCode": PILOT_VIDEO_CODE})
    read_status, read_body = _http_json(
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


def put_edit_model(page, payload: dict) -> None:
    result = page.evaluate(
        """async ({payload}) => {
          const response = await fetch('/api/v1/video/edit', {
            method: 'PUT',
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
            body: JSON.stringify(payload)
          });
          let body = {};
          try { body = await response.json(); } catch (_) {}
          return {status: response.status, body};
        }""",
        {"payload": payload},
    )
    body = result.get("body") or {}
    if result.get("status") != 200 or body.get("s") not in (True, 1):
        # Log only a compact, non-secret API diagnostic to make Filo rejections actionable.
        diagnostic = {
            "http_status": result.get("status"),
            "success_flag": body.get("s"),
            "error_code": body.get("code") or body.get("error_code"),
            "message": str(body.get("message") or body.get("msg") or body.get("error") or "")[:240],
            "reason": str(body.get("r") or "")[:240],
            "response_keys": sorted(str(key) for key in body.keys())[:30],
        }
        raise RuntimeError("filo_edit_write_rejected:" + json.dumps(diagnostic, ensure_ascii=False))


def main() -> None:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    video_code = os.environ.get("VIDEO_CODE", "")
    start_seconds = int(os.environ.get("START_SECONDS", "0"))
    assert_pilot_target(repository, video_code, start_seconds)
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("transaction_must_run_on_main")
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise RuntimeError("filo_credentials_missing")

    health_status, health_body = _http_json(VAULT + "/health")
    if health_status != 200 or health_body.get("ok") is not True:
        raise RuntimeError("vault_health_unavailable")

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
                path = urllib.parse.urlparse(request.url).path
                read_post = method == "POST" and path in {
                    "/api/v1/video/edit", "/api/v1/playlist/get-my-list", "/api/v1/my/videos"
                }
                if method in {"GET", "HEAD", "OPTIONS"} or read_post:
                    route.continue_()
                elif method == "PUT" and path == "/api/v1/video/edit" and write_guard["enabled"] and write_guard["count"] < 2:
                    write_guard["count"] += 1
                    route.continue_()
                else:
                    route.abort()

            page.route("**/api/**", guard_api)
            edit_page = page.goto(FILO_ORIGIN + "/video/edit?c=" + urllib.parse.quote(video_code), wait_until="domcontentloaded", timeout=30_000)
            if edit_page is None or edit_page.status >= 400:
                raise RuntimeError("filo_edit_page_unavailable")
            title_field = page.locator("input[name='title']")
            title_field.wait_for(state="visible", timeout=20_000)

            body, snapshot = read_edit_model(page, video_code)
            video = body["video"]
            if body.get("isLockEdit") is True:
                raise RuntimeError("filo_video_edit_locked")
            if int(video.get("status_id") or 0) != 1:
                raise RuntimeError("filo_video_not_public")
            if not str(video.get("title") or "").strip():
                raise RuntimeError("filo_video_title_missing")
            if int(video.get("duration") or 0) <= start_seconds + 5:
                raise RuntimeError("follow_card_time_after_video_end")
            if title_field.input_value().strip() != str(video.get("title") or "").strip():
                raise RuntimeError("filo_edit_form_title_mismatch")
            if len(snapshot["cards"]) > 5:
                raise RuntimeError("existing_card_count_invalid")
            already_present = any(
                isinstance(card, dict) and card.get("type") == "f" and card.get("data") == ""
                and card.get("startTime") == [0, 0, start_seconds] and int(card.get("position", -1)) == 1
                for card in snapshot["cards"]
            )
            if already_present:
                print(json.dumps({"result": "already_present", "repository": repository, "videoCode": video_code, "changed": False}))
                return
            if len(snapshot["cards"]) >= 5:
                raise RuntimeError("maximum_card_count_reached")

            token = get_oidc_token()
            transaction_id = "offerchin-follow-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
            vault_backup(token, transaction_id, snapshot)

            card = build_follow_card(start_seconds)
            updated = {**snapshot, "cards": [*snapshot["cards"], card], "jost_save_cards": True}
            write_guard["enabled"] = True
            try:
                # Include the write request itself in the guarded recovery block:
                # a timeout or malformed response can happen after the server commits.
                put_edit_model(page, updated)
                verified_body, verified = read_edit_model(page, video_code)
                if verified["cards"] != updated["cards"]:
                    raise AssertionError("saved_card_array_mismatch")
                if normalize_metadata(verified) != normalize_metadata(snapshot):
                    raise AssertionError("metadata_changed")
                print(json.dumps({
                    "result": "saved_and_verified",
                    "repository": repository,
                    "videoCode": video_code,
                    "videoTitle": str(video.get("title") or "")[:180],
                    "transactionId": transaction_id,
                    "card": card,
                    "cardCount": len(verified["cards"]),
                    "encryptedBackupRetained": True,
                    "metadataPreserved": True,
                    "published": False,
                    "deleted": False,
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
            context.close()
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise

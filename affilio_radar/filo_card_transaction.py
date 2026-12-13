#!/usr/bin/env python3
"""Read one known public OfferChin Filo video, normalize the edit form model and back it up only."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
FILO_ORIGIN = "https://ifilo.net"
FILO_UPLOAD_PATH = "/upload"

VAULT_BASE = "https://filo-card-rollback-vault.m-hoseyni-6966.workers.dev"
REPOSITORY = "Mehran0960/ai_news_bot"
ALLOWED_VIDEO_CODE = "JViW1PF"
AUDIENCE = "filo-card-rollback-vault"
VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")


def is_flag(value):
    return value is True or value == 1 or value == "1" or str(value).lower() == "true"


def account_rows(payload):
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("items", "videos", "rows", "list", "result", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            rows = [row for row in value if isinstance(row, dict)]
            if rows:
                return rows
        if isinstance(value, dict):
            nested = account_rows(value)
            if nested:
                return nested
    return []


def find_account_video(page, expected_code):
    for page_number in range(1, 7):
        response = page.request.post(
            FILO_ORIGIN + "/api/v1/my/videos",
            data=json.dumps({"status": 1, "page": page_number, "rowCount": 24, "title": ""}),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=20_000,
        )
        if response.status >= 400:
            raise RuntimeError(f"account_video_list_http_{response.status}")
        rows = account_rows(response.json())
        for row in rows:
            code = str(row.get("video_code") or row.get("videoCode") or "")
            if code == expected_code:
                status = row.get("status_id", row.get("statusId"))
                if int(status or 0) != 1:
                    raise RuntimeError("video_not_public_status_1")
                return row
        if len(rows) < 24:
            break
    raise RuntimeError("target_video_not_found_in_authenticated_account_list")


def normalize_edit_response(payload, expected_code):
    if not isinstance(payload, dict):
        raise RuntimeError("filo_edit_response_invalid")
    if is_flag(payload.get("isLockEdit")):
        raise RuntimeError("filo_video_locked")
    video = payload.get("video")
    if not isinstance(video, dict):
        raise RuntimeError("filo_video_model_missing")
    returned_code = str(video.get("video_code") or video.get("videoCode") or video.get("code") or "")
    if returned_code != expected_code:
        raise RuntimeError("filo_video_code_mismatch")
    status_id = int(video.get("status_id", video.get("statusId")) or 0)
    if status_id != 1:
        raise RuntimeError("filo_video_not_public_status_1")
    if video.get("id") in (None, ""):
        raise RuntimeError("filo_video_id_missing")
    if not str(video.get("title") or "").strip():
        raise RuntimeError("filo_video_title_missing")
    cards = video.get("cards") if isinstance(video.get("cards"), list) else []
    if len(cards) > 5:
        raise RuntimeError("filo_card_count_invalid")
    return {
        "id": video["id"],
        "title": str(video.get("title") or ""),
        "description": str(video.get("description") or ""),
        "playlist_id": video.get("playlist_id", 0),
        "category_id": video.get("category_id", 0),
        "has_comment": bool(video.get("has_comment")),
        "allow_download": bool(video.get("allow_download")),
        "only_in_filo": int(video.get("only_in_filo") or 0),
        "lat": 0,
        "lng": 0,
        "status_id": video.get("status_id"),
        "image_name": "",
        "made_for_kids": bool(video.get("made_for_kids")),
        "over18": bool(video.get("over18")),
        "can_republish": bool(video.get("can_republish")),
        "made_by_me": bool(video.get("made_by_me")),
        "is_republish": payload.get("isRepublish"),
        "cards": json.loads(json.dumps(cards, ensure_ascii=False)),
        "video_url": str(video.get("video_url") or ""),
        "jost_save_cards": False,
        "subtitle_file_name": str(video.get("subtitle_file_name") or video.get("subtitleFileName") or ""),
    }


def get_oidc_token():
    import requests
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not request_url or not request_token:
        raise RuntimeError("github_oidc_environment_missing")
    from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
    parsed = urlparse(request_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["audience"] = AUDIENCE
    token_url = urlunparse(parsed._replace(query=urlencode(query)))
    response = requests.get(token_url, headers={"Authorization": "bearer " + request_token}, timeout=20)
    if response.status_code >= 400:
        raise RuntimeError(f"github_oidc_token_request_{response.status_code}")
    token = response.json().get("value")
    if not token:
        raise RuntimeError("github_oidc_token_missing")
    return token


def backup_and_verify(snapshot, video_code):
    import requests
    token = get_oidc_token()
    transaction_id = "pilot-" + video_code
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    create = requests.post(
        VAULT_BASE + "/v1/backups",
        headers=headers,
        json={
            "repository": REPOSITORY,
            "videoCode": video_code,
            "transactionId": transaction_id,
            "snapshot": snapshot,
        },
        timeout=30,
    )
    if create.status_code not in (201, 409):
        raise RuntimeError(f"vault_backup_create_failed_{create.status_code}_{create.text[:400]}")
    query = urlencode({"repository": REPOSITORY, "videoCode": video_code})
    read = requests.get(
        VAULT_BASE + f"/v1/backups/{transaction_id}?{query}",
        headers={"Authorization": "Bearer " + token},
        timeout=30,
    )
    if read.status_code != 200:
        raise RuntimeError(f"vault_backup_read_failed_{read.status_code}_{read.text[:400]}")
    read_body = read.json()
    if read_body.get("snapshot") != snapshot:
        raise RuntimeError("vault_snapshot_mismatch")
    return {
        "backup_id": transaction_id,
        "created": create.status_code == 201,
        "store": read_body.get("store", "D1"),
    }


def main():
    from filo_uploader import FILO_ORIGIN as origin, FILO_UPLOAD_PATH as upload_path, _login  # noqa: E402
    global FILO_ORIGIN, FILO_UPLOAD_PATH
    FILO_ORIGIN = origin
    FILO_UPLOAD_PATH = upload_path
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if repository != REPOSITORY:
        raise RuntimeError("repository_not_allowlisted")
    video_code = os.environ.get("VIDEO_CODE", "")
    if video_code != ALLOWED_VIDEO_CODE or not VIDEO_CODE_RE.fullmatch(video_code):
        raise RuntimeError("video_code_not_allowlisted")
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise RuntimeError("filo_credentials_missing")

    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="fa-IR", viewport={"width": 1365, "height": 1000})
        page = context.new_page()
        page.set_default_timeout(15_000)
        try:
            _login(page, username, password)
            account_video = find_account_video(page, video_code)
            with page.expect_response(
                lambda response: urlparse(response.url).hostname in {"ifilo.net", "www.ifilo.net"}
                and urlparse(response.url).path == "/api/v1/video/edit"
                and response.request.method == "POST"
            ) as response_info:
                navigation = page.goto(
                    FILO_ORIGIN + "/video/edit?c=" + video_code,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
            if navigation is not None and navigation.status >= 400:
                raise RuntimeError(f"filo_edit_route_http_{navigation.status}")
            edit_response = response_info.value
            if edit_response.status >= 400:
                raise RuntimeError(f"filo_edit_api_http_{edit_response.status}")
            payload = edit_response.json()
            page.wait_for_function(
                """() => {
                  const input = document.querySelector('input[name="title"]');
                  return Boolean(input && input.offsetParent !== null && String(input.value || '').trim());
                }""",
                timeout=10_000,
            )
            form_title = page.locator('input[name="title"]').input_value()
            snapshot = normalize_edit_response(payload, video_code)
            if form_title != snapshot["title"]:
                raise RuntimeError("filo_form_title_model_mismatch")
            if str(account_video.get("title") or "") != snapshot["title"]:
                raise RuntimeError("account_list_title_model_mismatch")
            duration = int(account_video.get("duration") or payload["video"].get("duration") or 0)
            if duration < 10:
                raise RuntimeError("filo_video_duration_invalid")

            result = backup_and_verify(snapshot, video_code)
            print(json.dumps({
                "mode": "backup-only",
                "repository": repository,
                "video_code": video_code,
                "title": snapshot["title"][:120],
                "status_id": snapshot["status_id"],
                "duration": duration,
                "card_count": len(snapshot["cards"]),
                "backup_id": result["backup_id"],
                "backup_created": result["created"],
                "backup_store": result["store"],
                "encrypted_round_trip_verified": True,
                "filo_put_sent": False,
                "card_saved": False,
                "video_metadata_changed": False,
            }, ensure_ascii=False, sort_keys=True))
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise

#!/usr/bin/env python3
"""Repair metadata on OfferChin videos already submitted to Filo, one video at a time.

The script never publishes or uploads media. It opens each known OfferChin video
edit page, sets the four required metadata checkboxes, saves, reloads, and verifies
the persisted state. Each previously submitted video is handled separately.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from filo_uploader import (
    FILO_ORIGINAL_VIDEO_FLAG_LABELS,
    FILO_ORIGIN,
    FiloUploadError,
    _ensure_filo_audience_flags_disabled,
    _ensure_filo_comments_enabled,
    _ensure_filo_original_ownership_flag_enabled,
    _login,
    _read_filo_original_ownership_flag,
    _title_matches,
)

VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
def collect_offerchin_filo_videos(state: object) -> list[dict[str, str]]:
    """Collect all unique OfferChin Filo video IDs from product and editorial state."""
    found: dict[str, dict[str, str]] = {}

    def add_video(url_value: object, title: str = "", supplied_code: str = "") -> None:
        url = str(url_value or "").strip()
        if not url:
            return
        parsed = urlparse(url)
        match = re.fullmatch(r"/v/([A-Za-z0-9_-]{5,40})/?", parsed.path or "")
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"ifilo.net", "www.ifilo.net"}
            or not match
        ):
            return
        url_code = match.group(1)
        if supplied_code and supplied_code != url_code:
            return
        previous = found.get(url_code, {})
        found[url_code] = {
            "code": url_code,
            "url": f"{FILO_ORIGIN}/v/{url_code}",
            "title": title or previous.get("title", ""),
        }

    def visit(value: object) -> None:
        if isinstance(value, dict):
            title = str(
                value.get("title")
                or value.get("product_title")
                or value.get("name")
                or ""
            ).strip()
            if not title and isinstance(value.get("payload"), dict):
                title = str(value["payload"].get("title") or "").strip()

            add_video(
                value.get("filo_video_url"),
                title,
                str(value.get("filo_video_code") or "").strip(),
            )

            # Editorial deliveries keep their Filo URL in a destination map,
            # unlike product uploads, which use filo_video_url directly.
            for container_key in ("destinations", "platforms"):
                destinations = value.get(container_key)
                filo_entry = destinations.get("filo") if isinstance(destinations, dict) else None
                if isinstance(filo_entry, dict):
                    add_video(
                        filo_entry.get("url") or filo_entry.get("video_url"),
                        title,
                        str(filo_entry.get("video_code") or filo_entry.get("code") or "").strip(),
                    )

            for child in value.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(state)
    return sorted(found.values(), key=lambda item: item["code"])

def _open_metadata_tab(page) -> None:
    """Open Filo's metadata tab; the three requested checkboxes live there."""
    tabs = page.locator(".tab-list-container .item").filter(
        has_text=re.compile(r"^\s*اطلاعات تکمیلی\s*$")
    )
    if tabs.count() != 1:
        raise FiloUploadError("historical_metadata_tab_not_unique")
    if "active-item" not in (tabs.first.get_attribute("class") or ""):
        tabs.first.click()
    page.wait_for_function(
        """() => {
          const visible = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
            return Boolean(r.width && r.height) &&
              s.visibility !== 'hidden' && s.display !== 'none';
          };
          return visible(document.querySelector('label[for="madeForKids"]')) &&
            visible(document.querySelector('label[for="over18"]'));
        }""",
        timeout=15_000,
    )


def _read_edit_flags(page, code: str) -> dict[str, object]:
    page.wait_for_function(
        """() => {
          const title = document.querySelector('input[name="title"]');
          return Boolean(
            title && title.value.trim().length > 0 &&
            document.querySelector('#madeForKids') &&
            document.querySelector('#over18')
          );
        }""",
        timeout=30_000,
    )
    flags = page.evaluate(
        """() => ({
          videoCode: document.querySelector('input[name="videoCode"]')?.value ||
            new URL(location.href).searchParams.get('c') || '',
          title: document.querySelector('input[name="title"]')?.value || '',
          madeForKids: Boolean(document.querySelector('#madeForKids')?.checked),
          over18: Boolean(document.querySelector('#over18')?.checked)
        })"""
    )
    try:
        flags["isMadeByMe"] = _read_filo_original_ownership_flag(page)
        flags["ownership_available"] = True
    except FiloUploadError as exc:
        if exc.code == "filo_flag_made_by_me_checkboxes_missing":
            # Filo deliberately hides this control for native republished videos.
            # Do not falsely label third-party/re-published media as self-produced.
            flags["isMadeByMe"] = None
            flags["ownership_available"] = False
        else:
            raise
    if flags["videoCode"] != code:
        raise FiloUploadError("historical_video_identity_mismatch")
    return flags


def repair_one_video(page, item: dict[str, str]) -> dict[str, object]:
    code = item["code"]
    title = item.get("title") or ""
    if not VIDEO_CODE_RE.fullmatch(code):
        raise FiloUploadError("historical_video_code_invalid")
    edit_url = f"{FILO_ORIGIN}/video/edit?c={code}"
    page.goto(edit_url, wait_until="domcontentloaded", timeout=25_000)
    if page.locator(".lock-box:visible").count():
        raise FiloUploadError("historical_video_edit_locked")
    _open_metadata_tab(page)
    before = _read_edit_flags(page, code)
    if title and not _title_matches(before["title"], title):
        raise FiloUploadError("historical_video_title_mismatch")

    target = {
        "madeForKids": False,
        "over18": False,
        "isMadeByMe": True,
    }
    changed = (
        before["madeForKids"] is not False
        or before["over18"] is not False
        or (
            before["ownership_available"]
            and before["isMadeByMe"] is not True
        )
    )
    if not changed:
        return {
            "code": code,
            "title": before["title"],
            "status": "already_correct" if before["ownership_available"] else "ownership_unavailable",
            "before": before,
            "after": before,
            "verified": bool(before["ownership_available"]),
        }

    _ensure_filo_audience_flags_disabled(page)
    if before["ownership_available"]:
        _ensure_filo_original_ownership_flag_enabled(page)

    response_status = None
    response_observed = False
    save_button = page.locator("button.saveEditVideo:visible").first
    if not save_button.is_visible() or not save_button.is_enabled():
        raise FiloUploadError("historical_video_save_button_not_ready")

    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    try:
        with page.expect_response(
            lambda response: (
                urlparse(response.url).hostname == "ifilo.net"
                and urlparse(response.url).path == "/api/v1/video/edit"
                and response.request.method == "PUT"
            ),
            timeout=30_000,
        ) as response_info:
            save_button.click()
            # Videos awaiting approval require a second, explicit confirmation.
            confirm = page.get_by_text("ارسال برای تأیید", exact=True).first
            try:
                confirm.wait_for(state="visible", timeout=2_500)
                confirm.click()
            except PlaywrightTimeoutError:
                pass
        response = response_info.value
        response_status = response.status
        response_observed = True
    except PlaywrightTimeoutError:
        response_observed = False

    page.goto(edit_url, wait_until="domcontentloaded", timeout=25_000)
    if page.locator(".lock-box:visible").count():
        raise FiloUploadError("historical_video_locked_after_save")
    _open_metadata_tab(page)
    after = _read_edit_flags(page, code)
    audience_verified = (
        after["madeForKids"] is False
        and after["over18"] is False
    )
    ownership_verified = (
        after["ownership_available"]
        and after["isMadeByMe"] is True
    )
    verified = audience_verified and ownership_verified
    if response_observed and response_status is not None and not 200 <= response_status < 400:
        status = "save_http_error"
    elif verified:
        status = "corrected_and_verified"
    elif audience_verified and not after["ownership_available"]:
        status = "audience_corrected_ownership_unavailable"
    else:
        status = "verification_failed"
    return {
        "code": code,
        "title": after["title"],
        "status": status,
        "before": before,
        "after": after,
        "save_http_status": response_status,
        "response_observed": response_observed,
        "audience_verified": audience_verified,
        "ownership_verified": ownership_verified,
        "verified": verified,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="affilio_radar/state.json")
    parser.add_argument("--report", default="out/offerchin-filo-history-repair.json")
    parser.add_argument("--max-videos", type=int, default=2500)
    args = parser.parse_args()

    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        print("FILO_CREDENTIALS_MISSING", file=sys.stderr)
        return 2

    state_path = Path(args.state)
    if not state_path.is_file():
        print("OFFERCHIN_STATE_FILE_MISSING", file=sys.stderr)
        return 2
    state = json.loads(state_path.read_text(encoding="utf-8"))
    videos = collect_offerchin_filo_videos(state)
    if not videos:
        print("NO_OFFERCHIN_FILO_VIDEO_CODES_FOUND", file=sys.stderr)
        return 2
    if len(videos) > args.max_videos:
        print(f"VIDEO_COUNT_EXCEEDS_SAFETY_LIMIT:{len(videos)}", file=sys.stderr)
        return 2

    report: dict[str, object] = {
        "authenticated": False,
        "target_count": len(videos),
        "processed": [],
        "note": (
            "No upload or publish operation is performed. Every unique Filo video ID "
            "recorded for OfferChin, including product and editorial deliveries, is "
            "edited separately and reloaded to verify the audience flags and, where "
            "Filo exposes the control, the self-produced flag. Native republished "
            "videos do not expose the self-produced control and are reported separately."
        ),
    }
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(locale="fa-IR")
            page = context.new_page()
            page.set_default_timeout(15_000)
            try:
                _login(page, username, password)
                page.goto(FILO_ORIGIN + "/my/videos", wait_until="domcontentloaded", timeout=25_000)
                report["authenticated"] = True

                for index, item in enumerate(videos, start=1):
                    try:
                        result = repair_one_video(page, item)
                    except Exception as exc:
                        result = {
                            "code": item["code"],
                            "title": item.get("title", ""),
                            "status": "error",
                            "error": str(getattr(exc, "code", "") or exc)[:240],
                            "verified": False,
                        }
                    report["processed"].append(result)
                    if index % 25 == 0:
                        print(f"OFFERCHIN_FIL0_HISTORY_PROGRESS {index}/{len(videos)}")
                    time.sleep(0.15)
            finally:
                context.clear_cookies()
                browser.close()
    except Exception as exc:
        report["fatal_error"] = str(getattr(exc, "code", "") or exc)[:300]

    results = report["processed"]
    report["summary"] = {
        "corrected_and_verified": sum(x.get("status") == "corrected_and_verified" for x in results),
        "already_correct": sum(x.get("status") == "already_correct" for x in results),
        "ownership_unavailable": sum(x.get("status") in {"ownership_unavailable", "audience_corrected_ownership_unavailable"} for x in results),
        "errors_or_unverified": sum(
            x.get("status") not in {"corrected_and_verified", "already_correct"}
            for x in results
        ),
    }
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("OFFERCHIN_FILO_HISTORY_REPAIR " + json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report.get("authenticated") and report["summary"]["errors_or_unverified"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

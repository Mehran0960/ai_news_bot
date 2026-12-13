#!/usr/bin/env python3
"""Repair metadata on OfferChin videos already submitted to Filo, one video at a time.

The script never publishes or uploads media. It opens each known OfferChin video
edit page, activates the Additional Information tab, changes the required metadata
flags, saves, reloads, and verifies the state persisted by Filo.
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

from filo_uploader import (
    FILO_ORIGIN,
    FILO_DOWNLOADS_ENABLED_FLAG_LABELS,
    FILO_REPUBLISH_REVENUE_ENABLED_FLAG_LABELS,
    FiloUploadError,
    _find_filo_checkbox_by_label,
    _login,
    _set_filo_checkbox_state,
    _title_matches,
)

VIDEO_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
VIDEO_EDIT_DETAILS_TAB_LABEL = "اطلاعات تکمیلی"
VIDEO_EDIT_DETAILS_PANEL_SELECTOR = '.resp-contents[aria-hidden="false"]'
TARGET_FLAGS = {
    "hasComment": True,
    "madeForKids": False,
    "over18": False,
    "isMadeByMe": True,
    "allowDownloads": True,
    "canRepublish": True,
}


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


def _active_details_panel(page):
    """Activate the metadata tab and locate its audience-checkbox panel."""
    lock_box = page.locator(".lock-box")
    if lock_box.count() and lock_box.first.is_visible():
        raise FiloUploadError("historical_video_locked")

    tab = page.get_by_text(VIDEO_EDIT_DETAILS_TAB_LABEL, exact=True).first
    if not tab.count() or not tab.is_visible():
        raise FiloUploadError("historical_video_details_tab_missing")
    tab.click()

    page.wait_for_function(
        """() => {
          const panels = Array.from(document.querySelectorAll(
            '.resp-contents[aria-hidden="false"]'
          ));
          return panels.some(panel =>
            ['hasComment', 'madeForKids', 'over18'].every(id =>
              panel.querySelectorAll('input[type="checkbox"]#' + id).length === 1
            )
          );
        }""",
        timeout=20_000,
    )
    panel = page.locator(
        VIDEO_EDIT_DETAILS_PANEL_SELECTOR + ":has(#hasComment):has(#madeForKids):has(#over18)"
    ).first
    if panel.count() != 1:
        raise FiloUploadError("historical_video_active_details_panel_not_unique")
    return panel


def _read_active_flag(panel, checkbox_id: str) -> bool:
    checkbox = panel.locator(f'input[type="checkbox"]#{checkbox_id}')
    if checkbox.count() != 1:
        raise FiloUploadError(f"historical_video_flag_{checkbox_id}_not_unique")
    try:
        return bool(checkbox.is_checked())
    except Exception as exc:
        raise FiloUploadError(f"historical_video_flag_{checkbox_id}_unreadable") from exc


def _set_active_flag(panel, checkbox_id: str, desired: bool) -> bool:
    """Set one exact checkbox in the active tab; never target hidden duplicate controls."""
    checkbox = panel.locator(f'input[type="checkbox"]#{checkbox_id}')
    if checkbox.count() != 1:
        raise FiloUploadError(f"historical_video_flag_{checkbox_id}_not_unique")
    try:
        current = bool(checkbox.is_checked())
        if current != bool(desired):
            label = panel.locator(f'label[for="{checkbox_id}"]')
            if label.count() == 1 and label.is_visible():
                label.click()
            elif checkbox.is_visible() and checkbox.is_enabled():
                if desired:
                    checkbox.check()
                else:
                    checkbox.uncheck()
            else:
                raise FiloUploadError(f"historical_video_flag_{checkbox_id}_not_interactable")
        actual = bool(checkbox.is_checked())
    except FiloUploadError:
        raise
    except Exception as exc:
        raise FiloUploadError(f"historical_video_flag_{checkbox_id}_could_not_set") from exc

    if actual != bool(desired):
        raise FiloUploadError(f"historical_video_flag_{checkbox_id}_verification_failed")
    return actual


def _read_named_flag(panel, flag_name: str, label_variants: tuple[str, ...]) -> bool | None:
    """Read one label-identified checkbox; never guess when the control is missing or ambiguous."""
    try:
        checkbox, _ = _find_filo_checkbox_by_label(panel, flag_name, label_variants)
        return bool(checkbox.is_checked())
    except FiloUploadError as exc:
        print(f"FILO_HISTORICAL_FLAG_UNAVAILABLE flag={flag_name} error={exc.code}")
        return None
    except Exception as exc:
        print(f"FILO_HISTORICAL_FLAG_UNAVAILABLE flag={flag_name} error={type(exc).__name__}")
        return None


def _set_named_flag(panel, flag_name: str, label_variants: tuple[str, ...], desired: bool) -> bool:
    return _set_filo_checkbox_state(
        panel, flag_name, label_variants, desired_checked=desired
    )


def _read_edit_flags(page, code: str) -> dict[str, object]:
    page.wait_for_function(
        """() => Boolean(
          document.querySelector('.lock-box') ||
          document.querySelector('input[name="title"]')
        )""",
        timeout=30_000,
    )
    lock_box = page.locator(".lock-box")
    if lock_box.count() and lock_box.first.is_visible():
        raise FiloUploadError("historical_video_locked")

    try:
        title = page.locator('input[name="title"]').first.input_value()
        video_code = page.locator('input[name="videoCode"]').first.input_value()
    except Exception as exc:
        raise FiloUploadError("historical_video_identity_unreadable") from exc

    if video_code != code:
        raise FiloUploadError("historical_video_identity_mismatch")

    panel = _active_details_panel(page)
    ownership_control = panel.locator('input[type="checkbox"]#isMadeByMe')
    ownership_count = ownership_control.count()
    if ownership_count > 1:
        raise FiloUploadError("historical_video_flag_isMadeByMe_not_unique")
    ownership_available = ownership_count == 1
    return {
        "videoCode": video_code,
        "title": title,
        "hasComment": _read_active_flag(panel, "hasComment"),
        "madeForKids": _read_active_flag(panel, "madeForKids"),
        "over18": _read_active_flag(panel, "over18"),
        "isMadeByMe": _read_active_flag(panel, "isMadeByMe") if ownership_available else None,
        "ownership_available": ownership_available,
        "allowDownloads": _read_named_flag(page, "downloads", FILO_DOWNLOADS_ENABLED_FLAG_LABELS),
        "canRepublish": _read_named_flag(page, "can_republish", FILO_REPUBLISH_REVENUE_ENABLED_FLAG_LABELS),
    }


def _save_edit_form(page, panel) -> tuple[int | None, bool]:
    save_button = panel.locator("button.saveEditVideo:visible").first
    if not save_button.is_visible() or not save_button.is_enabled():
        raise FiloUploadError("historical_video_save_button_not_ready")

    response_status: int | None = None
    response_observed = False
    try:
        with page.expect_response(
            lambda response: (
                urlparse(response.url).hostname in {"ifilo.net", "www.ifilo.net"}
                and urlparse(response.url).path == "/api/v1/video/edit"
                and response.request.method == "PUT"
            ),
            timeout=30_000,
        ) as response_info:
            save_button.click()

            # Filo explicitly asks for confirmation when an existing video is
            # in its review state. Handle that confirmation without re-uploading.
            confirm = page.get_by_text("ارسال برای تأیید", exact=True).last
            try:
                confirm.wait_for(state="visible", timeout=1_500)
                confirm.click()
            except Exception:
                pass

        response = response_info.value
        response_status = response.status
        response_observed = True
    except Exception:
        # A dropped browser response is not proof that the save failed. The caller
        # reloads the same edit page and verifies the server-persisted checkbox values.
        response_observed = False

    return response_status, response_observed


def repair_one_video(page, item: dict[str, str]) -> dict[str, object]:
    code = item["code"]
    title = item.get("title") or ""
    if not VIDEO_CODE_RE.fullmatch(code):
        raise FiloUploadError("historical_video_code_invalid")

    edit_url = f"{FILO_ORIGIN}/video/edit?c={code}"
    page.goto(edit_url, wait_until="domcontentloaded", timeout=25_000)
    before = _read_edit_flags(page, code)
    if title and not _title_matches(before["title"], title):
        raise FiloUploadError("historical_video_title_mismatch")

    editable_targets = {
        key: expected for key, expected in TARGET_FLAGS.items()
        if before.get(key) is not None
        and (key != "isMadeByMe" or before["ownership_available"])
    }
    changed = any(before[key] is not expected for key, expected in editable_targets.items())
    if not changed:
        complete = all(before.get(key) is expected for key, expected in TARGET_FLAGS.items())
        return {
            "code": code,
            "title": before["title"],
            "status": "already_correct" if complete else "some_flags_unavailable",
            "before": before,
            "after": before,
            "verified": complete,
            "unavailable_flags": [key for key in TARGET_FLAGS if before.get(key) is None],
        }

    panel = _active_details_panel(page)
    for checkbox_id, expected in editable_targets.items():
        if checkbox_id == "allowDownloads":
            _set_named_flag(page, "downloads", FILO_DOWNLOADS_ENABLED_FLAG_LABELS, expected)
        elif checkbox_id == "canRepublish":
            _set_named_flag(page, "can_republish", FILO_REPUBLISH_REVENUE_ENABLED_FLAG_LABELS, expected)
        else:
            _set_active_flag(panel, checkbox_id, expected)

    response_status, response_observed = _save_edit_form(page, panel)

    # Re-open the same video and Details tab; only persisted server state counts.
    page.goto(edit_url, wait_until="domcontentloaded", timeout=25_000)
    after = _read_edit_flags(page, code)
    audience_verified = (
        after["hasComment"] is True
        and after["madeForKids"] is False
        and after["over18"] is False
    )
    ownership_verified = (
        after["ownership_available"]
        and after["isMadeByMe"] is True
    )
    downloads_verified = after.get("allowDownloads") is True
    republish_verified = after.get("canRepublish") is True
    verified = (
        audience_verified and ownership_verified
        and downloads_verified and republish_verified
    )

    if response_observed and response_status is not None and not 200 <= response_status < 400 and not verified:
        status = "save_http_error"
    elif verified:
        status = "corrected_and_verified"
    elif audience_verified and ownership_verified and (not downloads_verified or not republish_verified):
        status = "core_flags_correct_additional_flags_unavailable"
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
        "downloads_verified": downloads_verified,
        "republish_verified": republish_verified,
        "unavailable_flags": [key for key in TARGET_FLAGS if after.get(key) is None],
        "verified": verified,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="affilio_radar/state.json")
    parser.add_argument("--report", default="out/offerchin-filo-history-repair.json")
    parser.add_argument("--max-videos", type=int, default=2500)
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("PLAYWRIGHT_NOT_INSTALLED", file=sys.stderr)
        return 2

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
            "edited separately and reloaded to verify all six requested flags where "
            "the edit form exposes them. Missing or ambiguous controls are reported "
            "as unverified; no upload or publish operation is performed."
        ),
    }
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                locale="fa-IR",
                viewport={"width": 1365, "height": 1000},
            )
            page = context.new_page()
            page.set_default_timeout(15_000)
            try:
                _login(page, username, password)
                page.goto(
                    FILO_ORIGIN + "/my/videos",
                    wait_until="domcontentloaded",
                    timeout=25_000,
                )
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
                        print(f"OFFERCHIN_FILO_HISTORY_PROGRESS {index}/{len(videos)}")
                    time.sleep(0.15)
            finally:
                context.clear_cookies()
                browser.close()
    except Exception as exc:
        report["fatal_error"] = str(getattr(exc, "code", "") or exc)[:300]

    results = report["processed"]
    report["summary"] = {
        "corrected_and_verified": sum(
            item.get("status") == "corrected_and_verified" for item in results
        ),
        "already_correct": sum(
            item.get("status") == "already_correct" for item in results
        ),
        "ownership_unavailable": sum(
            item.get("status") in {"ownership_unavailable", "audience_corrected_ownership_unavailable"}
            for item in results
        ),
        "errors_or_unverified": sum(
            item.get("status") not in {"corrected_and_verified", "already_correct"}
            for item in results
        ),
    }
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        "OFFERCHIN_FILO_HISTORY_REPAIR "
        + json.dumps(report["summary"], ensure_ascii=False)
    )
    return (
        0
        if report.get("authenticated")
        and report["summary"]["errors_or_unverified"] == 0
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())

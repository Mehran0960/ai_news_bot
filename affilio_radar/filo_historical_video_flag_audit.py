#!/usr/bin/env python3
"""Read-only discovery of Filo's existing-video edit controls for OfferChin."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from filo_uploader import (  # noqa: E402
    FILO_ORIGIN,
    FILO_MY_VIDEOS_PATH,
    _login,
    _safe_video_links,
)


EDIT_WORDS = re.compile(r"ویرایش|edit|مدیریت|تنظیمات", re.I)


def visible_controls(page) -> list[dict]:
    return page.locator("a,button,[role='button'],input[type='button'],input[type='submit']").evaluate_all(
        """nodes => nodes.map((el, index) => {
          const r = el.getBoundingClientRect(), s = getComputedStyle(el);
          const visible = Boolean(r.width && r.height) &&
            s.visibility !== 'hidden' && s.display !== 'none';
          return {
            index,
            tag: el.tagName.toLowerCase(),
            text: String(el.innerText || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
            aria: String(el.getAttribute('aria-label') || ''),
            title: String(el.getAttribute('title') || ''),
            href: el.href ? el.href.split('?')[0] : '',
            visible,
            disabled: Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true'
          };
        }).filter(x => x.visible)"""
    )


def page_fields(page) -> dict:
    return page.locator("input,textarea,select").evaluate_all(
        """nodes => nodes.map((el, index) => {
          const r = el.getBoundingClientRect(), s = getComputedStyle(el);
          const labels = Array.from(el.labels || []).map(x =>
            String(x.innerText || x.textContent || '').trim().replace(/\\s+/g, ' '));
          return {
            index, tag: el.tagName.toLowerCase(), type: String(el.type || ''),
            id: String(el.id || ''), name: String(el.name || ''),
            checked: el.type === 'checkbox' ? Boolean(el.checked) : null,
            labels, aria: String(el.getAttribute('aria-label') || ''),
            visible: Boolean(r.width && r.height) && s.visibility !== 'hidden' && s.display !== 'none'
          };
        })"""
    )


def collect_video_links(page) -> list[dict]:
    found: dict[str, dict] = {}
    for step in range(35):
        for item in _safe_video_links(page):
            found[item["href"]] = item
        before = len(found)
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(450)
        for item in _safe_video_links(page):
            found[item["href"]] = item
        if len(found) == before and step >= 4:
            break
    return list(found.values())


def main() -> int:
    username = os.environ.get("FILO_USER", "").strip()
    password = os.environ.get("FILO_PASS", "").strip()
    if not username or not password:
        raise SystemExit("FILO_CREDENTIALS_MISSING")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="fa-IR", viewport={"width": 1365, "height": 1000})
        page = context.new_page()
        page.set_default_timeout(12000)
        _login(page, username, password)
        page.goto(FILO_ORIGIN + FILO_MY_VIDEOS_PATH, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(900)
        list_controls = visible_controls(page)
        videos = collect_video_links(page)
        print("FILO_HISTORICAL_LIST " + json.dumps({
            "count": len(videos),
            "list_url": page.url.split("?")[0],
            "controls": [x for x in list_controls if EDIT_WORDS.search(" ".join([x["text"], x["aria"], x["title"], x["href"]]))][:80],
            "first_video_urls": [x["href"] for x in videos[:10]],
        }, ensure_ascii=False))

        results = []
        for index, item in enumerate(videos, 1):
            url = item["href"]
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(250)
                controls = visible_controls(page)
                edit_controls = [
                    x for x in controls
                    if EDIT_WORDS.search(" ".join([x["text"], x["aria"], x["title"], x["href"]]))
                ]
                row = {
                    "n": index,
                    "url": url,
                    "title": item.get("text", ""),
                    "page_title": page.title()[:160],
                    "edit_controls": edit_controls[:30],
                    "checkboxes": [x for x in page_fields(page) if x["type"] == "checkbox"][:30],
                }

                # Follow only an explicit edit link/button. This audit never clicks Save,
                # Publish, Delete, or any other mutating control.
                edit_href = next((x["href"] for x in edit_controls if x.get("href")), "")
                if edit_href.startswith(FILO_ORIGIN + "/"):
                    page.goto(edit_href, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(250)
                    row["edit_page"] = page.url.split("?")[0]
                    row["edit_page_title"] = page.title()[:160]
                    row["edit_page_checkboxes"] = [
                        x for x in page_fields(page) if x["type"] == "checkbox"
                    ][:40]
                    row["edit_page_controls"] = visible_controls(page)[:100]
                results.append(row)
                print("FILO_VIDEO_AUDIT " + json.dumps(row, ensure_ascii=False))
            except Exception as exc:
                row = {"n": index, "url": url, "error": type(exc).__name__}
                results.append(row)
                print("FILO_VIDEO_AUDIT " + json.dumps(row, ensure_ascii=False))

        print("FILO_HISTORICAL_AUDIT_SUMMARY " + json.dumps({
            "discovered": len(videos),
            "inspected": len(results),
            "with_edit_controls": sum(bool(x.get("edit_controls")) for x in results),
            "with_edit_page": sum(bool(x.get("edit_page")) for x in results),
            "with_ownership_checkbox": sum(
                any("madebyme" in (c.get("id", "") + c.get("name", "")).lower()
                    or any("تولید ویدئو توسط خودم" in label for label in c.get("labels", []))
                    for c in (x.get("edit_page_checkboxes") or []))
                for x in results
            ),
        }, ensure_ascii=False))
        context.clear_cookies()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

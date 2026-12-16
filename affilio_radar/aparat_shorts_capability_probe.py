#!/usr/bin/env python3
"""Read-only probe for the authenticated Aparat Shortcut dashboard.

Only navigates dashboard pages and reads visible labels/links. It never submits a
Shortcut request, uploads a video, clicks a publish control, or changes settings.
Cookies and page content are never printed or persisted.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from aparat_uploader import _cookie_header

SHORTCUT_RE = re.compile(r"shortcut|شورت[\u200c\s-]*کات", re.I)
REQUEST_RE = re.compile(r"درخواست\s*جدید|new\s*request", re.I)
PUBLISH_RE = re.compile(r"انتشار\s*مستقیم|publish\s*directly", re.I)
LOGIN_RE = re.compile(r"ورود به حساب|شماره موبایل|رمز عبور|sign in|log in", re.I)
MONETIZATION_RE = re.compile(r"درآمدزایی|کسب درآمد|monetiz", re.I)
COOKIE_ATTRIBUTES = {"path", "domain", "expires", "max-age", "secure", "httponly", "samesite"}


class ProbeFailure(RuntimeError):
    def __init__(self, stage: str, error_type: str):
        self.stage = stage
        self.error_type = error_type
        super().__init__(stage)


def parse_aparat_cookies(raw: str) -> list[dict]:
    """Parse cookie pairs without SimpleCookie's stricter Set-Cookie grammar."""
    normalized = _cookie_header({"APARAT_COOKIE_HEADER": raw}).strip()
    if normalized.lower().startswith("cookie:"):
        normalized = normalized.split(":", 1)[1].strip()
    cookies = []
    for part in normalized.split(";"):
        name, separator, value = part.strip().partition("=")
        if not separator or not name.strip():
            continue
        name = name.strip()
        value = value.strip().strip('"')
        if name.lower() in COOKIE_ATTRIBUTES or not value:
            continue
        cookies.append({
            "name": name,
            "value": value,
            "domain": ".aparat.com",
            "path": "/",
            "secure": True,
            "httpOnly": name.lower() == "authv1",
            "sameSite": "Lax",
        })
    if not any(item["name"].lower() == "authv1" for item in cookies):
        raise ValueError("authv1_cookie_not_parsed")
    return cookies


def inspect_shortcut_surface(url: str, body_text: str, links: list[dict], button_labels: list[str]) -> dict:
    parsed = urlsplit(url)
    same_site = parsed.scheme == "https" and (
        parsed.hostname == "aparat.com" or (parsed.hostname or "").endswith(".aparat.com")
    )
    logged_out = bool(LOGIN_RE.search(url) or LOGIN_RE.search(body_text[:5000]))
    shortcut_links = [item for item in links if SHORTCUT_RE.search(
        str(item.get("text", "")) + " " + str(item.get("href", "")))]
    labels = " ".join(str(label) for label in button_labels)
    return {
        "authenticated_aparat_page": bool(same_site and not logged_out),
        "shortcut_surface_detected": bool(shortcut_links or SHORTCUT_RE.search(body_text)),
        "shortcut_navigation_link_found": bool(shortcut_links),
        "new_request_control_visible": bool(REQUEST_RE.search(labels) or REQUEST_RE.search(body_text)),
        "direct_publish_control_visible": bool(PUBLISH_RE.search(labels) or PUBLISH_RE.search(body_text)),
        "monetization_reference_visible": bool(MONETIZATION_RE.search(body_text)),
    }


def _visible_button_labels(page) -> list[str]:
    return page.locator("button, [role='button']").evaluate_all(
        "(nodes) => nodes.filter((node) => { const r=node.getBoundingClientRect(); "
        "return r.width > 0 && r.height > 0; }).map((node) => "
        "(node.innerText || node.getAttribute('aria-label') || '').trim()).filter(Boolean)"
    )


def run_probe(cookie_header: str) -> dict:
    try:
        cookies = parse_aparat_cookies(cookie_header)
    except Exception as exc:
        raise ProbeFailure("cookie_parse", type(exc).__name__) from None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise ProbeFailure("playwright_import", "ImportError") from None

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(locale="fa-IR")
                context.add_cookies(cookies)
                page = context.new_page()
                page.goto("https://www.aparat.com/dashboard", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1800)
                body = page.locator("body").inner_text(timeout=15000)
                links = page.locator("a").evaluate_all(
                    "(nodes) => nodes.map((node) => ({text:(node.innerText || '').trim(), href:node.href}))"
                )
                initial = inspect_shortcut_surface(page.url, body, links, _visible_button_labels(page))
                shortcut_link = next(
                    (
                        item.get("href")
                        for item in links
                        if SHORTCUT_RE.search(
                            str(item.get("text", "")) + " " + str(item.get("href", ""))
                        )
                    ),
                    None,
                )
                shortcut = initial
                if shortcut_link:
                    target = urljoin(page.url, str(shortcut_link))
                    parts = urlsplit(target)
                    if parts.scheme == "https" and (
                        parts.hostname == "aparat.com" or (parts.hostname or "").endswith(".aparat.com")
                    ):
                        page.goto(target, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(1800)
                        body = page.locator("body").inner_text(timeout=15000)
                        links = page.locator("a").evaluate_all(
                            "(nodes) => nodes.map((node) => ({text:(node.innerText || '').trim(), href:node.href}))"
                        )
                        shortcut = inspect_shortcut_surface(
                            page.url, body, links, _visible_button_labels(page)
                        )
            finally:
                browser.close()
    except ProbeFailure:
        raise
    except Exception as exc:
        raise ProbeFailure("dashboard_read", type(exc).__name__) from None

    return {
        "probe": "read_only_aparat_shortcut_capability",
        "actions_performed": ["open_dashboard", "read_navigation", "open_shortcut_page_if_linked"],
        "publish_or_upload_attempted": False,
        "request_submitted": False,
        "dashboard": initial,
        "shortcut_page": shortcut,
        "interpretation": (
            "shortcut_ui_exposed_manual_publish_control"
            if shortcut["shortcut_surface_detected"] and shortcut["direct_publish_control_visible"]
            else "shortcut_ui_detected_but_manual_publish_control_not_confirmed"
            if shortcut["shortcut_surface_detected"]
            else "shortcut_not_visible_or_account_not_eligible"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()
    try:
        result = run_probe(os.environ.get("APARAT_COOKIE_HEADER", ""))
    except ProbeFailure as exc:
        result = {
            "probe": "read_only_aparat_shortcut_capability",
            "status": "probe_failed",
            "failure_stage": exc.stage,
            "error_type": exc.error_type,
            "publish_or_upload_attempted": False,
            "request_submitted": False,
        }
    except Exception as exc:
        result = {
            "probe": "read_only_aparat_shortcut_capability",
            "status": "probe_failed",
            "failure_stage": "unexpected",
            "error_type": type(exc).__name__,
            "publish_or_upload_attempted": False,
            "request_submitted": False,
        }
    output = json.dumps(result, ensure_ascii=False, sort_keys=True)
    print(output)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(output + "\n", encoding="utf-8")
    return 0 if result.get("status") != "probe_failed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

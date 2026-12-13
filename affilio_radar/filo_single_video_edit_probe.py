#!/usr/bin/env python3
"""Inspect the real edit form for one already-published OfferChin Filo video."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parent
PROJECT_ROOT=ROOT.parent
sys.path.insert(0,str(ROOT))
from filo_uploader import FILO_ORIGIN,FILO_UPLOAD_PATH,_login  # noqa: E402

VIDEO_CODE_RE=re.compile(r"^[A-Za-z0-9_-]{5,40}$")
CARD_TAB_PATTERN=re.compile(r"^(?:(?:اضافه|افزودن)\s+کردن\s+کارت|افزودن\s+کارت)$",re.I)
CARD_TERMS=re.compile(r"کارت|پیشنهاد|دنبال|follow|suggest",re.I)


def controls(page):
    return page.locator("a,button,[role='tab'],[role='button'],input[type='button'],input[type='submit']").evaluate_all(
        """nodes => nodes.map((el,index) => {
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          const visible=Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none';
          return {index,tag:el.tagName.toLowerCase(),text:String(el.innerText||el.value||'').trim().replace(/\\s+/g,' ').slice(0,100),
            aria:String(el.getAttribute('aria-label')||''),title:String(el.getAttribute('title')||''),
            href:el.href?el.href.split('?')[0]:'',visible,disabled:Boolean(el.disabled)||el.getAttribute('aria-disabled')==='true'};
        }).filter(x=>x.visible)"""
    )


def fields(page):
    return page.locator("input,textarea,select").evaluate_all(
        """nodes=>nodes.map((el,index)=>{
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          return {index,tag:el.tagName.toLowerCase(),type:String(el.type||''),id:String(el.id||''),name:String(el.name||''),
            checked:el.type==='checkbox'?Boolean(el.checked):null,
            labels:Array.from(el.labels||[]).map(x=>String(x.innerText||x.textContent||'').trim().replace(/\\s+/g,' ')),
            aria:String(el.getAttribute('aria-label')||''),
            visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none'};
        })"""
    )


def inspect_card_tab_read_only(page):
    """Open only the explicit 'Add card' tab and inspect it; never add or save a card."""
    visible = controls(page)
    candidates = [
        item for item in visible
        if CARD_TAB_PATTERN.fullmatch(re.sub(r"\s+", " ", str(item.get("text") or "")).strip())
    ]
    if len(candidates) != 1:
        return {
            "detected": bool(candidates),
            "opened": False,
            "reason": "card_tab_not_unique",
            "candidate_count": len(candidates),
            "card_related_controls": [
                item for item in visible
                if CARD_TERMS.search(" ".join([
                    str(item.get("text") or ""), str(item.get("aria") or ""),
                    str(item.get("title") or "")
                ]))
            ][:40],
            "read_only": True,
            "card_saved": False,
        }

    candidate = candidates[0]
    selector = "a,button,[role='tab'],[role='button'],input[type='button'],input[type='submit']"
    locator = page.locator(selector).nth(candidate["index"])
    if not locator.is_visible() or not locator.is_enabled():
        return {
            "detected": True, "opened": False,
            "reason": "card_tab_not_interactable",
            "read_only": True, "card_saved": False,
        }

    locator.click()
    page.wait_for_timeout(500)
    body = page.locator("body").inner_text(timeout=5000)
    card_lines = [
        line.strip() for line in body.splitlines()
        if line.strip() and CARD_TERMS.search(line)
    ]
    card_controls = [
        item for item in controls(page)
        if CARD_TERMS.search(" ".join([
            str(item.get("text") or ""), str(item.get("aria") or ""),
            str(item.get("title") or "")
        ]))
    ]
    card_fields = [
        item for item in fields(page)
        if item.get("type") in {"checkbox", "radio"} or
           item.get("tag") == "select"
    ]
    return {
        "detected": True,
        "opened": True,
        "tab": candidate,
        "card_related_text": card_lines[:80],
        "card_related_controls": card_controls[:80],
        "card_fields": card_fields[:40],
        "read_only": True,
        "card_saved": False,
        "publish_clicked": False,
    }


def first_state_video_url():
    state_path=PROJECT_ROOT/"affilio_radar"/"state.json"
    payload=json.loads(state_path.read_text(encoding="utf-8"))
    rows=payload.get("published") if isinstance(payload.get("published"),dict) else {}
    for product_id,row in rows.items():
        if isinstance(row,dict):
            url=str(row.get("filo_video_url") or "").strip()
            if url.startswith(FILO_ORIGIN+"/v/") or url.startswith(FILO_ORIGIN+"/video/"):
                return str(product_id),url
    raise RuntimeError("no_historical_filo_video_url_in_state")


def main():
    username=os.environ.get("FILO_USER","").strip()
    password=os.environ.get("FILO_PASS","").strip()
    if not username or not password:
        raise SystemExit("FILO_CREDENTIALS_MISSING")
    product_id,video_url=first_state_video_url()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(locale="fa-IR",viewport={"width":1365,"height":1000})
        page=context.new_page()
        page.set_default_timeout(12000)
        _login(page,username,password)

        # Inspect the normal upload page before selecting or uploading any media.
        page.goto(FILO_ORIGIN+FILO_UPLOAD_PATH,wait_until="domcontentloaded",timeout=25000)
        page.wait_for_timeout(700)
        upload_form={"url":page.url.split("?")[0],"title":page.title()[:160],
                     "card_related_controls":[
                         item for item in controls(page)
                         if CARD_TERMS.search(" ".join([
                             str(item.get("text") or ""),str(item.get("aria") or ""),
                             str(item.get("title") or "")
                         ]))
                     ][:60]}
        print("FILO_UPLOAD_FORM_PROBE "+json.dumps(upload_form,ensure_ascii=False))
        upload_card_probe=inspect_card_tab_read_only(page)
        print("FILO_UPLOAD_CARD_TAB_PROBE "+json.dumps(upload_card_probe,ensure_ascii=False))

        # Use the known Filo edit route directly; the public watch page may not
        # expose an edit control even when the account can edit the video.
        video_code=video_url.rstrip("/").rsplit("/",1)[-1].split("?",1)[0]
        if not VIDEO_CODE_RE.fullmatch(video_code):
            raise RuntimeError("historical_video_code_invalid")
        edit_url=f"{FILO_ORIGIN}/video/edit?c={video_code}"
        page.goto(edit_url,wait_until="domcontentloaded",timeout=25000)
        page.wait_for_timeout(700)
        form={"product_id":product_id,"video_code":video_code,
              "url":page.url.split("?")[0],"title":page.title()[:160],
              "fields":fields(page),"controls":controls(page)[:120]}
        print("FILO_EDIT_PROBE_FORM "+json.dumps(form,ensure_ascii=False))
        card_probe=inspect_card_tab_read_only(page)
        print("FILO_CARD_TAB_PROBE "+json.dumps(card_probe,ensure_ascii=False))
        context.clear_cookies()
        browser.close()


if __name__=="__main__":
    main()

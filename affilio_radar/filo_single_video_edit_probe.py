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
from filo_uploader import FILO_ORIGIN,FILO_MY_VIDEOS_PATH,_login,_safe_video_links  # noqa: E402

EDIT_WORDS=re.compile(r"ویرایش|edit|مدیریت|تنظیمات",re.I)


def controls(page):
    return page.locator("a,button,[role='button'],input[type='button'],input[type='submit']").evaluate_all(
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
        page.goto(FILO_ORIGIN+FILO_MY_VIDEOS_PATH,wait_until="domcontentloaded",timeout=30000)
        page.wait_for_timeout(500)
        list_urls=_safe_video_links(page)
        list_edit=[x for x in controls(page) if EDIT_WORDS.search(" ".join([x["text"],x["aria"],x["title"],x["href"]]))]
        print("FILO_EDIT_PROBE_LIST "+json.dumps({
            "video_count_on_first_list_view":len(list_urls),
            "first_video_urls":[x["href"] for x in list_urls[:8]],
            "edit_controls":list_edit[:30]
        },ensure_ascii=False))
        page.goto(video_url,wait_until="domcontentloaded",timeout=25000)
        page.wait_for_timeout(500)
        detail_controls=controls(page)
        edit_controls=[x for x in detail_controls if EDIT_WORDS.search(" ".join([x["text"],x["aria"],x["title"],x["href"]]))]
        row={"product_id":product_id,"video_url":video_url,"detail_url":page.url.split("?")[0],
             "title":page.title()[:160],"edit_controls":edit_controls[:40],"checkboxes":[x for x in fields(page) if x["type"]=="checkbox"]}
        print("FILO_EDIT_PROBE_DETAIL "+json.dumps(row,ensure_ascii=False))

        # Open only an explicit and unique edit control; never save, publish, or delete.
        if len(edit_controls)==1:
            control=edit_controls[0]
            if control.get("href","").startswith(FILO_ORIGIN+"/"):
                page.goto(control["href"],wait_until="domcontentloaded",timeout=25000)
            else:
                locator=page.locator("a,button,[role='button'],input[type='button'],input[type='submit']").nth(control["index"])
                if locator.is_visible() and locator.is_enabled():
                    locator.click()
            page.wait_for_timeout(500)
            form={"url":page.url.split("?")[0],"title":page.title()[:160],
                  "fields":fields(page),"controls":controls(page)[:120]}
            print("FILO_EDIT_PROBE_FORM "+json.dumps(form,ensure_ascii=False))
        else:
            print("FILO_EDIT_PROBE_FORM "+json.dumps({
                "opened":False,"reason":"no_unique_explicit_edit_control",
                "edit_control_count":len(edit_controls)
            },ensure_ascii=False))
        context.clear_cookies()
        browser.close()


if __name__=="__main__":
    main()

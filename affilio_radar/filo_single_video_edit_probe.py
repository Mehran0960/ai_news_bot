#!/usr/bin/env python3
"""Inspect the real edit form for one already-published OfferChin Filo video."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

ROOT=Path(__file__).resolve().parent
PROJECT_ROOT=ROOT.parent
sys.path.insert(0,str(ROOT))
from filo_uploader import FILO_ORIGIN,FILO_UPLOAD_PATH,_login  # noqa: E402

VIDEO_CODE_RE=re.compile(r"^[A-Za-z0-9_-]{5,40}$")
CARD_TAB_PATTERN=re.compile(r"^(?:(?:اضافه|افزودن)\s+کردن\s+کارت|افزودن\s+کارت)$",re.I)
CARD_TERMS=re.compile(r"کارت|پیشنهاد|دنبال|follow|suggest",re.I)
CARD_ASSET_PATTERN=re.compile(
    r"(?:(?:پیشنهاد|دنبال).{0,100}کارت|کارت.{0,100}(?:پیشنهاد|دنبال)|"
    r"(?:video|end|follow|suggest)[\w$-]{0,30}card|card[\w$-]{0,30}(?:video|follow|suggest)|"
    r"add-video-box|openAddSuggestVideo|chose-video|suggest-set-card|setTimesuggestVido|deletCardRow)",
    re.I,
)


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




def extract_card_schema_hits(source, tokens, max_hits=14):
    """Return bounded source windows around card construction, selection and save handlers."""
    hits=[]
    for token in tokens:
        offset=0
        while len(hits)<max_hits:
            offset=source.find(token,offset)
            if offset<0:
                break
            left=max(0,offset-1100)
            right=min(len(source),offset+len(token)+2400)
            hits.append({
                "token":token,
                "snippet":re.sub(r"\\s+"," ",source[left:right]).strip()[:3600],
            })
            offset+=len(token)
        if len(hits)>=max_hits:
            break
    return hits


def summarize_video_card_model(video):
    """Expose only allowlisted card/model fields; never emit the full edit payload."""
    if not isinstance(video,dict):
        return None
    cards=video.get("cards") if isinstance(video.get("cards"),list) else []
    card_rows=[]
    for card in cards[:5]:
        if not isinstance(card,dict):
            card_rows.append({"invalid_card_type":type(card).__name__})
            continue
        value=card.get("data")
        data_summary=value
        if isinstance(value,dict):
            data_summary={
                "keys":[key for key in ("video_code","videoCode","title","duration","status_id","image_path") if key in value],
                "video_code":str(value.get("video_code") or value.get("videoCode") or "")[:60],
                "title":str(value.get("title") or "")[:180],
            }
        elif isinstance(value,str):
            data_summary=value[:100]
        else:
            data_summary=None if value is None else type(value).__name__
        card_rows.append({
            "keys":[key for key in ("type","startTime","data","position") if key in card],
            "type":str(card.get("type") or ""),
            "start_time":card.get("startTime") if isinstance(card.get("startTime"),list) else None,
            "position":card.get("position"),
            "data_type":"dict" if isinstance(value,dict) else type(value).__name__,
            "data":data_summary,
        })
    return {
        "video_keys":[key for key in ("video_code","videoCode","title","duration","status_id","cards","jost_save_cards") if key in video],
        "video_code":str(video.get("video_code") or video.get("videoCode") or "")[:60],
        "title":str(video.get("title") or "")[:180],
        "duration":video.get("duration"),
        "status_id":video.get("status_id"),
        "card_count":len(cards) if isinstance(video.get("cards"),list) else None,
        "cards":card_rows,
        "jost_save_cards":video.get("jost_save_cards"),
    }


def inspect_card_asset_scripts_read_only(page):
    """Read same-origin JavaScript assets and return only card-related code snippets."""
    sources = page.evaluate(
        """() => Array.from(new Set(
            performance.getEntriesByType('resource').map(entry => String(entry.name || ''))
              .filter(url => {
                try {
                  const parsed = new URL(url);
                  return parsed.hostname === 'ifilo.net' &&
                    /\\.js(?:$|\\?)/i.test(parsed.pathname);
                } catch { return false; }
              })
        )).slice(0, 60)"""
    )
    snippets = []
    matched_assets = []
    schema_assets = []
    checked = 0
    schema_patterns = [
        "function Rt", "function Ht", "function Wt", "cards.push",
        "startTime:[", "jost_save_cards", "axios({method:", 
        "selectedVideo", "/api/v1/my/videos",
    ]
    for raw_url in sources:
        url = urljoin(page.url, raw_url)
        host = urlparse(url).hostname or ""
        if host not in {"ifilo.net", "www.ifilo.net"} and not host.endswith(".ifilo.net"):
            continue
        checked += 1
        try:
            response = page.request.get(url, timeout=8_000)
            if not response.ok:
                continue
            source = response.text()
        except Exception:
            continue
        matches = list(CARD_ASSET_PATTERN.finditer(source))
        pathname = urlparse(url).path
        schema_hits = []
        if re.search(r"(?:EditVideo-|VideoSelector-)", pathname, re.I):
            schema_hits = extract_card_schema_hits(source, schema_patterns, max_hits=14)
            if schema_hits:
                schema_assets.append({"url": pathname, "schema_hits": schema_hits})
        if not matches and not schema_hits:
            continue
        matched_assets.append(url.split("?", 1)[0])
        for match in matches[:5]:
            start = max(0, match.start() - 140)
            end = min(len(source), match.end() + 180)
            snippet = re.sub(r"\\s+", " ", source[start:end]).strip()
            if snippet and snippet not in snippets:
                snippets.append(snippet)
            if len(snippets) >= 30:
                break
    return {
        "script_sources_seen": len(sources),
        "script_hosts": sorted({urlparse(urljoin(page.url, raw)).hostname or "" for raw in sources}),
        "filo_subdomain_scripts_checked": checked,
        "matched_assets": matched_assets[:20],
        "card_code_snippets": snippets[:30],
        "schema_assets": schema_assets[:8],
        "read_only": True,
    }


def visible_exact_text_targets(page, labels):
    """Find visible leaf-ish elements whose own rendered text exactly matches a label."""
    return page.locator("body *").evaluate_all(
        """(nodes, labels) => nodes.map((el,index) => {
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          const visible=Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none';
          const text=String(el.innerText||'').trim().replace(/\\s+/g,' ');
          const childMatches=Array.from(el.children||[]).some(child =>
            String(child.innerText||'').trim().replace(/\\s+/g,' ')===text);
          return {index,tag:el.tagName.toLowerCase(),text,visible,childMatches,
            role:String(el.getAttribute('role')||''),className:String(el.className||'').slice(0,120)};
        }).filter(x=>x.visible && labels.includes(x.text) && !x.childMatches)""",
        labels
    )


def inspect_card_tab_read_only(page):
    """Navigate only the explicit details/card tabs and inspect; never save or publish."""
    details_targets=visible_exact_text_targets(page, ["اطلاعات تکمیلی"])
    if len(details_targets)==1:
        target=details_targets[0]
        page.locator("body *").nth(target["index"]).click()
        page.wait_for_timeout(350)
    elif len(details_targets)>1:
        return {
            "detected": False, "opened": False,
            "reason": "details_tab_not_unique",
            "details_candidate_count": len(details_targets),
            "read_only": True, "card_saved": False,
        }

    card_targets=visible_exact_text_targets(page, [
        "اضافه کردن کارت", "افزودن کارت", "اضافه کردن کارت/پیشنهاد دنبال کردن"
    ])
    if len(card_targets)!=1:
        body=page.locator("body").inner_text(timeout=5000)
        related=[line.strip() for line in body.splitlines()
                 if line.strip() and CARD_TERMS.search(line)]
        return {
            "detected": bool(card_targets),
            "opened": False,
            "reason": "card_tab_not_unique",
            "candidate_count": len(card_targets),
            "card_related_visible_text": related[:80],
            "visible_tab_targets": visible_exact_text_targets(page, [
                "ویرایش ویدیو", "ویرایش ویدئو", "اطلاعات تکمیلی",
                "اضافه کردن کارت", "افزودن کارت"
            ])[:40],
            "read_only": True,
            "card_saved": False,
            "publish_clicked": False,
        }

    candidate=card_targets[0]
    page.locator("body *").nth(candidate["index"]).click()
    page.wait_for_timeout(500)
    body=page.locator("body").inner_text(timeout=5000)
    card_lines=[line.strip() for line in body.splitlines()
                if line.strip() and CARD_TERMS.search(line)]
    button_details=page.locator("button").evaluate_all(
        """nodes => nodes.filter(el =>
            String(el.innerText||'').trim().replace(/\\s+/g,' ') === 'اضافه کردن کارت/پیشنهاد دنبال کردن'
        ).map(el => ({
            text:String(el.innerText||'').trim().replace(/\\s+/g,' '),
            outerHTML:el.outerHTML.slice(0,2500),
            attributes:Array.from(el.attributes||[]).map(a=>({name:a.name,value:a.value})),
            parentHTML:String(el.parentElement&&el.parentElement.outerHTML||'').slice(0,4500)
        })).slice(0,3)"""
    )
    asset_probe=inspect_card_asset_scripts_read_only(page)

    # Guard all write methods, plus suspicious GET endpoints that look like mutations.
    blocked_requests=[]
    def _block_card_writes(route):
        request=route.request
        method=str(request.method or "GET").upper()
        request_path=urlparse(request.url).path
        suspicious_get=(method=="GET" and "/api/" in request_path and
                        re.search(r"(?:add|create|save|update|edit|delete|remove|store)",request_path,re.I))
        read_only_post = method == "POST" and request_path == "/api/v1/my/videos"
        if (method not in {"GET","HEAD","OPTIONS"} and not read_only_post) or suspicious_get:
            blocked_requests.append({"method":method,"path":request_path})
            route.abort()
        else:
            route.continue_()
    page.route("**/*",_block_card_writes)

    add_button=page.locator("#addCardFollowBtn")
    add_button_count=add_button.count()
    add_button_clicked=False
    add_button_error=None
    if add_button_count==1 and add_button.is_visible() and add_button.is_enabled():
        try:
            add_button.click(timeout=5000)
            add_button_clicked=True
            page.wait_for_timeout(700)
        except Exception as error:
            add_button_error=type(error).__name__

    after_click_body=page.locator("body").inner_text(timeout=5000)
    after_click_lines=[line.strip() for line in after_click_body.splitlines() if line.strip()]
    first_dialog_probe=page.locator(
        '[role="dialog"],[role="menu"],[class*="modal"],[class*="Modal"],[class*="dialog"],[class*="Dialog"]'
    ).evaluate_all(
        """nodes => nodes.map(el => {
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          return {tag:el.tagName.toLowerCase(),text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,700),
            visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none',
            className:String(el.className||'').slice(0,160)}
        }).filter(x=>x.visible).slice(0,20)"""
    )

    # Inspect the modal's nested "Add card" action under the same network write guard.
    nested_add=page.locator("button").filter(has_text=re.compile(r"^\s*اضافه کردن کارت\s*$"))
    nested_add_count=nested_add.count()
    nested_add_clicked=False
    nested_add_error=None
    if nested_add_count==1 and nested_add.first.is_visible() and nested_add.first.is_enabled():
        try:
            nested_add.first.click(timeout=5000)
            nested_add_clicked=True
            page.wait_for_timeout(700)
        except Exception as error:
            nested_add_error=type(error).__name__

    after_nested_body=page.locator("body").inner_text(timeout=5000)
    after_nested_lines=[line.strip() for line in after_nested_body.splitlines() if line.strip()]
    nested_dialog_probe=page.locator(
        '[role="dialog"],[role="menu"],[class*="modal"],[class*="Modal"],[class*="dialog"],[class*="Dialog"]'
    ).evaluate_all(
        """nodes => nodes.map(el => {
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          return {tag:el.tagName.toLowerCase(),text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,900),
            visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none',
            className:String(el.className||'').slice(0,160)}
        }).filter(x=>x.visible).slice(0,25)"""
    )

    def _card_modal_fields():
        return page.locator(".add-card-modal").evaluate_all(
            """roots => roots.slice(0,3).map(root => ({
              text:String(root.innerText||'').trim().replace(/\\s+/g,' ').slice(0,1200),
              fields:Array.from(root.querySelectorAll('input,select,textarea')).map((el,index)=>({
                index,tag:el.tagName.toLowerCase(),type:String(el.type||''),id:String(el.id||''),
                name:String(el.name||''),value:String(el.value||''),placeholder:String(el.placeholder||''),
                visible:(()=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none'})(),
                options:el.tagName.toLowerCase()==='select'?Array.from(el.options||[]).map(o=>({
                  value:o.value,text:String(o.textContent||'').trim(),selected:Boolean(o.selected),disabled:Boolean(o.disabled)
                })):[],
                parentText:String(el.parentElement&&el.parentElement.innerText||'').trim().replace(/\\s+/g,' ').slice(0,220),
                parentHTML:String(el.parentElement&&el.parentElement.outerHTML||'').slice(0,1200),
                outerHTML:el.outerHTML.slice(0,1200)
              })),
              buttons:Array.from(root.querySelectorAll('button')).map((el,index)=>({
                index,text:String(el.innerText||'').trim().replace(/\\s+/g,' '),
                id:String(el.id||''),disabled:Boolean(el.disabled),outerHTML:el.outerHTML.slice(0,1000)
              }))
            }))"""
        )

    modal_fields_before_type_change=_card_modal_fields()
    follow_type_change={"attempted":False,"changed":False,"error":None,"select_index":None}
    select_count=page.locator(".add-card-modal select").count()
    for select_index in range(select_count):
        candidate_select=page.locator(".add-card-modal select").nth(select_index)
        option_texts=candidate_select.locator("option").all_text_contents()
        if any("دنبال کردن" in str(label) for label in option_texts):
            follow_type_change["attempted"]=True
            follow_type_change["select_index"]=select_index
            try:
                candidate_select.select_option(label="دنبال کردن",timeout=5000)
                follow_type_change["changed"]=True
                page.wait_for_timeout(450)
            except Exception as error:
                follow_type_change["error"]=type(error).__name__
            break
    modal_fields_follow_type=_card_modal_fields()

    video_type_change={"attempted":False,"changed":False,"error":None,"select_index":None}
    current_type_selects=page.locator(".add-card-modal select")
    for select_index in range(current_type_selects.count()):
        candidate_select=current_type_selects.nth(select_index)
        option_texts=candidate_select.locator("option").all_text_contents()
        if any("ویدیو" in str(label) for label in option_texts) and any("دنبال کردن" in str(label) for label in option_texts):
            video_type_change["attempted"]=True
            video_type_change["select_index"]=select_index
            try:
                candidate_select.select_option(label="ویدیو",timeout=5000)
                video_type_change["changed"]=True
                page.wait_for_timeout(500)
            except Exception as error:
                video_type_change["error"]=type(error).__name__
            break

    modal_fields_video_type=_card_modal_fields()
    # Use the smallest positive offset so short existing videos remain eligible.
    # This is only a temporary unsaved form value in the read-only diagnostic.
    time_inputs=page.locator(".add-card-modal .time-box input")
    local_time_probe={"input_count":time_inputs.count(),"attempted":False,"values_before":[],"values_after":[],"error":None}
    if local_time_probe["input_count"]==3:
        local_time_probe["values_before"]=[time_inputs.nth(i).input_value() for i in range(3)]
        try:
            for index,value in enumerate(["0","0","1"]):
                time_inputs.nth(index).fill(value)
            local_time_probe["attempted"]=True
            local_time_probe["values_after"]=[time_inputs.nth(i).input_value() for i in range(3)]
        except Exception as error:
            local_time_probe["error"]=type(error).__name__

    video_picker=page.locator("#openAddSuggestVideo")
    video_picker_count=video_picker.count()
    video_picker_visible=video_picker_count==1 and video_picker.is_visible()
    video_picker_clicked=False
    video_picker_error=None
    picker_network_events=[]

    def _record_picker_request(request):
        parsed=urlparse(request.url)
        if parsed.hostname not in {"ifilo.net","www.ifilo.net"}:
            return
        if request.resource_type not in {"xhr","fetch"}:
            return
        picker_network_events.append({
            "event":"request","method":request.method,
            "path":parsed.path,"resource_type":request.resource_type
        })

    def _record_picker_response(response):
        parsed=urlparse(response.url)
        if parsed.hostname not in {"ifilo.net","www.ifilo.net"}:
            return
        request=response.request
        if request.resource_type not in {"xhr","fetch"}:
            return
        try:
            headers=response.all_headers()
            content_type=str(headers.get("content-type",""))
        except Exception:
            content_type=""
        event={
            "event":"response","method":request.method,
            "path":parsed.path,"resource_type":request.resource_type,
            "status":response.status,"content_type":content_type[:120]
        }
        if "json" in content_type.lower() and (
            request.method.upper()=="GET" or parsed.path=="/api/v1/my/videos"
        ):
            try:
                payload=json.loads(response.text())
                if isinstance(payload,dict):
                    event["json_keys"]=list(payload.keys())[:30]
                    data=payload.get("data",payload.get("d",payload))
                    if isinstance(data,list):
                        items=data
                    elif isinstance(data,dict):
                        event["data_keys"]=list(data.keys())[:30]
                        items=data.get("items")
                        if not isinstance(items,list):
                            items=next((v for v in data.values() if isinstance(v,list)),[])
                    else:
                        items=payload.get("items",[])
                    if not isinstance(items,list):
                        items=[]
                    event["item_count"]=len(items)
                    event["items_preview"]=[
                        {
                            "video_code":str(item.get("video_code") or item.get("videoCode") or "")[:60],
                            "title":str(item.get("title") or "")[:180],
                            "status_id":item.get("status_id"),
                            "duration":item.get("duration"),
                            "play_count":item.get("play_count"),
                            "visit_count":item.get("visit_count"),
                            "create_date":str(item.get("create_date") or item.get("create_time") or "")[:60],
                        }
                        for item in items[:24] if isinstance(item,dict)
                    ]
                    event["has_more"]=data.get("has_more_load") if isinstance(data,dict) else payload.get("has_more_load")
                    if items and isinstance(items[0],dict):
                        event["first_item_keys"]=list(items[0].keys())[:30]
                elif isinstance(payload,list):
                    event["item_count"]=len(payload)
                    event["items_preview"]=[
                        {
                            "video_code":str(item.get("video_code") or item.get("videoCode") or "")[:60],
                            "title":str(item.get("title") or "")[:180],
                            "status_id":item.get("status_id"),
                            "duration":item.get("duration"),
                            "play_count":item.get("play_count"),
                            "visit_count":item.get("visit_count"),
                            "create_date":str(item.get("create_date") or item.get("create_time") or "")[:60],
                        }
                        for item in payload[:24] if isinstance(item,dict)
                    ]
            except Exception:
                event["json_parse"]="failed"
        picker_network_events.append(event)

    page.on("request",_record_picker_request)
    page.on("response",_record_picker_response)

    video_panel=page.locator(".add-video-box").first
    video_panel_visible_before_toggle=video_panel.is_visible()
    video_panel_toggle_clicked=False
    if not video_panel_visible_before_toggle and video_picker_visible and video_picker.is_enabled():
        try:
            video_picker.click(timeout=5000)
            video_picker_clicked=True
            video_panel_toggle_clicked=True
            page.wait_for_timeout(400)
        except Exception as error:
            video_picker_error=type(error).__name__
    video_panel_visible_after_toggle=video_panel.is_visible()
    video_chooser=page.locator(".add-video-box:visible .chose-video:visible").first
    video_chooser_count=video_chooser.count()
    video_chooser_clicked=False
    if video_chooser_count==1:
        try:
            video_chooser.click(timeout=5000)
            video_chooser_clicked=True
            page.wait_for_timeout(1100)
        except Exception as error:
            video_picker_error=type(error).__name__
    after_video_picker_body=page.locator("body").inner_text(timeout=5000)
    after_video_picker_lines=[line.strip() for line in after_video_picker_body.splitlines() if line.strip()]
    video_selector_count=page.locator(".video-modal").count()
    video_selector_visible=video_selector_count>0 and page.locator(".video-modal").first.is_visible()
    selector_overlay=page.locator(".modal-overlay").filter(has_text="ویدیوی موردنظرت رو انتخاب کن.")
    selector_overlay_count=selector_overlay.count()
    selector_overlay_visible=selector_overlay_count>0 and selector_overlay.first.is_visible()
    successful_video_list=any(
        event.get("path")=="/api/v1/my/videos" and event.get("event")=="response"
        and 200<=int(event.get("status") or 0)<300 and int(event.get("item_count") or 0)>0
        for event in picker_network_events
    )
    video_selector_visible=video_selector_visible or (selector_overlay_visible and successful_video_list)
    video_selector_controls=selector_overlay.locator("button:visible, input:visible, [role='button']:visible").evaluate_all(
        """nodes => nodes.slice(0,60).map(el=>({
          tag:el.tagName.toLowerCase(),type:String(el.type||''),
          text:String(el.innerText||el.value||'').replace(/\\s+/g,' ').trim().slice(0,140),
          placeholder:String(el.placeholder||'').slice(0,100)
        }))"""
    )
    modal_fields_after_video_picker=_card_modal_fields()
    video_picker_sections=page.locator(".add-card-modal").evaluate_all(
        """roots => roots.slice(0,2).flatMap(root =>
          ['.add-video-box','.suggest-set-card','.add-card-video-container','.chose-video','#myVideoCart','#text-content']
            .flatMap(selector=>Array.from(root.querySelectorAll(selector)).slice(0,5).map(el=>{
              const r=el.getBoundingClientRect(),s=getComputedStyle(el);
              return {selector,tag:el.tagName.toLowerCase(),id:String(el.id||''),
                className:String(el.className||'').slice(0,180),
                text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,700),
                visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none',
                display:s.display,visibility:s.visibility,style:String(el.getAttribute('style')||''),
                html:el.outerHTML.slice(0,6500)}
            }))
        )"""
    )
    video_picker_dom=page.locator(".add-card-modal").evaluate_all(
        """roots => roots.slice(0,2).map(root => ({
          innerHTMLLength:String(root.innerHTML||'').length,
          classNames:Array.from(new Set(Array.from(root.querySelectorAll('*')).map(el=>String(el.className||'')).filter(Boolean))).slice(0,120),
          ids:Array.from(root.querySelectorAll('[id]')).map(el=>({id:String(el.id),tag:el.tagName.toLowerCase(),text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,180)})).slice(0,80),
          textNodes:Array.from(root.querySelectorAll('div,span,p,li,label')).map(el=>{
            const r=el.getBoundingClientRect(),s=getComputedStyle(el);
            return {tag:el.tagName.toLowerCase(),className:String(el.className||'').slice(0,140),
              text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,260),
              visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none'}
          }).filter(x=>x.visible && x.text).slice(-100),
          pickerButton:(()=>{const el=root.querySelector('#openAddSuggestVideo');return el?{
            html:el.outerHTML.slice(0,1500),
            parent:el.parentElement?el.parentElement.outerHTML.slice(0,5000):'',
            grandparent:el.parentElement&&el.parentElement.parentElement?el.parentElement.parentElement.outerHTML.slice(0,7000):''
          }:null})()
        }))"""
    )
    video_picker_dialogs=page.locator(
        '[role="dialog"],[role="menu"],[class*="modal"],[class*="Modal"],[class*="dialog"],[class*="Dialog"],[class*="dropdown"],[class*="Dropdown"]'
    ).evaluate_all(
        """nodes => nodes.map(el => {
          const r=el.getBoundingClientRect(),s=getComputedStyle(el);
          return {tag:el.tagName.toLowerCase(),text:String(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,1400),
            visible:Boolean(r.width&&r.height)&&s.visibility!=='hidden'&&s.display!=='none',
            className:String(el.className||'').slice(0,180)}
        }).filter(x=>x.visible).slice(0,30)"""
    )
    return {
        "detected": True,
        "opened": True,
        "tab": candidate,
        "card_related_text": card_lines[:80],
        "card_related_controls": [
            item for item in controls(page)
            if CARD_TERMS.search(" ".join([
                str(item.get("text") or ""),str(item.get("aria") or ""),
                str(item.get("title") or "")
            ]))
        ][:80],
        "card_button_details": button_details,
        "card_editor_assets": asset_probe,
        "add_button_clicked": add_button_clicked,
        "add_button_error": add_button_error,
        "add_button_count": add_button_count,
        "after_click_visible_text": after_click_lines[-100:],
        "after_click_visible_controls": controls(page)[:160],
        "dialogs": first_dialog_probe,
        "nested_add_button_count": nested_add_count,
        "nested_add_button_clicked": nested_add_clicked,
        "nested_add_button_error": nested_add_error,
        "after_nested_add_visible_text": after_nested_lines[-120:],
        "after_nested_add_visible_controls": controls(page)[:180],
        "nested_dialogs": nested_dialog_probe,
        "modal_fields_before_type_change": modal_fields_before_type_change,
        "follow_type_change": follow_type_change,
        "modal_fields_follow_type": modal_fields_follow_type,
        "video_type_change": video_type_change,
        "modal_fields_video_type": modal_fields_video_type,
        "local_time_probe": local_time_probe,
        "video_picker_count": video_picker_count,
        "video_picker_visible": video_picker_visible,
        "video_picker_clicked": video_picker_clicked,
        "video_panel_visible_before_toggle": video_panel_visible_before_toggle,
        "video_panel_toggle_clicked": video_panel_toggle_clicked,
        "video_panel_visible_after_toggle": video_panel_visible_after_toggle,
        "video_chooser_count": video_chooser_count,
        "video_chooser_clicked": video_chooser_clicked,
        "video_selector_count": video_selector_count,
        "video_selector_visible": video_selector_visible,
        "selector_overlay_count": selector_overlay_count,
        "selector_overlay_visible": selector_overlay_visible,
        "successful_video_list": successful_video_list,
        "video_selector_controls": video_selector_controls,
        "video_picker_error": video_picker_error,
        "video_panel_visible_before_toggle": video_panel_visible_before_toggle,
        "video_panel_toggle_clicked": video_panel_toggle_clicked,
        "video_panel_visible_after_toggle": video_panel_visible_after_toggle,
        "video_chooser_count": video_chooser_count,
        "video_chooser_clicked": video_chooser_clicked,
        "video_selector_count": video_selector_count,
        "video_selector_visible": video_selector_visible,
        "video_selector_controls": video_selector_controls,
        "after_video_picker_visible_text": after_video_picker_lines[-140:],
        "modal_fields_after_video_picker": modal_fields_after_video_picker,
        "video_picker_dom": video_picker_dom,
        "video_picker_sections": video_picker_sections,
        "picker_network_events": picker_network_events[:100],
        "video_picker_dialogs": video_picker_dialogs,
        "blocked_write_requests": blocked_requests[:40],
        "card_fields": [
            item for item in fields(page)
            if item.get("type") in {"checkbox","radio"} or item.get("tag")=="select"
        ][:40],
        "read_only": True,
        "card_saved": False,
        "publish_clicked": False,
        "save_button_clicked": False,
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



def account_video_rows(payload):
    """Extract the account's own video rows from the Filo my/videos response."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "items", "videos", "rows", "list", "result"):
        value = payload.get(key)
        if isinstance(value, list):
            rows = [item for item in value if isinstance(item, dict)]
            if rows:
                return rows
        if isinstance(value, dict):
            rows = account_video_rows(value)
            if rows:
                return rows
    for value in payload.values():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value
    return []


def select_account_video(page):
    """Select an existing public video from the authenticated account, not stale local state."""
    response = page.request.post(
        FILO_ORIGIN + "/api/v1/my/videos",
        data=json.dumps({"status": 1, "page": 1, "rowCount": 24, "title": ""}),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        timeout=20_000,
    )
    if response.status >= 400:
        raise RuntimeError(f"account_video_list_http_{response.status}")
    payload = response.json()
    rows = account_video_rows(payload)
    for row in rows:
        code = str(row.get("video_code") or row.get("videoCode") or "").strip()
        title = str(row.get("title") or "").strip()
        if VIDEO_CODE_RE.fullmatch(code) and title:
            return code, title, len(rows)
    raise RuntimeError("no_public_account_video_in_my_videos_response")

def main():
    username=os.environ.get("FILO_USER","").strip()
    password=os.environ.get("FILO_PASS","").strip()
    if not username or not password:
        raise SystemExit("FILO_CREDENTIALS_MISSING")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(locale="fa-IR",viewport={"width":1365,"height":1000})
        page=context.new_page()
        page.set_default_timeout(12000)
        _login(page,username,password)
        video_code,video_title,account_video_count=select_account_video(page)
        print("FILO_ACCOUNT_VIDEO_SELECTED "+json.dumps({
            "video_code":video_code,"title":video_title[:160],
            "account_video_count":account_video_count,"source":"authenticated_my_videos"
        },ensure_ascii=False))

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
        upload_asset_probe=inspect_card_asset_scripts_read_only(page)
        print("FILO_UPLOAD_ASSET_PROBE "+json.dumps(upload_asset_probe,ensure_ascii=False))
        upload_card_probe=inspect_card_tab_read_only(page)
        print("FILO_UPLOAD_CARD_TAB_PROBE "+json.dumps(upload_card_probe,ensure_ascii=False))

        # Use a code returned by the authenticated account's own public-video list.
        edit_api_events=[]
        def record_edit_api_response(response):
            parsed=urlparse(response.url)
            if parsed.hostname not in {"ifilo.net","www.ifilo.net"} or parsed.path!="/api/v1/video/edit":
                return
            event={"method":response.request.method,"status":response.status}
            try:
                payload=response.json()
                if isinstance(payload,dict):
                    event["response_keys"]=list(payload.keys())[:30]
                    data=payload.get("data",payload.get("d",payload))
                    if isinstance(data,dict):
                        event["data_keys"]=list(data.keys())[:40]
                        video=data.get("video") if isinstance(data.get("video"),dict) else payload.get("video")
                        event["video_model"]=summarize_video_card_model(video)
                        event["has_title"]=bool(str((video or {}).get("title") or data.get("title") or "").strip())
            except Exception:
                event["json_readable"]=False
            edit_api_events.append(event)
        page.on("response",record_edit_api_response)
        edit_url=f"{FILO_ORIGIN}/video/edit?c={video_code}"
        page.goto(edit_url,wait_until="domcontentloaded",timeout=25000)
        page.wait_for_timeout(1800)
        edit_form_ready=False
        try:
            page.wait_for_function(
                """() => {
                  const el=document.querySelector('input[name="title"]');
                  return Boolean(el && el.offsetParent!==null && String(el.value||'').trim());
                }""",
                timeout=8000,
            )
            edit_form_ready=True
        except Exception:
            pass
        form={"video_title":video_title[:160],"video_code":video_code,
              "url":page.url.split("?")[0],"title":page.title()[:160],
              "edit_form_ready":edit_form_ready,"edit_api_events":edit_api_events[:10],
              "fields":fields(page),"controls":controls(page)[:120]}
        print("FILO_EDIT_PROBE_FORM "+json.dumps(form,ensure_ascii=False))
        card_probe=inspect_card_tab_read_only(page)
        print("FILO_CARD_TAB_PROBE "+json.dumps(card_probe,ensure_ascii=False))
        context.clear_cookies()
        browser.close()


if __name__=="__main__":
    main()

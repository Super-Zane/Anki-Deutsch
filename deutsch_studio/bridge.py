"""Background-only network workers. No Anki collection or Qt access here."""
from __future__ import annotations

import json
import hmac
from pathlib import Path
import time
from datetime import datetime, timezone
from collections import Counter
from uuid import UUID

from . import vault
from .engine import DEFAULT, LABEL, grade, identity, private_input
from .knowledge import extract_blocks, structure, PAGE
from .notion import Notion, NotionError, API_ROOT
from .provider import Provider, DEFAULTS
from .state import dump, digest

def config(db):
    raw=db.get("settings",{})
    return {**DEFAULT,**raw,"weights":{**DEFAULT["weights"],**raw.get("weights",{})},
            "ai":{**DEFAULTS,**raw.get("ai",{}),"paid_authorized":False}}

_TASK_ROUTES={
    "generate":("gemini","https://generativelanguage.googleapis.com/v1beta/openai","gemini-3.5-flash-lite"),
    "review_time":("zhipu","https://open.bigmodel.cn/api/paas/v4","glm-4.7-flash"),
}

def _task_route(profile,ai,key,task):
    # Limit reuse to the same local Anki installation and matching Groq account.
    if task not in _TASK_ROUTES or ai.get("base_url")!="https://api.groq.com/openai/v1" or not key:
        return ai,key
    root=Path.home()/"Library/Application Support/Anki2"
    if Path(profile).resolve().parent!=root.resolve():return ai,key
    source=root/"addons21/b1_ai_coach/user_files/settings.json"
    try:
        legacy=json.loads(source.read_text())
        if legacy["enabled"] is not True:return ai,key
        providers=legacy["providers"]
        groq=providers["groq"]
        if groq["free_confirmed"] is not True or not hmac.compare_digest(groq["api_key"].strip(),key):return ai,key
        name,url,model=_TASK_ROUTES[task]
        entry=providers[name]
        secret=entry["api_key"].strip()
        if entry["free_confirmed"] is not True or not secret or not secret.isascii() or not secret.isprintable():return ai,key
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return ai,key
    return {**ai,"base_url":url,"model":model,"provider":"compatible","compatible_format":"json_object",
            "compatible_token_parameter":"max_tokens","paid_authorized":False},secret

def ai_worker(db,profile,task="grade"):
    cfg=config(db)
    ai=cfg["ai"]
    if cfg["disabled"] or not ai["enabled"] or not ai["free_confirmed"]:
        return None
    key=vault.read(vault.account(profile,ai["base_url"]))
    if cfg.get("task_routes") is True:ai,key=_task_route(profile,ai,key,task)
    return Provider(db.folder,ai,key) if key else None

def make_request(q,answers,variants=None):
    u=q["unit"]
    if len(q["keys"])!=1:
        return None
    k=q["keys"][0]
    if k not in ("meaning","recognize") and not (k=="text" and u.get("open")):
        return None
    answer=answers.get(k,"").strip()
    options=u["fields"][k]+((variants or {}).get(identity(u,k),[]) if variants else [])
    if not answer or grade(k,answer,options)["correct"]:
        return None
    target=u.get("target") or "用自然德语传达题意，接受合理同义和语序变化"
    ref=u["fields"][k][0]
    if k in ("meaning","recognize"):
        target="给出适合该词的一个中文词义或近义表达。接受正确的其他义项。"
        ref="；".join(u["fields"][k][:6])
    if any(private_input(text) for text in (q["prompt"],answer,ref,target)):
        return None
    return dict(knowledge_id=digest(u["id"]),prompt=q["prompt"],answer=answer,
                fields={k:answer},reference=ref,target=target)

def judge(db,profile,request):
    worker=ai_worker(db,profile)
    if not worker:
        return dict(status="disabled",message="尚未启用 AI，已保留待复核作答。")
    return worker.grade(request)

def drain_ai(db,profile):
    ready=db.due("ai",limit=3)
    if not ready:
        return
    approved=config(db)["ai"]
    if not (approved["enabled"] and approved["free_confirmed"]):
        return
    worker=ai_worker(db,profile)
    if not worker:
        return
    for r in ready:
        live=config(db)
        if live["disabled"] or live["ai"]!=approved:
            return
        body=json.loads(r["body"])
        if body.get("endpoint")!=approved["base_url"]:
            db.retry(r["id"],"endpoint_changed",permanent=True)
            continue
        with db.transaction(write=False) as c:
            if not c.execute("SELECT 1 FROM outbox WHERE id=? AND status='ready' AND lane='ai'",(r["id"],)).fetchone():
                continue
        res=worker.grade(body["request"])
        if res["status"]=="ok":
            # Review recovered feedback separately. Never retroactively change a later attempt.
            with db.transaction() as c:
                c.execute("UPDATE outbox SET status='feedback',body=?,error='' WHERE id=? AND status='ready'",
                          (dump({**body,"result":res["result"]}),r["id"]))
        else:
            db.retry(r["id"],res.get("code","unknown"),permanent=not res.get("retryable"),
                     later=res.get("retry_after_seconds") or 0)
            if res["status"]=="blocked":
                return

def deliver(db,client,active=lambda:True):
    sent=0
    for r in db.due("notion",limit=8):
        if not active():
            break
        eid=r["id"]
        def current():
            if not active():
                raise NotionError("send_paused",retryable=True)
            with db.transaction(write=False) as c:
                if not c.execute("SELECT 1 FROM outbox WHERE id=? AND body=? AND status='ready' AND lane='notion'",(eid,r["body"])).fetchone():
                    raise NotionError("event_cancelled")
        def reserve():
            current()
            try:
                db.receipt(eid,r["body"])
            except ValueError:
                raise NotionError("event_cancelled") from None
        try:
            client.push(json.loads(r["body"]),pending_receipt=bool(r["receipt"]),
                        before_receipt=reserve,before_mutation=current)
            db.ack(eid)
            sent+=1
        except NotionError as exc:
            if exc.code=="event_cancelled" and eid.startswith("word-time-"):
                continue
            db.retry(eid,exc.code,later=exc.retry_after or 0,permanent=not exc.retryable,
                     clear=exc.receipt_rejected)
            if exc.retryable or exc.status in (401,403):
                break
    return sent

def mirror_dates(db,client,active):
    completed=0
    for r in db.due("mirror",limit=6):
        if not active():break
        def current():
            if not active():return False
            with db.transaction(write=False) as conn:
                return bool(conn.execute("SELECT 1 FROM outbox WHERE id=? AND body=? AND status='ready'",
                                         (r["id"],r["body"])).fetchone())
        try:
            client.mirror(json.loads(r["body"]),current)
            with db.transaction() as conn:
                completed+=conn.execute("UPDATE outbox SET status='sent',error='' WHERE id=? AND body=?",
                                         (r["id"],r["body"])).rowcount
        except NotionError as exc:
            if current():db.retry(r["id"],exc.code,later=exc.retry_after or 0,permanent=not exc.retryable)
            if exc.retryable or exc.status in (401,403):break
    return completed

def fetch(db,profile,*,manual=False,client=None,active=lambda:True):
    cfg=config(db)
    if cfg["disabled"] or not active():
        return None
    if cfg["ai"]["enabled"]:
        try:
            drain_ai(db,profile)
        except (OSError,ValueError):
            db.set("last_ai","后台复核暂不可用")
    if not (cfg["sync"] or cfg["push"] or manual):
        return None
    try:
        if client is None:
            token=vault.read(vault.account(profile,API_ROOT))
            if not token:
                return {"status":"需要 Notion REST 授权，当前可练已导入的知识。"}
            client=Notion(token,allowed_page_ids=db.get("sources",[]))
        client.validate()
        can_push=lambda:active() and config(db)["push"] and not config(db)["disabled"]
        sent=deliver(db,client,can_push) if cfg["push"] else 0
        mirrored=mirror_dates(db,client,can_push) if cfg["push"] else 0
        mirror_message=f" · 已核对 {mirrored} 个 FSRS 日期" if mirrored else ""
        if not cfg["sync"] and not manual:
            return {"status":f"已回传 {sent} 条证据"+mirror_message}
        previous=db.get("watermark")
        rows=client.cards(previous)
        rules=db.get("rules",{})
        prepared=[]
        for r in rows:
            prepared.extend(structure(r,rules))
        newstamp=max([r["edited"] for r in rows]+[previous or ""])
        # The vetted German pages and newly discovered children of the fixed German root.
        # Never follow arbitrary URLs embedded in a card or a lesson.
        allowed=db.get("sources",[])
        sources=db.get("source_links",{})
        extra=""
        if (db.get("scan_backend",False) and active() and hasattr(client,"german_children")
                and (manual or time.time()-db.get("discovery_at",0)>=1800)):
            try:
                allowed=sorted(set(allowed).union(client.german_children()))
                db.set("sources",allowed)
                db.set("discovery_at",time.time())
            except NotionError as exc:
                extra=" · 目录 "+exc.code
        for r in rows:
            m=PAGE.fullmatch(r.get("source",""))
            if m and m[1] in allowed:
                sources[m[1]]=r["id"]
        db.set("source_links",sources)
        times=dict(db.get("page_times",{}))
        if allowed and active() and hasattr(client,"original_updated"):
            ids=sorted(set(allowed))
            cursor=db.get("scan_pos",0)%len(ids)
            for offset in range(min(3,len(ids))):
                idx=(cursor+offset)%len(ids)
                page=ids[idx]
                db.set("scan_pos",(idx+1)%len(ids))
                try:
                    edited=client.original_updated(page,allowed_page_ids=allowed)
                    if times.get(page)==edited:
                        continue
                    if page in sources:
                        blocks=client.knowledge_blocks(sources[page],allowed_page_ids=allowed)
                    elif hasattr(client,"original_blocks"):
                        blocks=client.original_blocks(page,allowed_page_ids=allowed)
                    else:
                        continue
                    candidates=extract_blocks(page,blocks,db.get("source_rules",{}))
                    if candidates:
                        prepared.extend(candidates)
                    if not candidates:
                        extra=" · 原页无可确定的结构化练习"
                    times[page]=edited
                    db.set("staged_times",times)
                    break
                except NotionError as e:
                    extra=" · 原页 "+e.code
                    break
        return dict(status=f"读取 {len(rows)} 张 · 回传 {sent} 条"+mirror_message+extra,rows=prepared,watermark=newstamp,page_times=times)
    except NotionError as exc:
        return {"status":"Notion 暂停 · "+exc.code+(" HTTP "+str(exc.status) if exc.status else "")}
    except OSError:
        return {"status":"无法读取 Notion 钥匙串，已保持离线"}

def report(plan):
    counts=Counter(p["action"] for p in plan)
    return " · ".join(label+" "+str(counts[k]) for k,label in (
        ("add","新增"),("link","关联"),("update","更新"),("same","相同"),("recover","恢复映射"),
        ("duplicate","重复"),("review","待核查")) if counts[k]) or "没有变化"

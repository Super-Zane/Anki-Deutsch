"""Separate B1 sentence studio. No Anki writes, spelling counters or word timing."""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from copy import deepcopy
from datetime import date,timedelta

from .anki_adapter import catalog
from .bridge import ai_worker
from .engine import day_at, private_input
from .output_tasks import STRUCTURES,make_generation,validate_exercise,make_grade,verdict
from .state import digest,dump,enqueue,put,read,uid
from .timing import lexical,target_for

SESSION="output-session"

def learned(col,db,day):
    """Only recorded real recalls can unlock output. Exclude preview, manual reschedule,
    suspended/buried cards, undone answers and cards merely displayed or imported."""
    history=dict(col.db.all("""SELECT cid,max(id) FROM revlog
        WHERE ease BETWEEN 1 AND 4 AND type IN (0,1,2,3) GROUP BY cid"""))
    start=(date.fromisoformat(day)-timedelta(days=6)).isoformat()
    with db.transaction(write=False) as c:
        practice={(topic,word):seq for topic,word,seq in c.execute("""SELECT topic,word,max(seq)
            FROM attempts WHERE undone=0 AND word<>'' AND json_extract(result,'$.valid')=1
            AND mode NOT IN ('transfer','generated','output') GROUP BY topic,word""")}
        slow=set(r[0] for r in c.execute("""SELECT lex FROM word_time WHERE day>=? AND day<=?
                GROUP BY lex,day HAVING sum(ms)>90000 AND
                sum(CASE WHEN state IN ('answered','rated','assisted') THEN 1 ELSE 0 END)>0""",(start,day)))
        performances=c.execute("""SELECT topic,at,structure,passed,assisted FROM output_attempts
                                 WHERE undone=0 ORDER BY at DESC""").fetchall()
    previous={}
    for r in performances:previous.setdefault(r["topic"],r)
    words=[]
    seen=set()
    for u in catalog(col,db,"全部"):
        if u["id"] in seen or u.get("kind") in ("prefix","stem","numeral"):continue
        key=lexical(u)
        if not key or not u["fields"].get("meaning"):continue
        stored=practice.get((u["id"],u["fields"]["lemma"][0]),0)
        if not stored and u["cid"] not in history:continue
        # Copy only the lexical information the output task and local source check need.
        unit={k:u[k] for k in ("id","kind","word","fields","sense","deck","notion","subject","origin_hash") if k in u}
        try:make_generation(unit,"obwohl",0)
        except ValueError:continue
        if private_input(unit["word"]):continue
        prev=previous.get(u["id"])
        words.append(dict(unit=unit,lex=key[0],slow=key[0] in slow,
                          repeated=bool(prev and not prev["passed"]),
                          last_structure=prev["structure"] if prev else "",
                          last_output=prev["at"] if prev else 0,
                          recent=history.get(u["cid"],0),practiced=stored))
        seen.add(u["id"])
    return words

def stats(db,day):
    with db.transaction(write=False) as c:
        v=c.execute("""SELECT count(*),coalesce(sum(passed AND NOT assisted),0),
                    coalesce(sum(NOT passed),0),coalesce(sum(assisted),0)
                    FROM output_attempts WHERE day=? AND undone=0""",(day,)).fetchone()
        return dict(total=v[0],independent=v[1],missed=v[2],assisted=v[3])

def past(db):
    with db.transaction(write=False) as c:
        return [dict(r) for r in c.execute("SELECT * FROM output_attempts WHERE undone=0 ORDER BY at DESC LIMIT 50")]

def plan(db,pool,count=3,structure="",scope="all",query=""):
    if structure and structure not in STRUCTURES:raise ValueError("请选择已有句型")
    if type(count) is not int or not 1<=count<=10:raise ValueError("每组可以选择 1 到 10 题")
    choices=[]
    for item in pool:
        u=item["unit"]
        if scope in ("A2","B1","Notion") and u["deck"]!=scope:continue
        if scope=="slow" and not item["slow"]:continue
        if scope=="missed" and not item["repeated"]:continue
        search=query.strip().casefold()
        if search and search not in (u["word"]+" "+" ".join(u["fields"]["meaning"])).casefold():continue
        choices.append(item)
    if not choices:raise ValueError("这个范围还没有可用的已学词。可以换一个范围，或先完成一次词汇练习。")
    salt=uid()
    def score(i):
        u=i["unit"]
        exact=bool(query.strip() and query.strip().casefold() in (u["word"].casefold(),u["fields"]["lemma"][0].casefold()))
        return (-int(exact),-int(i["repeated"]),-int(i["slow"]),i["last_output"],
                -int(u["kind"] in ("verb","noun","adj","adv")),-int(u["deck"]=="B1"),
                -int(bool(i["practiced"])),digest([salt,u["id"]]))
    picks=[]
    seen=set()
    used=Counter(r["structure"] for r in past(db))
    for i in sorted(choices,key=score):
        if i["lex"] in seen:continue
        selected=structure or (i["last_structure"] if i["repeated"] else "")
        if not selected or selected not in STRUCTURES:
            selected=min(STRUCTURES,key=lambda s:(used[s],digest([salt,s])))
        picks.append(dict(unit=i["unit"],lex=i["lex"],structure=selected,nonce=uid()))
        used[selected]+=1
        seen.add(i["lex"])
        if len(picks)>=count:break
    return dict(id=uid(),items=picks,index=0,stage="new",question=None,draft="",assisted=False,passed=0,
                missed=0,skipped=0,feedback=None,attempt=uid())

def current(a):
    return a["items"][a["index"]]

def save(db,a,*,replace=False):
    with db.transaction() as c:
        if not replace:guard(c,a)
        put(c,SESSION,a)

def guard(c,a):
    old=read(c,SESSION) or {}
    if any(old.get(k)!=a.get(k) for k in ("id","index","attempt","stage")):
        raise ValueError("输出练习已更新，请重新进入")

def generate(db,profile,a):
    item=current(a)
    u=item["unit"]
    request=make_generation(u,item["structure"],item["nonce"])
    worker=ai_worker(db,profile,"generate")
    if not worker:return dict(status="disabled",message="免费 AI 未启用。可以保留计划，连接后继续。")
    response=worker.generate(request)
    if response.get("status")!="ok":return response
    try:
        exercise=validate_exercise(u,item["structure"],request,response["result"])
    except (KeyError,ValueError):
        return dict(status="invalid",message="题面、参考词形或句型不符合要求，已跳过这份生成结果。")
    with db.transaction(write=False) as c:
        if c.execute("SELECT 1 FROM output_attempts WHERE json_extract(question,'$.prompt')=? LIMIT 1",
                     (exercise["prompt"],)).fetchone():
            return dict(status="invalid",message="这道情境题以前做过，换一道更适合复测。")
    return dict(status="ok",exercise=exercise)

def set_question(db,a,exercise):
    out=deepcopy(a)
    out.update(stage="answer",question=exercise,draft="",assisted=False)
    with db.transaction() as c:
        guard(c,a)
        put(c,SESSION,out)
    return out

def grade(db,profile,a):
    item=current(a)
    question=a["question"]
    request=make_grade(question,a["draft"])
    worker=ai_worker(db,profile)
    if not worker:return dict(status="disabled",message="已保存草稿。启用免费 AI 后可以继续批改。")
    response=worker.grade(request)
    if response.get("status")!="ok":return response
    v=verdict(item["unit"],item["structure"],question,a["draft"],response["result"])
    if v["passed"] is None:
        return dict(status="pending",message="AI 结论不够确定，已保留原句，不计正误。可以修改或另做一题。")
    return dict(status="ok",feedback=v)

def _event(a,v,day,now):
    item=current(a)
    u=item["unit"]
    target=target_for(u)
    if not target or a["assisted"] or any(private_input(s) for s in (a["draft"],u["word"])):return None
    if v["passed"] is None:return None
    result="在新情境中独立完成" if v["passed"] else "仍需练习"
    axes="、".join(k for k,name in (("语义","semantic"),("语法","grammar"),("指定词和结构","target")) if v[name] is False)
    text=f'B1 输出练习 · {u["word"]} · {STRUCTURES[item["structure"]]} · {result}'
    if axes:text+=" · "+axes
    return dict(id="output-"+a["attempt"],**target,verified=True,occurred=day,sequence_ms=int(now*1000),
                mode="output",kind="retest" if v["passed"] else "correction",priority="中" if v["passed"] else "高",
                observation=text,field=axes or "新语境造句",transfer=True,hint_used=False,
                independent_correct=v["passed"],next_training="隔日换情境复测同一结构。" if not v["passed"] else "换词复测相同句型。")

def record(db,a,v,cfg,now=None):
    """AI output never mutates the spelling ledger. Store one decision per submitted sentence."""
    if a["stage"]!="answer" or type(v.get("passed")) is not bool:raise ValueError("本题未获得确定结果")
    now=time.time() if now is None else now
    day=day_at(now,cfg)
    item=current(a)
    u=item["unit"]
    updated=deepcopy(a)
    updated.update(stage="feedback",feedback=v)
    updated["passed"]+=int(v["passed"] and not a["assisted"])
    updated["missed"]+=int(not v["passed"])
    event=_event(a,v,day,now)
    with db.transaction() as c:
        guard(c,a)
        stored=read(c,SESSION)
        if stored["draft"]!=a["draft"] or stored["question"]!=a["question"] or stored["assisted"]!=a["assisted"]:
            raise ValueError("句子已修改，请重新提交")
        c.execute("""INSERT INTO output_attempts(id,day,at,topic,lex,word,structure,passed,assisted,question,answer,feedback)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (a["attempt"],day,now,u["id"],item["lex"],u["word"],item["structure"],int(v["passed"]),
                   int(a["assisted"]),dump(a["question"]),a["draft"],dump(v)))
        if event:enqueue(c,"notion",event,90)
        put(c,SESSION,updated)
    return updated

def advance(db,a,*,skip=False,regenerate=False):
    b=deepcopy(a)
    if regenerate:current(b)["nonce"]=uid()
    else:b["index"]+=1
    b["skipped"]+=int(skip)
    b.update(question=None,stage="done" if b["index"]>=len(b["items"]) else "new",
             draft="",feedback=None,assisted=False,attempt=uid())
    with db.transaction() as c:
        guard(c,a)
        put(c,SESSION,b)
    return b

def undo(db,a):
    if a.get("stage")!="feedback":raise ValueError("只能撤销当前句子的判分")
    b=deepcopy(a)
    b["passed"]-=int(b["feedback"]["passed"] and not b["assisted"])
    b["missed"]-=int(not b["feedback"]["passed"])
    b.update(assisted=True,feedback=None,stage="answer",attempt=uid())
    with db.transaction() as c:
        guard(c,a)
        eid="output-"+a["attempt"]
        if c.execute("SELECT 1 FROM outbox WHERE id=? AND (receipt OR status!='ready')",(eid,)).fetchone():
            raise ValueError("反馈已在同步，请到诊断中核查")
        if c.execute("UPDATE output_attempts SET undone=1 WHERE id=? AND undone=0",(a["attempt"],)).rowcount!=1:
            raise ValueError("该判分已撤销")
        c.execute("DELETE FROM outbox WHERE id=?",(eid,))
        put(c,SESSION,b)
    return b

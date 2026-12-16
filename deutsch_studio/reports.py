"""Daily evidence for personal review. Keep verified answer pairs separate from identifiers and unconfirmed responses."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import Counter,defaultdict
from datetime import date,datetime,timedelta
from statistics import median
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from .engine import LABEL,private_input
from .state import digest,dump,uid
from .timing import color,display,event_id,midnight,dirty,lexical,samples

_LOCK=threading.Lock()
STATES=dict(answered="已判分",assisted="有辅助",rated="原生自评",active="未提交",
            paused="暂停或离开",flipped="翻面未评",pending="待复核",undone="已撤销",
            skipped="跳过",boundary="跨日切分")
MODES=dict(daily="薄弱抽考",sprint="背词",spell="拼写",listen="听写",meaning="德译中",recognize="认词",
           weak="错题",usage="填空",prep="搭配",mixed="混合",fsrs="正式学习",reviewer="原生",
           timed="耗时词抽考")
FIELD={**LABEL,"vocabulary":"词汇填空","conjugation":"动词变位","reading":"读题或未分栏","again":"原生自评 Again","hard":"原生自评 Hard"}
PRIORITY={"高":0,"中":1,"低":2,"—":3}
GUIDE="两套歌德成人 B1 公开样题的阅读正文和听力原文。精确匹配原形及卡片列明的单词变形，保留大小写，不区分同形词义。仅供安排抽考。"
NOTE="只计正面作答。累计包含重试和已撤销的实际用时，撤销不计判分。字段停留包含读题，不能单独判定耗时原因。"

@lru_cache(maxsize=1)
def corpus():
    try:
        content=json.loads(Path(__file__).with_name("b1_counts.json").read_text(encoding="utf-8"))
        if len(content["sources"])==2 and content["counts"]:
            return content["counts"]
    except (ValueError,OSError,TypeError,KeyError):
        pass
    return {}

def frequency(word,variants=()):
    form=re.sub(r"^(?:der|die|das|sich) +","",word.strip())
    table=corpus()
    if not table or not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿẞ]+",form):
        return dict(form=form,hits=None,sets=None,counts=None,label="未统计")
    by_form={k:table[k] for k in sorted(set(variants)|{form}) if k in table}
    counts=[sum(v[i] for v in by_form.values()) for i in range(2)]
    n=sum(bool(i) for i in counts)
    hits=sum(counts)
    return dict(form=form,hits=hits,sets=n,counts=counts,by_form=by_form,lemma_hits=sum(table.get(form,[0,0])),
                label=f"{n}/2 套 · {hits} 次" if hits else "样题未命中")

def fields(values):
    return "、".join(f"{FIELD.get(k,k)} × {n}" for k,n in sorted(values.items(),key=lambda i:-i[1])) or "—"

def sec(ms):
    return f"{ms/1000:.1f}".removesuffix(".0")+" 秒"

def analyse(w):
    errors=w["errors"]
    longest=max(w["focus_ms"],key=w["focus_ms"].get,default=None)
    if not w["attempts"]:
        return "只有用时记录，尚无可核实的作答。","下次完整答题后再判断。"
    if errors:
        k=max(errors,key=errors.get)
        reason=f"{FIELD.get(k,k)}出错 {errors[k]} 次，可能增加了重试时间。"
        drill={
            "article":"把冠词和名词连读，再遮住德语写完整词组。",
            "plural":"从单数回忆复数，先检查元音变化，再检查词尾。",
            "participle":"先回忆原形和第二分词，再连同助动词完整写一遍。",
            "aux":"先口述助动词，再写出完整完成时。",
            "preterite":"把原形、过去式和第二分词连写，重点核对词干。",
            "case":"先说出动词支配的格，再写介词和格。",
            "prep":"把动词和介词作一组回忆，再补上支配格。",
            "prep_case":"把介词和格一起回忆，再完整拼写动词。",
            "lemma":"先分音节读一遍，遮住答案整词默写，核对大小写和变音。",
            "listen":"先不看词听一遍，分音节回忆后完整默写。",
            "meaning":"先限一个核心词义，再从中文反向回忆拼写。",
        }.get(k,"先单练"+FIELD.get(k,k)+"，再完整回忆。")
    elif w["again"] or w["hard"]:
        reason="原生复习有 Again 或 Hard 记录，具体卡在哪个字段还无法判断。"
        drill="下次用独立冲刺逐栏作答，定位最慢或出错的字段。"
    elif w["assisted"]:
        reason="本次用过辅助，无提示提取速度还需验证。"
        drill="隔三题遮住提示再试，先完整回忆，再对照。"
    elif w["attempts"]>=2:
        reason=f"共答 {w['attempts']} 次，累计时长受到重复次数影响。"
        drill="对比同题型、同字段的两轮正确用时，优先减少重复查看。"
    elif longest and longest!="reading" and w["focus_ms"][longest]>=15000:
        reason=f"{FIELD.get(longest,longest)}栏停留 {sec(w['focus_ms'][longest])}，其中可能包含读题。"
        drill="固定题型再测一次，先口述再输入，比较是否仍卡在这一栏。"
    else:
        reason="目前没有足够证据定位耗时原因。"
        drill="固定题型，在无提示且正确的前提下对比下次用时。"
    return reason,drill

def _word(rows):
    row=rows[0]
    focus=Counter()
    errors=Counter()
    reasons=Counter()
    w=dict(id=row["lex"],word=row["word"],ms=0,attempts=0,independent=0,
           hints=0,assisted=0,again=0,hard=0,rounds=[],b1=frequency(row["word"],
                {v for r in rows for v in json.loads(r["detail"]).get("forms",[])}))
    for r in rows:
        detail=json.loads(r["detail"])
        ft=json.loads(r["focus"])
        focus.update(ft)
        w["ms"]+=r["ms"]
        rated=r["state"] in ("answered","assisted","rated","pending")
        if rated:
            w["attempts"]+=1
            w["independent"]+=int(detail.get("independent",False))
            w["assisted"]+=int(detail.get("assisted",False))
            errors.update(detail.get("errors",{}))
            reasons.update(detail.get("reasons",{}))
        if r["state"]!="undone":
            w["hints"]+=detail.get("hints",0)
        if r["mode"]=="reviewer" and r["state"]=="rated":
            w["again"]+=int(r["ease"]==1)
            w["hard"]+=int(r["ease"]==2)
        w["rounds"].append(dict(start=datetime.fromtimestamp(r["started"],ZoneInfo(r["zone"])).strftime("%H:%M:%S"),
            mode=r["mode"],ms=r["ms"],state=r["state"],focus_ms=ft,fields=detail.get("tested",[]),
            corrections=samples(detail,r["ms"]) if r["state"] in ("answered","rated","assisted") else [],errors=detail.get("errors",{}),hints=detail.get("hints",0),ease=r["ease"],
            independent=detail.get("independent") if detail.get("confirmed") else None))
    w.update(focus_ms=dict(focus),errors=dict(errors),error_types=dict(reasons),
             seconds=round(w["ms"]/1000,3),color=color(w["ms"]))
    weak=bool(errors or w["again"] or w["hard"] or w["assisted"])
    slow=w["color"]!="normal"
    eligible=any(r["state"] in ("answered","assisted","rated") for r in rows)
    w["candidate"]=slow and eligible
    w["finding"]=("待验证" if not eligible else "耗时且需巩固" if weak and slow else "耗时待复测" if slow else
                  "有错或需辅助" if weak else "已作答")
    w["priority"]="—"
    if w["candidate"]:
        coverage=w["b1"]["sets"] or 0
        high=coverage==2 or (coverage==1 and (weak or w["color"]=="red")) or (weak and w["color"]=="red")
        w["priority"]="高" if high else "中" if weak or coverage or w["color"]=="red" else "低"
    w["reason"],w["drill"]=analyse(w)
    return w

def rank(w):
    return (PRIORITY[w["priority"]],-int(w["b1"]["sets"] or 0),-int(w["b1"]["hits"] or 0),-w["ms"],w["word"])

def comparison(rows,history):
    """Match only the same card sense, task and tested fields. Ignore self ratings,
    assisted responses, unconfirmed answers and rounds cut across a day boundary."""
    def clean(r):
        if r["state"]!="answered" or not r["ms"] or r["split_round"]:return None
        info=json.loads(r["detail"])
        if info.get("hints") or not info.get("independent") or not info.get("tested"):return None
        return (r["topic"],r["mode"],tuple(sorted(info["tested"])))
    now,past=defaultdict(list),defaultdict(list)
    for r in rows:
        key=clean(r)
        if key:now[key].append(r["ms"])
    for r in history:
        key=clean(r)
        if key in now:past[key].append(r["ms"])
    if not past:return None
    key=max(past,key=lambda k:(min(len(now[k]),len(past[k])),len(now[k]),len(past[k])))
    a,b=round(median(now[key])),round(median(past[key]))
    return dict(mode=key[1],fields=list(key[2]),today_ms=a,previous_ms=b,change_ms=a-b,
                today_n=len(now[key]),previous_n=len(past[key]),lookback_days=7)

def comparison_text(w):
    c=w.get("comparison")
    if not c:return ""
    delta=c["change_ms"]
    change=("慢了 " if delta>0 else "快了 ")+sec(abs(delta)) if abs(delta)>=100 else "基本持平"
    return (f'同题型、同字段的独立全对用时中位数，前 7 天 {sec(c["previous_ms"])}（{c["previous_n"]} 次），'
            f'当天 {sec(c["today_ms"])}（{c["today_n"]} 次），{change}。')

def _make_report(day,rows,history=()):
    bins=defaultdict(list)
    for r in rows:
        bins[r["lex"]].append(r)
    earlier=defaultdict(list)
    for r in history:earlier[r["lex"]].append(r)
    words=sorted((_word(g) for g in bins.values()),key=lambda w:(-w["ms"],w["word"]))
    for w in words:
        previous=earlier[w["id"]]
        if previous:w["comparison"]=comparison(bins[w["id"]],previous)
    first=rows[0] if rows else None
    rep=dict(format_version=1,day=day,zone=first["zone"] if first else "",rollover=first["rollover"] if first else None,
        total_ms=sum(w["ms"] for w in words),word_count=len(words),candidates=sum(w["candidate"] for w in words),
        yellow=sum(w["color"]=="yellow" for w in words),red=sum(w["color"]=="red" for w in words),
        guidance=NOTE,frequency_basis=GUIDE,words=words)
    return rep,bins

def _fetch(c,day):
    if date.fromisoformat(day).isoformat()!=day:raise ValueError("学习日无效")
    return c.execute("""SELECT t.*,EXISTS(SELECT 1 FROM word_time x WHERE x.token=t.token AND x.day<t.day)
                       AS split_round FROM word_time t WHERE t.day=? ORDER BY t.started,t.rowid""",(day,)).fetchall()

def _snapshot(c,day):
    rows=_fetch(c,day)
    start=(date.fromisoformat(day)-timedelta(days=7)).isoformat()
    history=c.execute("""SELECT t.lex,t.ms,t.state,t.detail,t.topic,t.mode,
                EXISTS(SELECT 1 FROM word_time x WHERE x.token=t.token AND x.day<t.day) AS split_round
             FROM word_time t WHERE t.day>=? AND t.day<? AND t.state='answered'
             AND t.lex IN (SELECT lex FROM word_time WHERE day=?)""",(start,day,day)).fetchall()
    return rows,history

def report(db,day):
    with db.transaction(write=False) as c:
        rows,history=_snapshot(c,day)
    rep,_=_make_report(day,rows,history)
    ai=db.get("time-ai:"+day)
    if ai and ai["key"]==digest(ai_request(rep)):
        rep["ai"]=ai["result"]
    return rep

def days(db):
    with db.transaction(write=False) as c:
        return [r[0] for r in c.execute("SELECT DISTINCT day FROM word_time ORDER BY day DESC")]

def review_words(rep):
    """All eligible words for the local daily job. Keep each mistake tied to its own attempt."""
    def order(w):
        return (not any(a.get("corrections") for a in w["rounds"]),not bool(w["errors"]),rank(w))

    data=[]
    for w in sorted(rep["words"],key=order):
        if not w["attempts"] or private_input(w["word"]):continue
        errs=dict(w["errors"])
        for k in ("again","hard"):
            if w[k]:errs[k]=w[k]
        data.append(dict(id=w["id"],word=w["word"],seconds=round(w["ms"]/1000),
            attempts=w["attempts"],errors=errs,hints=w["hints"],independent=w["independent"],
            b1=w["b1"]["label"]+"（仅两套官方样题的词形匹配）",
            focus_seconds={k:round(v/1000) for k,v in w["focus_ms"].items() if v>=500},
            round_seconds=[round(a["ms"]/1000) for a in w["rounds"] if a["state"] in ("answered","assisted","rated","pending")][-10:]))
        mistakes=[x for a in w["rounds"] if a["state"] in ("answered","assisted","rated")
                  for x in samples(a,a["ms"])]
        if mistakes:data[-1]["mistakes"]=mistakes
        if w.get("comparison"):
            d=w["comparison"]
            data[-1]["comparable"]={k:d[k] for k in ("today_ms","previous_ms","today_n","previous_n")}
    return data

def ai_request(rep):
    words=review_words(rep)[:10]
    for word in words:
        if "mistakes" in word:word["mistakes"]=word["mistakes"][-8:]
    return dict(day=rep["day"],words=words)

def review_ai(db,profile,rep):
    from .bridge import ai_worker
    worker=ai_worker(db,profile,"review_time")
    if not worker:return dict(status="disabled",message="免费 AI 尚未启用。可以先查看本地复盘。")
    request=ai_request(rep)
    if not request["words"]:return dict(status="empty",message="完成一次词汇练习后再复盘。")
    result=worker.review_time(request)
    if result.get("status")=="ok":
        day=rep["day"]
        db.set("time-ai:"+day,dict(key=digest(request),result=result["result"]))
        with db.transaction() as c:dirty(c,day)
        refresh(db)
    return result

def targets(db,day,rep,units,selected=None,limit=10):
    """Use local per-sense IDs for the drill even though only the clock is pooled."""
    with db.transaction(write=False) as c:
        rows=_fetch(c,day)
    topics=defaultdict(list)
    for r in reversed(rows):
        if r["state"]!="undone":
            detail=json.loads(r["detail"])
            if detail.get("errors") or r["ease"] in (1,2):topics[r["lex"]].insert(0,r["topic"])
            else:topics[r["lex"]].append(r["topic"])
    lookup={digest(u["id"])[:24]:u for u in units}
    order={}
    for w in sorted(rep["words"],key=rank):
        if w["id"]!=selected and (selected or not w["candidate"]):continue
        for t in topics[w["id"]]:
            u=lookup.get(t)
            if u and (key:=lexical(u)) and key[0]==w["id"]:
                order[u["id"]]=len(order)
                break
        if len(order)>=limit:break
    if not order:raise ValueError("没有可用的对应词卡。请检查卡片是否已修改、暂停或埋藏。")
    return order


def timing_event(day,w,rows):
    if not w["candidate"] or private_input(w["word"]):
        return None
    # A clock may span senses. Only link an unambiguous local subject or source.
    # Mixed or missing ownership stays available locally for deliberate review.
    graded=[r for r in rows if r["state"] in ("answered","assisted","rated")]
    links={r["target"] for r in rows if r["ms"] or r["state"] in ("answered","assisted","rated")}
    if len(links)!=1 or not (target:=json.loads(next(iter(links)))):
        return None
    tags=[]
    if w["errors"]:tags.append(fields(w["errors"]))
    if w["hints"]:tags.append(str(w["hints"])+" 次辅助")
    if w["again"] or w["hard"]:tags.append(f'原生自评 Again {w["again"]} 次、Hard {w["hard"]} 次')
    types=Counter("冲刺" if r["mode"] not in ("fsrs","reviewer") else "正式" if r["mode"]=="fsrs" else "原生" for r in graded)
    obs=(w["word"]+" · 当天正面用时 "+sec(w["ms"])+" · "+
         "、".join(f"{k} {v} 次" for k,v in types.items())+" · "+w["finding"]+
         (" · "+"、".join(tags) if tags else "")+" · 歌德 B1 成人公开样题词形 "+w["b1"]["label"]+"（仅阅读和听力）")
    if w.get("comparison"):obs+=" · "+comparison_text(w)
    return dict(id=event_id(day,w["id"]),**target,verified=True,kind="timing",occurred=day,mode="daily",
        priority=w["priority"],field=fields(w["errors"]) if w["errors"] else "正面作答用时",
        observation=obs,next_training="下次抽考："+w["drill"]+" 在相同题型下对比无提示正确用时。",
        sequence_ms=int(max(r["updated"] for r in graded)*1000))

def _queue(c,rep,bins):
    day=rep["day"]
    current={r["id"]:r for r in c.execute("SELECT * FROM outbox WHERE lane='notion' AND id LIKE ?",("word-time-"+day+"-%",))}
    pending={}
    if not rep["words"]:return
    # One mutable draft until the day has ended, one immutable receipt afterwards.
    cutoff=midnight(day,rep["zone"],rep["rollover"])+90
    for pos,w in enumerate(sorted(rep["words"],key=rank)):
        rows=bins[w["id"]]
        event=timing_event(day,w,rows)
        if not event:continue
        eid=event["id"]
        pending[eid]=event
        body=dump(event)
        old=current.get(eid)
        if old and (old["receipt"] or old["status"]!="ready" or old["body"]==body):continue
        due=max(cutoff+pos/100,max(r["updated"] for r in rows)+90)
        c.execute("INSERT OR REPLACE INTO outbox(id,lane,body,due) VALUES(?,'notion',?,?)",(eid,body,due))
    for eid in current.keys()-pending.keys():
        c.execute("DELETE FROM outbox WHERE id=? AND receipt=0 AND status='ready'",(eid,))

def _plain(text):
    return " ".join(str(text).replace("|","／").replace("<","＜").replace(">","＞").replace("[","［").replace("]","］").split())

def markdown(rep):
    summary=f"{rep['word_count']} 个词　·　作答 {display(rep['total_ms'])}　·　建议抽考 {rep['candidates']} 个词"
    lines=[f"# 背词用时　{rep['day']}","",summary,"",
        f"学习日从 {rep['zone']} {rep['rollover']:02d}:00 开始。超过 90 秒变黄，超过 120 秒变红。",NOTE,"",GUIDE,
        "[歌德学院公开样题](https://www.goethe.de/ins/de/de/prf/gzb1/ueb.html)","","## 用时排行","",
        "| 词汇 | 累计 | 提交 | 独立全对 | 辅助 | 错误字段 | B1 样题 | 抽考优先级 |",
        "|---|---:|---:|---:|---:|---|---|---|"]
    for w in rep["words"]:
        lines.append(f'| {_plain(w["word"])} | {sec(w["ms"])} | {w["attempts"]} | {w["independent"]} | {w["hints"]} | {fields(w["errors"])} | {w["b1"]["label"]} | {w["priority"]} |')
    lines.extend(["","原生自评单独列在每轮记录中，仅自动核对的完整作答计入独立全对。"])
    ai=rep.get("ai")
    items={i["id"]:i for i in ai["items"]} if ai else {}
    if ai:lines.extend(["","## AI 复盘建议","",_plain(ai["summary"])])
    lines.extend(["","## 每轮记录与抽考顺序",""])
    for w in sorted(rep["words"],key=rank):
        lines.append(f'### {_plain(w["word"])}　·　{w["finding"]}')
        lines.extend(["",w["reason"]+" "+w["drill"],""])
        if w.get("comparison"):lines.extend([comparison_text(w),""])
        forms=w["b1"].get("by_form")
        if forms:
            lines.append("样题词形　"+"、".join(f"{k} × {sum(v)}" for k,v in forms.items()))
            lines.append("")
        for a in w["rounds"]:
            detail=(" · "+fields(a["errors"]) if a["errors"] else "")
            if a.get("ease") and a["mode"]=="reviewer":
                detail+=" · "+["","Again","Hard","Good","Easy"][a["ease"]]
            lines.append(f'- {a["start"]}　{MODES.get(a["mode"],a["mode"])}　{sec(a["ms"])}　{STATES.get(a["state"],"待确认")}{detail}')
            for x in a.get("corrections",[]):
                lines.append("  - "+_plain(f'{x["field"]}　{x["given"]} → {x["expected"]}　·　{x["reason"]}'))
        if w["focus_ms"] and set(w["focus_ms"])!={"reading"}:
            lines.extend(["","各栏停留　"+"、".join(f"{FIELD.get(k,k)} {sec(n)}" for k,n in w["focus_ms"].items())])
        if w["id"] in items:
            entry=items[w["id"]]
            lines.extend(["","AI 推测　"+_plain(entry["hypothesis"]),"","建议练习　"+_plain(entry["exercise"]),"","下次验证　"+_plain(entry["check"])])
        lines.append("")
    return "\n".join(lines)+"\n"

def folder(db):
    return db.folder/"time_reports"

def _replace(dest,content):
    tmp=dest.with_name("."+uid()+".tmp")
    try:
        with tmp.open("x",encoding="utf-8") as fp:
            os.chmod(tmp,0o600)
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp,dest)
    finally:
        tmp.unlink(missing_ok=True)

def refresh(db,only=None):
    """Write local files off the GUI thread. Dirty rows survive a crash or disk-full."""
    with _LOCK:
        with db.transaction(write=False) as c:
            pending=dict(c.execute("SELECT day,rev FROM time_dirty ORDER BY day"))
        if only:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",only):raise ValueError("日期无效")
            pending={only:pending.get(only)}
        for day,rev in pending.items():
            with db.transaction(write=False) as c:rows,history=_snapshot(c,day)
            if not rows:continue
            rep,bins=_make_report(day,rows,history)
            ai=db.get("time-ai:"+day)
            if ai and ai["key"]==digest(ai_request(rep)):
                rep["ai"]=ai["result"]
            dest=folder(db)
            dest.mkdir(mode=0o700,exist_ok=True)
            if dest.is_symlink():raise OSError("日报目录异常")
            _replace(dest/(day+".json"),json.dumps(rep,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
            _replace(dest/(day+".md"),markdown(rep))
            with db.transaction() as c:
                current=c.execute("SELECT rev FROM time_dirty WHERE day=?",(day,)).fetchone()
                if (current[0] if current else None)!=rev:continue
                _queue(c,rep,bins)
                c.execute("DELETE FROM time_dirty WHERE day=? AND rev=?",(day,rev))
        return len(pending)

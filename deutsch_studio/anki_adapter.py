"""Read Anki fields and Deckline. The only path to a rating is commit_native()."""
from __future__ import annotations

import json
import re
import sys
import time
from types import FunctionType
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from dataclasses import dataclass

from .engine import identity, required, question_fields, clean_prompt, day_at, evidence, update, DEFAULT
from .fields import adapt, grade
from .state import digest, dump, uid, enqueue, read, put

B1="歌德B1词汇（官方+教材）"
A2="歌德A2词汇"
MODELS={"德语A2词汇 (歌德)":"A2","德语B1词汇 (歌德+教材)":"B1"}
DECKLINE="1517382883"
APPROVED={"A2":"74e34ea41c74ac695258ed3477da82c6abb2b14fa39095a83eae010ca3c06e06",
          "B1":"82b21bbe51c38d0348e6ad04f4d477fc37df33e89dd0507576e1b01e36ffeff5"}

# Audited cloze Cmd+1 button and label only. Preserve the original contracts.
CLOZE_AUDIO={"A2":"750bc425eae7238d4e8d766a476f1c77bf934314644475ea0095f637021c4567",
             "B1":"843ec40ade0469f3be9e07d3f30d4a8e896bce45f6dcb0918dbf61af30356fb7"}

PASTEL={'A2': '1043f7d095ac8aae2af553f2418bd7bbbf38e16799e94e2522a54ea996ce20a9', 'B1': 'a1c27da710803f6c7c93998bf0c28490bc6cb134fa286c8f767c2c74457f5db8'}

def supported_template(n,level):
    return contract(n) in (APPROVED[level],CLOZE_AUDIO[level],PASTEL[level])

def contract(n):
    return digest([[f["name"] for f in n["flds"]],[[t["qfmt"],t["afmt"]] for t in n["tmpls"]]])



def _plan_read_only(helpers,stats):
    """Deckline 3.2.0's normal new-card accessor may save + refresh the GUI.

    Bind the existing quota functions to a private name table. Only replace the
    ledger-cleanup wrapper with Deckline's own query. Never patch its module,
    copy the scheduling formula, or change what the original add-on does.
    """
    original=vars(helpers)
    count=original.get("_count_new_cards_started_today")
    root=original.get("_compute_today_done_target_phase")
    if not callable(count) or not isinstance(root,FunctionType):
        raise ValueError("Deckline 缺少兼容的只读计数接口")
    def prohibit(*args,**kwargs):
        raise RuntimeError("只读模式禁止保存 Deckline 配置")
    scope={**original,"new_cards_started_today_for_deck":count,
           "_cfg_save":prohibit,"reconcile_daily_new_starts":prohibit}
    seen={"new_cards_started_today_for_deck","_cfg_save","reconcile_daily_new_starts"}
    todo=["_compute_today_done_target_phase"]
    while todo:
        name=todo.pop()
        if name in seen:continue
        seen.add(name)
        fn=original.get(name)
        if not isinstance(fn,FunctionType) or fn.__globals__ is not original:continue
        scoped=FunctionType(fn.__code__,scope,fn.__name__,fn.__defaults__,fn.__closure__)
        scoped.__kwdefaults__=fn.__kwdefaults__
        scope[name]=scoped
        todo.extend(fn.__code__.co_names)
    return scope["_compute_today_done_target_phase"](stats,queue_cap=True)


def deadline(col, cfg):
    did=col.decks.id_for_name(B1)
    conf=col.get_config("deadliner_cfg",{}) or {}
    raw=conf.get("deadlines",{}).get(str(did),{})
    result={"connected":False,"did":did,"exam":cfg["exam"],"phase":"unknown","target":None,
            "remaining":None,"done":None,"rollover":cfg["rollover"],"message":"未读取到 Deckline 当日目标"}
    try:
        if raw.get("enabled"):
            result["exam"]=datetime.strptime(raw["deadline"],"%d-%m-%Y").date().isoformat()
        h=sys.modules.get(DECKLINE+".core_mod.helpers")
        m=sys.modules.get(DECKLINE+".core_mod.models")
        if not h or not m or not did:
            return result
        s=m.get_deadline_stats_for_deck(did,use_cache=False)
        if s is None:
            return result
        done,target,phase=_plan_read_only(h,s)
        today=h.get_logical_today()
        result.update(connected=True,day=today.isoformat(),exam=s.deadline.isoformat(),done=done,target=target,
                      phase=phase,remaining=max(0,target-done),remaining_new=s.new,young=s.young,
                      mature=s.mature,progress=round(100*s.progress,1),delta=done-target,
                      cutoff=(s.deadline+timedelta(days=s.cutoff_offset)).isoformat(),
                      skip_days=sorted(s.skip_weekdays),skip_dates=sorted(map(str,s.skip_dates)),
                      start=s.start_date.isoformat(),rollover=h.get_new_day_start_hour(),
                      message="Deckline · "+str(getattr(sys.modules.get(DECKLINE+".changelog"),"DECKLINE_VERSION","已连接")))
    except (AttributeError,KeyError,LookupError,TypeError,ValueError,RuntimeError) as exc:
        result["message"]="Deckline 只读降级 · "+type(exc).__name__
    return result


def wordkey(word):
    return re.sub(r"^(?:der|die|das|sich)\s+","",word.strip()).replace("/","").strip()


def dashboard(col,cfg):
    dl=deadline(col,cfg)
    did=dl["did"]
    mid=col.models.id_for_name("德语B1词汇 (歌德+教材)")
    cutoff=int(col.sched.day_cutoff)*1000
    h=sys.modules.get(DECKLINE+".core_mod.helpers")
    start,end=h._today_epoch_ms_range() if dl["connected"] else (cutoff-86400000,cutoff)
    stats=col.db.all("""select c.id,n.sfld,min(r.id),max(r.id),min(r.type)
       from revlog r join cards c on r.cid=c.id join notes n on n.id=c.nid
       where n.mid=? and r.id>=? and r.id<? and r.ease between 1 and 4 and r.type in (0,1,2,3)
       group by c.id""",mid,start,end)
    old=set(col.db.list("""select distinct r.cid from revlog r join cards c on r.cid=c.id
         join notes n on n.id=c.nid where n.mid=? and r.id<? and r.ease between 1 and 4 and r.type in (0,1,2,3)""",mid,start))
    starts={wordkey(w) for cid,w,*_,t in stats if cid not in old and t==0}
    due=col.find_cards('is:due -is:suspended -is:buried note:"德语B1词汇 (歌德+教材)"') if mid else []
    pending=col.db.list("SELECT DISTINCT n.sfld FROM cards c JOIN notes n ON n.id=c.nid WHERE n.mid=? AND c.queue=0",mid)
    from .knowledge import MODEL
    source_mid=col.models.id_for_name(MODEL)
    added=col.db.list("SELECT flds FROM notes WHERE mid=? AND id>=? AND id<?",source_mid,start,end) if source_mid else []
    grammar=sum(len(parts:=raw.split("\x1f"))>=3 and parts[2] in ("口语","语法","写作") for raw in added)
    return dict(deadline=dl,fsrs=bool(col.get_config("fsrs",False)),due=len(due),starts=len(starts),
                old=len(set(row[0] for row in stats)&old),pending=len(set(map(wordkey,pending))),
                current=col.decks.current()["name"],deck_id=did,added=len(added),grammar=grammar)


def link_hash(fields):
    return digest([(k,fields.get(k,"")) for k in (
        "Word","MeaningCN","Type","GrammarQuizData","SenseDetails","QuizData")])

def links(db):
    result={}
    with db.transaction(write=False) as c:
        for r in c.execute("""SELECT m.* FROM mappings m WHERE status IN ('linked','managed')
              AND NOT EXISTS(SELECT 1 FROM issues i WHERE i.id=m.id OR i.id=json_extract(m.row,'$.card_id'))
              ORDER BY m.id"""):
            result.setdefault(r["nid"],[]).append((r["guid"],json.loads(r["row"])))
    return result

def managed(mapping,guid):
    matches=[row for g,row in (mapping or []) if g==guid and "stored" in row]
    return matches[0] if len(matches)==1 else None

def attached(mapping,guid,fields,sense,total):
    if not mapping:
        return None
    version=link_hash(fields)
    matches=[]
    for g,row in mapping:
        if g!=guid or row.get("linked_hash")!=version:
            continue
        if row.get("senses"):
            eligible=sense in row["senses"]
        elif row.get("sense"):
            eligible=sense==row["sense"]
        else:
            eligible=total==1
        if eligible:
            matches.append(row)
    return matches[0] if len(matches)==1 else None


def units(fields, guid, nid, cid, deck, *, mapping=None, tags=None, **extra):
    base="anki:"+guid
    out=[]
    senses=adapt(fields)
    for u in senses:
        if not u.get("fields",{}).get("lemma"):
            continue
        u.update(base=base,id=base+"/"+u["sense"],guid=guid,nid=nid,cid=cid,deck=deck,
                 tags=tags or [],module="词汇",**extra)
        row=attached(mapping,guid,fields,u["sense"],len(senses))
        if row:
            u.update(notion=row.get("card_id",""),module=row["module"],source=row.get("source",""),origin_hash=row.get("origin_hash",""),
                     hint=row.get("hint","") or u["hint"],origin=row["id"])
        if not u.get("notion") and (row or not mapping) and deck in ("A2","B1"):
            u["subject"]=dict(ref=digest(["word",base])[:32],title="Anki "+deck+" · "+u["word"],
                              module="词汇",source=u.get("source",""))
        out.append(u)
    return out


def catalog(col,db,scope="B1",tag="",module="",deck_name="",query=""):
    from .knowledge import as_unit, MODEL
    known=links(db)
    due=set(col.find_cards("is:due -is:suspended -is:buried"))
    selected=set(col.find_cards('deck:"'+deck_name.replace('"','')+'"')) if deck_name else None
    roster=[]
    for model,deck in {**MODELS, MODEL:"Notion"}.items():
        if scope not in ("全部",deck,"Notion") or (scope=="Notion" and not known):
            continue
        m=col.models.by_name(model)
        if not m:
            continue
        names=[f["name"] for f in m["flds"]]
        rows=col.db.all("""SELECT n.id,n.guid,n.flds,n.tags,c.id,c.queue,c.lapses,c.reps,c.did,c.odid
              FROM notes n JOIN cards c ON c.nid=n.id WHERE n.mid=? AND c.queue>=0
              ORDER BY CASE WHEN c.odid>0 THEN 0 ELSE 1 END,c.due,c.id""",m["id"])
        for nid,guid,raw,tags,cid,queue,lapses,reps,did,odid in rows:
            if selected is not None and cid not in selected:
                continue
            if tag and tag.casefold() not in tags.casefold().split():
                continue
            if scope=="Notion" and nid not in known:
                continue
            f=dict(zip(names,raw.split("\x1f")))
            flags=dict(due=cid in due,new=queue==0,lapses=lapses,reps=reps,priority=int(bool(odid)))
            if deck=="Notion":
                row=managed(known.get(nid),guid)
                if row is None:
                    continue
                if not all(f.get(k)==v for k,v in row["stored"].items()):
                    continue
                batch=[as_unit(row,guid,nid,cid,tags.split(),flags)]
            else:
                batch=units(f,guid,nid,cid,deck,mapping=known.get(nid),tags=tags.split(),**flags)
            for u in batch:
                if module and module!=u["module"]:
                    continue
                if scope=="Notion" and not u.get("origin"):
                    continue
                if query and query.casefold() not in (u["word"]+" "+u["prompt"]).casefold():
                    continue
                roster.append(u)
    return roster


def head(col):
    queued=col.sched.get_queued_cards(fetch_limit=1)
    if not queued.cards:
        return None,None
    return queued.cards[0],col.get_card(queued.cards[0].card.id)


def mark(col,card):
    return digest([card.id,card.reps,card.did,card.odid,card.queue,card.due,card.odue,
                   card.mod,col.db.scalar("select max(id) from revlog where cid=?",card.id),
                   card.note().guid,list(card.note().items())])


def native_question(col,db):
    """Do not jump ahead to another card, bury it, or pull a filtered preview forward."""
    reconcile(col,db)
    top,card=head(col)
    if not card:
        raise ValueError("当前牌组没有可用的原生任务")
    if card.queue!=0 and card.id not in col.find_cards(f"cid:{card.id} is:due"):
        raise ValueError("当前队首是提前学习或预览卡，请用 Anki 原生复习")
    if top.states.current.HasField("filtered") and not top.states.current.filtered.HasField("rescheduling"):
        raise ValueError("当前是预览筛选牌组，不支持自动评级")
    if db.get("reveal:"+str(card.id),0)>time.time():
        raise ValueError("刚看过答案，请稍后再独立复测，或按真实记忆情况完成原生复习")
    note=card.note()
    model=note.note_type()["name"]
    batch=[]
    if model in MODELS:
        if not supported_template(note.note_type(),MODELS[model]):
            raise ValueError("原卡模板或必填项已有变化，请改用 Anki 原生复习")
        batch=units(dict(note.items()),note.guid,note.id,card.id,MODELS[model],mapping=links(db).get(note.id))
    else:
        from .knowledge import MODEL, as_unit, NAMES, FRONT, BACK
        item=managed(links(db).get(note.id),note.guid)
        if (model==MODEL and item and all(note[k]==v for k,v in item["stored"].items())
                and contract(note.note_type())==digest([list(NAMES),[[FRONT+"</section>",BACK]]])):
            u=as_unit(item,note.guid,note.id,card.id,[],{})
            if not u.get("open"):
                batch=[u]
    if not batch or card.ord!=0:
        raise ValueError("当前任务需要人工判断，请使用原生复习")
    # A card may have multiple meanings. Require their complete union and ask shared forms once.
    prompts=[]
    seen=set()
    for u in batch:
        for key in question_fields(u):
            key_id=identity(u,key)
            # Share the prompt only. Keep historical per-sense IDs unchanged.
            if u.get("kind")=="noun" and key in ("article","plural","genitive","dative","accusative","declension_class"):
                key_id=(u["base"],tuple(sorted(u["fields"].get("lemma",[]))),key,
                        tuple(sorted(u["fields"][key])),key in u.get("optional",[]),bool(u.get("plural_only")))
            if u.get("kind")=="verb" and key.startswith("present_"):
                key_id=(u["base"],tuple(sorted(u["fields"].get("lemma",[]))),key,tuple(sorted(u["fields"][key])))
            if key_id not in seen:
                seen.add(key_id)
                prompts.append((len(prompts),u["sense"],key))
    if not prompts or any(not required(u) for u in batch):
        raise ValueError("没有完整可评估的字段，已保留原生任务")
    return dict(id=uid(),mark=mark(col,card),cid=card.id,units=batch,keys=prompts,started=time.time(),
                deck=col.decks.current()["name"],queue=card.queue)


def native_grade(q,answers,assisted=False):
    if assisted:
        raise ValueError("已用提示或粘贴，仅供练习，不提交原生评级")
    if set(answers)!={str(i) for i,_,_ in q["keys"]}:
        raise ValueError("整卡字段不完整，未提交")
    by={u["sense"]:u for u in q["units"]}
    result={}
    for i,sense,k in q["keys"]:
        v=answers[str(i)].strip()
        r=grade(k,v,by[sense]["fields"][k])
        if r["error"]=="unavailable" or r["correct"] is None:
            raise ValueError("参考答案不确定，未提交")
        result[str(i)]={**r,"given":v,"independent":r["correct"] and not r["skipped"]}
    return result,3 if all(r["correct"] for r in result.values()) else 1


@dataclass
class NativeResult:
    changes: object
    rating: int
    graded: dict
    cid: int


def commit_native(col,db,q,answers,assisted=False,*,active_ms=None):
    """Single boundary for writes. Reservation survives a crash; stale reservations are not replayed."""
    from anki.scheduler.v3 import CardAnswer
    top,card=head(col)
    if card is None or card.id!=q["cid"] or mark(col,card)!=q["mark"]:
        raise ValueError("队首或卡片已改变，未重复提交")
    fresh=native_question(col,db)
    if q["keys"]!=fresh["keys"] or q["units"]!=fresh["units"] or q["mark"]!=fresh["mark"]:
        raise ValueError("整卡字段或资料发生变化")
    results,rating=native_grade(fresh,answers,assisted)
    rating_enum=CardAnswer.GOOD if rating==3 else CardAnswer.AGAIN
    card.start_timer()
    answer=col.sched.build_answer(card=card,states=top.states,rating=rating_enum)
    elapsed=max(0,int((time.time()-q["started"])*1000) if active_ms is None else int(active_ms))
    answer.milliseconds_taken=min(elapsed,int(card.time_limit()))
    with db.transaction() as c:
        if not c.execute("INSERT OR IGNORE INTO native(id,cid,mark,status,at,rating) VALUES(?,?,?,'reserved',?,?)",
                         (q["id"],card.id,q["mark"],time.time(),rating)).rowcount:
            raise ValueError("此原生作答已处理或待核查，禁止重试")
    previous=col.db.scalar("select max(id) from revlog where cid=?",card.id) or 0
    changes=col.sched.answer_card(answer)
    log=col.db.all("SELECT id,ease FROM revlog WHERE cid=? AND id>?",card.id,previous)
    if len(log)!=1 or log[0][1]!=rating:
        raise ValueError("原生评级回执待核查，系统不会自动重试")
    log_id=log[0][0]
    now=time.time()
    cfg={**DEFAULT,**db.get("settings",{})}
    cfg["rollover"]=deadline(col,cfg)["rollover"]
    day=day_at(now,cfg)
    with db.transaction() as c:
        c.execute("UPDATE native SET status='applied',revlog=? WHERE id=?",(log_id,q["id"]))
        from .timing import finalize,grade_detail
        timing=grade_detail(dict(graded=results,valid=True,assisted=False),{str(i):k for i,s,k in q["keys"]})
        measured=finalize(c,q["id"],*timing,log_id=log_id,ease=rating)
        if measured and len(q["units"])>1:
            failed={sense for i,sense,k in q["keys"] if results[str(i)]["correct"] is False}
            # A local retest can target the failed sense. The whole card's
            # aggregate still has no external target if ownership is mixed.
            if len(failed)==1:
                specific=next(u for u in q["units"] if u["sense"] in failed)
                c.execute("UPDATE word_time SET topic=? WHERE token=?",
                          (digest(specific["id"])[:24],q["id"]))
        fields={}
        for u in q["units"]:
            part={k:results[str(i)] for i,s,k in q["keys"] if s==u["sense"]}
            for k,r in part.items():
                if r["skipped"]:continue
                fk=identity(u,k)
                existing=c.execute("SELECT v FROM fields WHERE k=?",(fk,)).fetchone()
                prior=json.loads(existing[0]) if existing else None
                value=update(prior,r,day=day,ts=now,cfg=cfg,ordinal=read(c,"ordinal",0)+1)
                fields[fk]=[prior,value]
                c.execute("INSERT OR REPLACE INTO fields VALUES(?,?)",(fk,dump(value)))
            if not u.get("notion") and not u.get("subject"):
                continue
            event=evidence(q["id"]+u["sense"],u,dict(valid=True,assisted=False,graded=part,clock=now),day,native=True)
            if event:
                event["native_id"]=q["id"]
                event["log_id"]=log_id
                enqueue(c,"notion",event,90)
        c.execute("UPDATE native SET detail=? WHERE id=?",(dump(fields),q["id"]))
        # Old sprint snapshots cannot undo evidence learned in a later native review.
        put(c,"undo",None)
        put(c,"ordinal",read(c,"ordinal",0)+1)
    return NativeResult(changes,rating,results,q["cid"])


def reconcile(col,db):
    """Check exact receipts before network delivery, on undo, after sync and at next startup."""
    from .timing import ungrade
    with db.transaction(write=False) as c:
        pending=c.execute("SELECT * FROM native WHERE status='applied' AND revlog IS NOT NULL ORDER BY at DESC").fetchall()
        manual=c.execute("SELECT token,log_id,cid,ease FROM word_time WHERE mode='reviewer' AND state='rated' AND log_id IS NOT NULL").fetchall()
    stale=[]
    for start in range(0,len(manual),400):
        chunk=manual[start:start+400]
        ids=[r["log_id"] for r in chunk]
        sql="SELECT id,cid,ease FROM revlog WHERE id IN ("+",".join("?" for _ in ids)+")"
        present={tuple(r) for r in col.db.all(sql,*ids)}
        stale.extend(r["token"] for r in chunk if (r["log_id"],r["cid"],r["ease"]) not in present)
    if stale:
        with db.transaction() as c:
            for token in stale:ungrade(c,token)
    if not pending:return
    actual=set()
    for start in range(0,len(pending),400):
        ids=[r["revlog"] for r in pending[start:start+400]]
        sql="SELECT id,cid,ease FROM revlog WHERE id IN ("+",".join("?" for _ in ids)+")"
        actual.update(tuple(r) for r in col.db.all(sql,*ids))
    missing=[r for r in pending if (r["revlog"],r["cid"],r["rating"]) not in actual]
    if not missing:return
    with db.transaction() as c:
        for r in missing:
            if not c.execute("UPDATE native SET status='undone',mark=? WHERE id=? AND status='applied'",("undone:"+r["id"],r["id"])).rowcount:
                continue
            ungrade(c,r["id"])
            for fk,(old,new) in json.loads(r["detail"] or "{}").items():
                row=c.execute("SELECT v FROM fields WHERE k=?",(fk,)).fetchone()
                if row and json.loads(row[0])==new:
                    if old:c.execute("UPDATE fields SET v=? WHERE k=?",(dump(old),fk))
                    else:c.execute("DELETE FROM fields WHERE k=?",(fk,))
                elif row:
                    # Preserve subsequent attempts as an audit trail, require fresh mastery verification.
                    v=json.loads(row[0])
                    v.update(sufficient=False,days=[],chain=0,weak=True,level=-1)
                    c.execute("UPDATE fields SET v=? WHERE k=?",(dump(v),fk))
            for out in c.execute("SELECT id,status,receipt,body FROM outbox WHERE substr(id,1,32)=?",(r["id"],)).fetchall():
                if out["status"]=="ready" and not out["receipt"]:
                    c.execute("DELETE FROM outbox WHERE id=?",(out["id"],))
                else:
                    c.execute("UPDATE outbox SET status='review',error='native_undo' WHERE id=?",(out["id"],))
            put(c,"undo",None)
            put(c,"ordinal",max(0,read(c,"ordinal",0)-1))


def prepare_delivery(col,db):
    """Reconcile native receipts and derive current dates from Anki, never from a practice event."""
    reconcile(col,db)
    cfg=db.get("settings",{})
    if not cfg.get("push") or cfg.get("disabled"):return
    by_card={}
    for nid,mappings in links(db).items():
        for guid,r in mappings:
            if r.get("card_id"):
                by_card.setdefault(r["card_id"],[]).append((nid,guid,r))
    pending={}
    if col.get_config("fsrs",False):
        for key,batch in by_card.items():
            if len(batch)!=1:continue
            nid,guid,r=batch[0]
            if not r.get("origin_hash") or not col.db.scalar("SELECT 1 FROM notes WHERE id=? AND guid=?",nid,guid):continue
            note=col.get_note(nid)
            values=dict(note.items())
            if "stored" in r:
                if values!=r["stored"]:continue
            elif r.get("linked_hash")!=link_hash(values):
                continue
            cards=note.cards()
            if len(cards)!=1:continue
            current=cards[0]
            if current.queue!=2 or current.odid or not current.memory_state:continue
            log_id=col.db.scalar("SELECT max(id) FROM revlog WHERE cid=? AND ease IN (1,2,3,4) AND type IN (0,1,2,3)",current.id)
            if not log_id:continue
            due=datetime.fromtimestamp(col.sched.day_cutoff).date()+timedelta(days=current.due-col.sched.today-1)
            eid="mirror-"+key
            pending[eid]=dict(id=eid,card_id=key,origin_hash=r["origin_hash"],mode="fsrs",fsrs_verified=True,
                              fsrs_next=due.isoformat(),log_id=log_id)
    with db.transaction() as conn:
        current={row["id"]:row for row in conn.execute("SELECT * FROM outbox WHERE lane='mirror'")}
        for eid in current.keys()-pending.keys():
            conn.execute("DELETE FROM outbox WHERE id=? AND lane='mirror'",(eid,))
        for eid,event in pending.items():
            if eid in current and json.loads(current[eid]["body"])==event:continue
            # Coalesce prior dates and leave a 90 second window for a native undo.
            conn.execute("""INSERT OR REPLACE INTO outbox(id,lane,body,due) VALUES(?,'mirror',?,?)""",
                         (eid,dump(event),max(time.time(),event["log_id"]/1000+90)))

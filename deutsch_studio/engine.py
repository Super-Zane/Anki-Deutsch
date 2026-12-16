"""Deterministic, UI-independent sprint scheduler. Nothing here imports Anki."""
from __future__ import annotations

import json
import re
import time
from copy import deepcopy
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .fields import grade, LABELS
from .noun_input import DRAFT as NOUN_DRAFT
from .state import digest, dump, enqueue, put, read, uid

DEFAULT = dict(zone="Asia/Shanghai", exam="2027-01-16", gap=3, wins=2, stable_days=2,
               checks=[3,7,14], max_errors=4, task_routes=True, auto_advance=False, feedback_ms=1250, wrong_ms=4800,
               count=20, minutes=0, variants={}, disabled=False, sync=False, push=False,
               sync_minutes=5, auto_import=False, rollover=4, slow_audio=False,
               weights={"weak":65,"due":38,"new":29,"exam":14,"check":45,"source":26,
                        "recent":16,"cost":7,"stable":22,"cross":8,"priority":12})
LABEL = {**LABELS, "text":"德语作答", "order":"重组完整句子", "usage":"语境填空",
         "transfer":"新语境造句", "listen":"听写", "recognize":"德语 → 中文"}
STAGES = {"unseen":"未验证","learning":"学习中","weak":"薄弱","consolidating":"待巩固","stable":"稳定","check":"待抽查"}


def day_at(ts, cfg):
    return (datetime.fromtimestamp(ts,ZoneInfo(cfg["zone"]))-timedelta(hours=cfg["rollover"])).date().isoformat()


def later(day, days):
    return (date.fromisoformat(day)+timedelta(days=days)).isoformat()


def identity(u, field):
    # Do not let edits to instructions invalidate unrelated forms or merge two senses.
    scope = u.get("shared", {}).get(field, u["sense"])
    if field in ("lemma", "listen") and u.get("kind") not in ("sentence","knowledge"):
        scope = "word"
    tested=sorted(u["fields"][field])
    if field in ("text","order","transfer","usage","meaning","recognize"):
        tested=[tested,u.get("prompt",""),u.get("target","")]
        if field in ("transfer","usage"):
            tested.append(u.get("example",""))
    return u["base"] + "/" + scope + "/" + field + "/" + digest(tested)[:18]


def stage(s, day):
    if not s:
        return "unseen"
    if s["weak"]:
        return "weak"
    if s.get("due","9999") <= day:
        return "check"
    if s["sufficient"]:
        return "stable"
    return "consolidating" if s["independent"] else "learning"


def update(prev, result, *, day, ts, cfg, ordinal, assisted=False, transfer=False):
    """Advance a single tested field. Skipped and unjudged fields never call this function."""
    s = deepcopy(prev or dict(attempts=0,independent=0,errors=0,assisted=0,days=[],last_ok=None,
                              last_error=None,types={},cross=0,cross_ok=0,transfers=0,
                              weak=False,chain=0,level=-1,sufficient=False))
    s["attempts"] += 1
    correct = result["correct"]
    different = bool(s.get("last_day") and s["last_day"]!=day)
    independent = correct and not assisted
    if different and not assisted:
        s["cross"] += 1
        s["cross_ok"] += int(correct)
    s["last_day"] = day
    s["last"] = ts
    result.update(independent=independent,cross=different and not assisted,transfer=transfer and not assisted)
    if not independent:
        if correct:
            s["assisted"] += 1
        else:
            s["errors"] += 1
            s["last_error"] = ts
            e = result["error"] or "unknown"
            s["types"][e] = s["types"].get(e,0)+1
        s.update(weak=True,chain=0,level=-1,days=[],sufficient=False,due=later(day,1))
    else:
        s["last_ok"] = ts
        s["independent"] += 1
        if transfer:
            s["transfers"] += 1
        fresh = day not in s["days"]
        if fresh:
            s["days"] = (s["days"]+[day])[-max(8,cfg["stable_days"]):]
        s["chain"] += 1
        if s["chain"]>=cfg["wins"]:
            s["weak"]=False
        if not s["weak"] and len(s["days"])>=cfg["stable_days"]:
            if not s["sufficient"] or (fresh and s.get("due","")<=day):
                s["level"] = min(s["level"]+1,len(cfg["checks"])-1)
                s["due"] = later(day,cfg["checks"][s["level"]])
            s["sufficient"]=True
        else:
            s["due"]=later(day,1)
    s["after"]=ordinal+cfg["gap"] if s["weak"] else 0
    s["stage"]=stage(s,day)
    return s


def verb_reference(u):
    """Only suppress attested forms predictable from this infinitive."""
    if u.get("kind")!="verb":return set()
    f=u["fields"]
    hidden={"separable"} & f.keys()
    for key,person in (("present_ich","ich"),("present_du","du"),("present_er","er")):
        if key not in f:continue
        for raw in f[key]:
            form=raw.removeprefix(person+" ")
            base,_,tail=form.partition(" ")
            tail=re.sub(r"^\(?(?:mich|dich|sich|mir|dir)\)?(?: +etwas)?(?: +|$)","",tail)
            for lemma in f.get("lemma",[]):
                verb=lemma.removeprefix("sich ").replace("/","")
                if tail:
                    if verb.startswith(tail+" "):verb=verb[len(tail)+1:]
                    elif verb.startswith(tail) and " " not in tail:verb=verb[len(tail):]
                    else:continue
                if not verb.isalpha() or not verb.endswith(("en","eln","ern")):continue
                stem=verb[:-2] if verb.endswith("en") else verb[:-1]
                if not stem:continue
                extra=bool(re.search(r"(?:[dt]|[^aeiouäöüyhlrmn][mn]|chn)$",stem))
                endings={"ich":"e","du":"est" if extra else "t" if stem.endswith(("s","ß","x","z")) else "st",
                         "er":"et" if extra else "t"}
                regular={stem+endings[person]}
                if person=="ich" and stem.endswith("el"):regular.add(stem[:-2]+"le")
                if base in regular:
                    hidden.add(key)
                    break
    return hidden


def required(u):
    fields=u["fields"]
    skip={"meaning","recognize","order","transfer","usage","listen"} if "lemma" in fields else set()
    if "participle" in fields and "aux" in fields:
        skip.add("perfect")
    skip.update(u.get("optional",[]))
    skip.update(verb_reference(u))
    if u.get("plural_only"):
        # The lemma is already the complete plural spelling, asked only once.
        skip.add("plural")
    return [k for k in fields if k not in skip]


def question_fields(u):
    keys=required(u)
    # Keep the same prompt for count and mass nouns. A genuinely optional
    # blank is skipped by grade(), while a supplied answer is still checked.
    if (u.get("kind")=="noun" and "lemma" in keys and "article" in keys
            and not u.get("plural_only") and "plural" not in keys
            and u["fields"].get("plural",[])[:1]==["kein Plural"]):
        keys.append("plural")
    return keys


def visible(u, mode, history, day, *, retry=False, full=False):
    f=u["fields"]
    if mode in ("listen","recognize","meaning","transfer","usage","order") and mode in f:
        return [mode]
    if mode=="spell" and "lemma" in f:
        return ["lemma"]
    req=question_fields(u)
    if full:
        return req
    enabled=[]
    reference=verb_reference(u)
    for k in f:
        if k in reference:continue
        if k not in req and (k not in u.get("optional",[]) or k=="perfect" and "aux" in f and "participle" in f):
            continue
        s=history.get(identity(u,k))
        st=stage(s,day)
        if k=="lemma" or st in ("check","weak") or (k in req and st!="stable" and (not retry or not s)):
            enabled.append(k)
    return enabled or req[:1]


def priority(u, hist, cfg, day, now, deadline, burden):
    """An interpretable ranking, not a probability."""
    fields=[hist.get(identity(u,k)) for k in required(u)]
    states=[stage(s,day) for s in fields]
    last=max([s["last"] for s in fields if s]+[0])
    w=cfg["weights"]
    days=max(0,(date.fromisoformat(deadline.get("exam") or cfg["exam"])-date.fromisoformat(day)).days)
    new_goal=deadline.get("phase")=="new" and deadline.get("remaining",0)>0
    score=w["weak"]*int("weak" in states)+w["check"]*int("check" in states)
    score+=w["priority"]*min(2,u.get("priority",0))+w["due"]*bool(u.get("due"))
    score+=w["exam"]*(30/(30+days))*int(u.get("deck")=="B1")
    score+=w["new"]*bool(u.get("new"))*(1.3 if new_goal and u.get("deck")=="B1" else .3)
    score+=w["source"]*bool(u.get("notion"))*int(not last)
    score+=w["cross"]*any(s and s["last_day"]!=day and not s["sufficient"] for s in fields)
    score-=w["stable"]*int(bool(states) and all(t=="stable" for t in states))
    score-=w["recent"]*max(0,1-(now-last)/86400)
    score-=w["cost"]*min(2,len(fields)/8)*min(1,burden/100)
    score+=min(10,u.get("lapses",0))*1.5
    score-=min(8,sum(s["attempts"] for s in fields if s)/max(1,len(fields))*.35)
    return round(score,4)


def clean_prompt(text, choices):
    text=re.sub(r"<[^>]*>", " ",text)
    for answer in sorted(set(choices),key=len,reverse=True):
        if answer:
            text=re.sub(r"(?<![a-zA-ZäöüÄÖÜß])"+re.escape(answer)+r"(?![a-zA-ZäöüÄÖÜß])","____",text,flags=re.I)
    return text.strip()


def prepare(u, mode, hist, day):
    u=deepcopy(u)
    f=u["fields"]
    if mode=="weak":
        # A spelling win cannot repair a dictation, usage, or recognition error.
        for direction in ("listen","usage","meaning","recognize","order"):
            if direction=="order" and "text" not in f or direction!="order" and "lemma" not in f:
                continue
            if direction in ("meaning","recognize") and "meaning" not in f:
                continue
            probe=prepare(u,direction,hist,day)
            if direction in probe["fields"] and probe["task"]==direction and stage(hist.get(identity(probe,direction)),day) in ("weak","check"):
                return probe
    if mode in ("mixed","sprint","weak") and "lemma" in f:
        s=hist.get(identity(u,"lemma"))
        if mode=="mixed" and s and stage(s,day)=="stable" and not any(
                stage(hist.get(identity(u,k)),day) in ("weak","check","unseen") for k in required(u)):
            mode="usage" if u.get("example") else "listen"
        elif mode=="mixed" and not s and u.get("new") and "meaning" in f:
            mode="recognize"
    if mode in ("listen","usage") and "lemma" in f:
        f[mode]=f["lemma"][:]
    if mode=="usage":
        sentence=u.get("example","")
        cloze=clean_prompt(sentence,f.get("lemma",[]))
        if cloze and cloze!=sentence and "____" in cloze:
            u["exercise"]=cloze
        else:
            mode="sprint"
    if mode=="recognize" and "meaning" in f:
        f["recognize"]=f["meaning"][:]
    if mode=="order" and "text" in f:
        answer=f["text"][0]
        f["order"]=[answer]
        tokens=answer.split()
        u["exercise"]="  ·  ".join(sorted(tokens,key=lambda x:digest([x,u["id"]])))
    u["task"]=mode
    return u


def private_input(text):
    """Withhold likely contact details, credentials and long account identifiers from providers."""
    return bool(re.search(r"(?i)(?:https?://|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b(?:gsk_|ntn_|secret_|sk-)[a-z0-9_-]{12,}|(?:密码|令牌|password|bearer|api[_ -]?key)\s*[:=： ]\s*\S+|(?<!\d)\d{11,}(?!\d))",text))

def evidence(eid, unit, result, day, *, native=False):
    if (not unit.get("notion") and not unit.get("subject")) or not result.get("valid") or unit.get("task")=="generated":
        return None
    tests=result["graded"]
    bad=[k for k,r in tests.items() if r.get("correct") is False]
    gain=[k for k,r in tests.items() if r.get("independent") and (r.get("cross") or r.get("transfer"))]
    if not bad and not gain:
        return None
    keys=bad or gain
    first=tests[keys[0]]
    if private_input(unit["prompt"]) or any(private_input(t["given"]) or private_input(t["expected"]) for t in tests.values()):
        return None
    event=dict(id=eid,card_id=unit.get("notion",""),verified=True,kind="correction" if bad else "retest",
                occurred=day,mode="fsrs" if native else "sprint",priority="高" if bad else "中",
                field="、".join(LABEL.get(k,k) for k in keys)[:140],
                observation=("原生完整复习" if native else "额外冲刺")+" · "+unit["prompt"][:110]+
                (" · 需巩固 " if bad else " · 独立复测通过 ")+
                "；".join(f"{LABEL.get(k,k)} {tests[k]['given'][:65]} → {tests[k]['expected'][:65]}" for k in keys)[:520],
                given=first["given"][:180],expected=first["expected"][:180],error_type=first.get("error",""),
                hint_used=result["assisted"],independent_correct=not bool(bad),cross_day=bool(first.get("cross")),
                transfer=bool(first.get("transfer")),next_training="穿插后独立回忆，再跨日检查" if bad else "换一个情境检验表达")
    if not event["card_id"]:
        event["subject"]=unit["subject"]
    elif unit.get("origin_hash"):
        event["origin_hash"]=unit["origin_hash"]
    if result.get("clock"):
        event["sequence_ms"]=int(result["clock"]*1000)
    return event


class Sprint:
    """Transaction commits the answer, card state, undo snapshot and delivery events together."""
    def __init__(self, state, cfg=None, clock=time.time):
        self.db=state
        self.cfg={**DEFAULT,**(cfg or {})}
        self.clock=clock
        self.session=state.get("session") or {}
        self.pool=state.get("pool",{})
        self.hist=state.fields()
        self.ordinal=state.get("ordinal",0)
        self.recent=state.get("recent_recall",{})

    @property
    def day(self):
        return day_at(self.clock(),self.cfg)

    @staticmethod
    def _unfinished(session):
        return bool(session and session.get("queue") and
                    (not session["seconds"] or session["ms"]<session["seconds"]*1000))

    @staticmethod
    def _switch(c,incoming,pool):
        """Ordinary practice and the daily slow-word quiz each have a resume slot."""
        old=read(c,"session",{})
        if old.get("mode")=="daily":
            put(c,"daily_saved",dict(session=old,pool=read(c,"pool",{})))
            previous=read(c,"before_daily") or {}
            old=previous.get("session",{})
            put(c,"pool",previous.get("pool",{}))
        if incoming.get("mode")=="daily":
            put(c,"before_daily",dict(session=old,pool=read(c,"pool",{})))
        elif (old.get("mode")=="timed")!=(incoming.get("mode")=="timed"):
            keep=dict(session=old,pool=read(c,"pool",{})) if Sprint._unfinished(old) else None
            put(c,"parked",keep)
        put(c,"session",incoming)
        put(c,"pool",pool)
        # Undo would restore the old queue and overwrite newer field evidence.
        put(c,"undo",None)

    def resume_slot(self,slot):
        with self.db.transaction() as c:
            self._guard(c,self.session["token"])
            saved=read(c,slot)
            if not saved or not self._unfinished(saved["session"]):raise ValueError("抽考已结束")
            self._switch(c,saved["session"],saved["pool"])
        self.session,self.pool=saved["session"],saved["pool"]
        return self.current()

    def restore_other(self):
        with self.db.transaction() as c:
            self._guard(c,self.session["token"])
            other=read(c,"parked")
            if not other or not self._unfinished(other["session"]):
                raise ValueError("另一组练习已结束")
            self._switch(c,other["session"],other["pool"])
        self.session,self.pool=other["session"],other["pool"]
        return self.current()

    def start(self, units, mode="sprint", count=None, seconds=0, deadline=None, *, targets=None):
        if mode in ("transfer","generated","output"):
            raise ValueError("请从首页进入独立输出练习")
        cfg=self.cfg
        now=self.clock()
        day=self.day
        burden=self.db.summary(day)["attempts"]
        def rank(u):
            position=targets.get(u["id"],len(targets)) if targets is not None else 0
            return (position,-priority(u,self.hist,cfg,day,now,deadline or {},burden))
        pool={}
        waiting=[]
        target=count or cfg["count"]
        reserve=min(48,cfg["gap"]*max(2,min(cfg["wins"]+1,6)))
        # Resolve weakness by the actual target mode, including fields only built
        # for recall in a given direction. Avoid preparing thousands of unused items.
        tracked={k.rsplit("/",3)[0] for k,s in self.hist.items() if stage(s,day) in ("weak","check")}
        for u in sorted(units,key=rank):
            if u.get("task") in ("transfer","generated","output"):
                continue
            candidate=mode!="weak" or u.get("lapses") or u["base"] in tracked
            if targets is not None:
                candidate=u["id"] in targets
            if not candidate and len(waiting)>=reserve:
                continue
            if mode in ("spell","listen","meaning","usage") and "lemma" not in u["fields"]:
                continue
            if mode=="meaning" and "meaning" not in u["fields"]:
                continue
            if mode=="order" and ("text" not in u["fields"] or len(u["fields"]["text"][0].split())<3):
                continue
            item=prepare(u,mode if candidate else "sprint",self.hist,day)
            if mode=="weak" and candidate:
                candidate=u.get("lapses") or any(stage(self.hist.get(identity(item,k)),day) in ("weak","check") for k in item["fields"] if k not in verb_reference(item))
            if mode=="usage" and item["task"]!="usage":
                continue
            if not required(item):
                continue
            if candidate and len(pool)<target:
                pool[u["id"]]=item
            elif len(waiting)<reserve:
                waiting.append(item)
            if len(pool)>=target and len(waiting)>=reserve:
                break
        if not pool:
            raise ValueError("这个范围暂时没有可练内容。请调整专项、标签或牌组。")
        self.pool=pool
        self.session=dict(id=uid(),queue=list(pool),pending={},passed=[],deferred=[],skipped=[],errors={},
                          seen={},mode=mode,token=uid(),seconds=seconds,ms=0,total=len(pool),attempts=0,assisted=False,draft={},
                          reserve=[it["id"] for it in waiting],spacers=0)
        if mode=="daily":self.session["daily_day"]=day
        self.pool.update((it["id"],it) for it in waiting)
        with self.db.transaction() as c:
            self._switch(c,self.session,self.pool)
        return self.current()

    def current(self):
        a=self.session
        if not a.get("queue") or a["seconds"] and a["ms"]>=a["seconds"]*1000:
            return None
        for key in a["queue"]+a.get("reserve",[]):
            u=self.pool[key]
            if u.get("task") in ("transfer","generated","output"):
                continue
            spacer=key not in a["queue"]
            if spacer and any(self.pool[other]["base"]==u["base"] for other in a["queue"]):
                continue
            valid_after=max([self.hist.get(identity(u,k),{}).get("after",0) for k in (u.get("drill_fields") or u["fields"])]+[0])
            if self.ordinal<max(valid_after,a.get("delay",{}).get(key,0)):
                continue
            keys=u.get("drill_fields") or visible(u,u["task"],self.hist,self.day,retry=bool(a["seen"].get(key)))
            task=u["task"]
            prompt=u["prompt"]
            if task=="daily" and keys==["meaning"]:
                prompt=u["word"]
            elif task=="daily" and "lemma" not in keys:
                prompt=u["fields"]["lemma"][0]+"　·　"+prompt
            elif task in ("recognize","meaning"):
                prompt=u["word"]
            elif task=="listen":
                prompt="请听发音，写出完整单词"
            elif task in ("order","usage"):
                prompt=u["exercise"]
            elif "lemma" in keys:
                prompt=clean_prompt(prompt,u["fields"]["lemma"])
            return dict(unit=u,keys=keys,prompt=prompt,token=a["token"],task=task,spacer=spacer)
        return None

    def _check(self, token):
        q=self.current()
        if not q or token!=q["token"]:
            raise ValueError("该题已经处理")
        return q

    def draft(self, token, answers, assisted=False, elapsed=0):
        self._check(token)
        self.session["draft"]=answers
        self.session["assisted"] |= bool(assisted)
        self.session["elapsed"]=elapsed
        with self.db.transaction() as c:
            self._guard(c,token)
            put(c,"session",self.session)

    @staticmethod
    def _guard(c,token):
        if read(c,"session",{}).get("token")!=token:
            raise ValueError("学习状态已更新，请重新打开")

    def submit(self,token,answers,ms=0,*,assisted=False,ai=None,skip=False,heard=False,pending=None,raw_draft=None):
        q=self._check(token)
        u=q["unit"]
        if q["task"]=="listen" and not heard and not skip:
            raise ValueError("先播放音频，再提交听写")
        prev=self.session
        a=deepcopy(prev)
        key=u["id"]
        now=self.clock()
        day=self.day
        until,ordinal_due=self.recent.get(u["base"],[0,0])
        assisted=bool(assisted or prev["assisted"] or (now<until and self.ordinal<ordinal_due))
        graded={}
        changed={}
        failures=[]
        ordinal=self.ordinal+1
        tested=list(q["keys"])
        if u.get("kind")=="noun" and "lemma" in tested and NOUN_DRAFT in (raw_draft or {}):
            # A short retry can also contain a voluntarily retyped article or
            # plural. Surface a new error, but don't award hidden successes.
            tested.extend(k for k in ("article","plural")
                          if k not in tested and k in u["fields"] and answers.get(k,"").strip())
        for k in ([] if skip else tested):
            v=answers.get(k,"").strip()[:1500]
            opts=u["fields"][k][:]
            opts+=self.cfg.get("variants",{}).get(identity(u,k),[])
            r=grade(k,v,opts)
            if k not in q["keys"] and r["correct"]:
                continue
            if r.get("skipped"):
                prior_state=self.hist.get(identity(u,k))
                if not u.get("drill_fields") and stage(prior_state,day) not in ("weak","check"):
                    continue
                r.update(skipped=False,correct=False,error="missing")
            semantic=k in ("recognize","meaning") or (k=="text" and u.get("open"))
            if semantic and v and not r["correct"]:
                r.update(correct=None,error="待复核",diff=[])
                if ai and ai.get("status")=="ok":
                    verdict=ai["result"]
                    checks=[verdict["semantic_correct"],verdict["grammar_correct"],verdict["target_met"]]
                    if not verdict["uncertainty"]["uncertain"] and all(type(v) is bool for v in checks) and verdict["fields"].get(k) in ("correct","partial","incorrect"):
                        ok=all(checks) and verdict["fields"][k]=="correct"
                        r.update(correct=ok,error="" if ok else "未完成指定目标" if not checks[2] and checks[0] else "语义或语法",explanation=verdict["explanation"],correction=verdict["correction"])
            r.update(given=v,independent=False)
            graded[k]=r
            ik=identity(u,k)
            if r["correct"] is None:
                continue
            s=update(self.hist.get(ik),r,day=day,ts=now,cfg=self.cfg,ordinal=ordinal,
                     assisted=assisted)
            changed[ik]=s
            if s["weak"]:
                failures.append(k)
        unknown=any(r["correct"] is None for r in graded.values())
        valid=bool(changed) and not unknown
        result=dict(graded=graded,assisted=assisted,valid=valid,passed=False,clock=now,skipped=skip,
                    prompt=q["prompt"],answer_count=len(answers))
        a["reserve" if q["spacer"] else "queue"].remove(key)
        a["pending"].pop(key,None)
        if q["spacer"]:
            a["spacers"]+=int(not skip)
            result["spacer"]=True
        elif skip:
            a["skipped"].append(key)
        elif not valid:
            a["deferred"].append(key)
        elif q["task"]=="recognize" and not failures:
            a["queue"].append(key)
            a.setdefault("promoted",[]).append(key)
            a.setdefault("delay",{})[key]=ordinal+self.cfg["gap"]
        elif failures:
            if any(not r["independent"] for r in graded.values()):
                a["errors"][key]=a["errors"].get(key,0)+1
            if a["errors"].get(key,0)>=self.cfg["max_errors"]:
                a["deferred"].append(key)
                result["break"]=True
            else:
                a["queue"].insert(min(len(a["queue"]),self.cfg["gap"]),key)
                a["pending"][key]=failures
        else:
            result["passed"]=True
            a["passed"].append(key)
        a["seen"][key]=a["seen"].get(key,0)+1
        ms=max(0,min(int(ms),3600000))
        a.update(token=uid(),assisted=False,draft={},elapsed=0,ms=a["ms"]+ms,attempts=a["attempts"]+int(not skip))
        prior={k:self.hist.get(k) for k in changed}
        event=evidence(token,u,result,day)
        advance=bool(valid and any(r.get("independent") or r.get("correct") is False for r in graded.values()))
        if not advance:
            for s in changed.values():
                if s.get("after"): s["after"]-=1
        if not skip:
            recent={k:v for k,v in self.recent.items() if v[0]>now and v[1]>self.ordinal}
            recent[u["base"]]=[now+45,self.ordinal+int(advance)+max(1,self.cfg["gap"])]
            # Avoid a different sense of this same word immediately following its answer.
            a["queue"].sort(key=lambda candidate:self.pool[candidate]["base"]==u["base"] and candidate!=key)
        with self.db.transaction() as c:
            self._guard(c,token)
            from .timing import finalize,grade_detail
            finalize(c,token,*grade_detail(result))
            if not skip:
                put(c,"recent_recall",recent)
                if u.get("cid"):
                    put(c,"reveal:"+str(u["cid"]),now+45)
                word=u["fields"].get("lemma",[""])[0]
                c.execute("INSERT INTO attempts(id,day,topic,word,mode,ms,result,prior) VALUES(?,?,?,?,?,?,?,?)",
                          (token,day,key,word,q["task"],ms,dump(result),dump(prior)))
            for k,v in changed.items():
                c.execute("INSERT OR REPLACE INTO fields VALUES(?,?)",(k,dump(v)))
            if event:
                enqueue(c,"notion",event,90)
            if unknown and pending:
                enqueue(c,"ai",dict(id=token,request=pending,topic=key,endpoint=self.cfg.get("ai",{}).get("base_url","")),60)
            put(c,"undo",dict(id=token,session=prev,prior=prior,ordinal=self.ordinal,key=key,
                              answers=answers if raw_draft is None else raw_draft,skip=skip))
            put(c,"session",a)
            if advance:
                put(c,"ordinal",ordinal)
            if key in a.get("promoted",[]) and u["task"]=="recognize":
                self.pool[key]={**u,"task":"sprint"}
                put(c,"pool",self.pool)
        self.hist.update(changed)
        if not skip:
            self.recent=recent
        self.session=a
        self.ordinal+=int(advance)
        return result

    def undo(self):
        with self.db.transaction() as c:
            self._guard(c,self.session["token"])
            old=read(c,"undo")
            if not old:
                raise ValueError("没有可撤销的冲刺作答")
            eid=old["id"]
            if c.execute("SELECT 1 FROM outbox WHERE id=? AND (receipt OR status!='ready')",(eid,)).fetchone():
                raise ValueError("这条记录已在同步，请在诊断页核查")
            c.execute("UPDATE attempts SET undone=1 WHERE id=?",(eid,))
            from .timing import ungrade
            ungrade(c,eid)
            c.execute("DELETE FROM outbox WHERE id=?",(eid,))
            for k,v in old["prior"].items():
                if v:
                    c.execute("INSERT OR REPLACE INTO fields VALUES(?,?)",(k,dump(v)))
                else:
                    c.execute("DELETE FROM fields WHERE k=?",(k,))
            a=old["session"]
            # An answer was revealed. Re-entering it cannot manufacture an independent success.
            a.update(token=uid(),draft=old["answers"],assisted=a["assisted"] or not old["skip"],elapsed=0)
            if self.session.get("promoted")!=a.get("promoted"):
                self.pool[old["key"]]["task"]="recognize"
                put(c,"pool",self.pool)
            put(c,"session",a)
            put(c,"ordinal",old["ordinal"])
            put(c,"undo",None)
        self.session=a
        self.hist=self.db.fields()
        self.ordinal=old["ordinal"]
        return self.current()

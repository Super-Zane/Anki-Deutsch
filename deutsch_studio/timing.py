"""Active front-side time, independent of FSRS, AI latency and output writing."""
from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .engine import LABEL, day_at, private_input
from .state import digest, dump, uid

YELLOW_MS = 90_000
RED_MS = 120_000
# The host samples five times a second. Do not bill suspended processes, sleep,
# or exceptionally long blocked event-loop intervals to the learner.
MAX_TICK_MS = 3000
CHECKPOINT_MS = 3000
STATES = {"active", "paused", "flipped", "answered", "assisted", "pending", "skipped",
          "rated", "undone", "boundary"}
_DETAIL_KEYS = ("field", "given", "expected", "reason")
_UNSAFE_DETAIL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ud800-\udfff]"
    r"|[a-zA-Z0-9_-]{40,}"
)
_DETAIL_REASONS = {
    "capitalization":"大小写", "umlaut":"变音符号", "spelling":"拼写", "eszett":"ß",
    "article":"冠词", "case":"格", "plural":"复数", "auxiliary":"助动词",
    "participle":"分词", "preposition":"介词", "preposition_case":"介词和格",
    "conjugation":"变位", "word_order":"语序", "declension":"变格",
    "separability":"可分性", "reflexivity":"反身形式",
}

def color(ms):
    return "red" if ms > RED_MS else "yellow" if ms > YELLOW_MS else "normal"

def display(ms):
    total = max(0, int(ms)) // 1000
    return f"{total // 60:02d}:{total % 60:02d}"

def lexical(unit):
    """Only the clock is shared between exact headwords, never mastery or senses."""
    fields = unit.get("fields", {})
    if not fields.get("lemma") or unit.get("task") in ("transfer", "generated", "output"):
        return None
    raw = unicodedata.normalize("NFC", " ".join(fields["lemma"][0].split()))
    if not raw or len(raw) > 140 or private_input(raw) or re.search(r"[<>\x60|\x00-\x1f]",raw):
        return None
    article = (fields.get("article") or [""])[0].strip()
    if article in ("der", "die", "das") and not raw.startswith(article+" "):
        raw = article+" "+raw
    return digest(["word-time",raw])[:24],raw

def target_for(unit):
    """Minimal local link, deliberately omitted from all report exports."""
    card=unit.get("notion")
    if card and unit.get("origin_hash"):
        return dict(card_id=card,origin_hash=unit["origin_hash"])
    subject=unit.get("subject")
    if not card and subject and not private_input(subject.get("title","")):
        return dict(card_id="",subject=subject)
    return {}

def whole_card(batch):
    """Pool elapsed time, but never assign a multi-sense card to one arbitrary source."""
    unit=batch[0]
    if len(batch)==1:return unit
    if len({dump(target_for(u)) for u in batch})!=1:
        unit={**unit,"notion":"","subject":None}
    return unit

def attested_forms(unit):
    """Use only single-token inflections explicitly attested on the card."""
    found=set()
    for key in ("plural","genitive","dative","accusative","present_ich","present_du",
                "present_er","preterite","participle"):
        for item in unit["fields"].get(key,[]):
            value=unicodedata.normalize("NFC",item.strip())
            if key in ("plural","genitive","dative","accusative"):
                value=re.sub(r"^(?:der|die|das|den|dem|des) +","",value)
                if not value[:1].isupper():continue
            else:
                value=re.sub(r"^sich +| +(?:sich|mich|dich|mir|dir)$","",value)
            if re.fullmatch(r"[A-Za-zÄÖÜäöüßẞ]{2,65}",value):
                found.add(value)
    return sorted(found)

def midnight(day,zone,rollover):
    return datetime.combine(date.fromisoformat(day)+timedelta(days=1),
                            datetime.min.time(),tzinfo=ZoneInfo(zone)).replace(hour=rollover).timestamp()

def dirty(c,day):
    c.execute("INSERT OR REPLACE INTO time_dirty(day,rev) VALUES(?,?)",(day,uid()))

def ungrade(c,token):
    """Keep time actually spent after an undo, discard reliability/incorrectness."""
    rows=c.execute("SELECT day,lex FROM word_time WHERE token=? AND state!='undone'",(token,)).fetchall()
    if not rows:return
    c.execute("UPDATE word_time SET state='undone',detail='{}',log_id=NULL,ease=NULL WHERE token=?",(token,))
    pattern="reviewer-"+token+"-*"
    c.execute("DELETE FROM outbox WHERE lane='notion' AND id GLOB ? AND status='ready' AND receipt=0",(pattern,))
    c.execute("UPDATE outbox SET status='review',error='native_undo' WHERE lane='notion' AND id GLOB ?",(pattern,))
    for day,lex in rows:
        dirty(c,day)
        # An undo can also invalidate a later report's seven-day comparison.
        for later, in c.execute("""SELECT DISTINCT day FROM word_time WHERE lex=? AND day>?
                                      AND day<=date(?,'+7 days')""",(lex,day,day)).fetchall():
            dirty(c,later)
        eid=event_id(day,lex)
        c.execute("DELETE FROM outbox WHERE id=? AND lane='notion' AND receipt=0 AND status='ready'",(eid,))
        c.execute("UPDATE outbox SET status='review',error='timing_undo' WHERE id=? AND lane='notion'",(eid,))

def event_id(day,lex):
    return "word-time-"+day+"-"+lex

def _correction(row):
    if not isinstance(row,dict):
        return None
    values=[row.get(key,"") for key in _DETAIL_KEYS]
    if any(not isinstance(v,str) or len(v)>240 or _UNSAFE_DETAIL.search(v) for v in values):
        return None
    field,given,expected,reason=[unicodedata.normalize("NFC"," ".join(v.split())) for v in values]
    if any(len(v)>240 or private_input(v) for v in (field,given,expected,reason)):
        return None
    if not field or not expected or given in ("","未填","未填写","未作答",expected):
        return None
    return dict(field=field,given=given,expected=expected,reason=reason)

def samples(detail,ms):
    """Return sanitized concrete mistakes with the active duration of their review round."""
    found=[]
    rows=detail.get("corrections") if isinstance(detail,dict) else None
    if not isinstance(rows,list) or type(ms) is not int or ms<0:
        return found
    for row in rows:
        if safe:=_correction(row):
            sample={**safe,"ms":ms}
            if sample not in found:
                found.append(sample)
    return found

def grade_detail(result,keymap=None):
    errors=Counter()
    reasons=Counter()
    corrections=[]
    keymap=keymap or {}
    tested=[]
    for idx,r in result.get("graded",{}).items():
        if r.get("skipped"):continue
        field=keymap.get(idx,idx)
        tested.append(field)
        if r.get("correct") is False:
            reason=r.get("error") or "other"
            errors[field]+=1
            reasons[reason]+=1
            if reason in ("missing","unavailable"):
                continue
            row=_correction(dict(field=LABEL.get(field,field),given=r.get("given",""),
                                 expected=r.get("expected",""),
                                 reason=_DETAIL_REASONS.get(reason,LABEL.get(reason,reason))))
            if row and row not in corrections:
                corrections.append(row)
    confirmed=bool(result.get("valid") and tested)
    assisted=bool(result.get("assisted"))
    independent=confirmed and not assisted and not errors and all(
        r.get("correct") is True for r in result["graded"].values() if not r.get("skipped"))
    state="skipped" if result.get("skipped") else "assisted" if assisted else "answered" if confirmed else "pending"
    detail=dict(errors=dict(errors),reasons=dict(reasons),tested=tested,
                independent=independent,assisted=assisted,confirmed=confirmed)
    if confirmed and state in ("answered","assisted") and corrections:
        detail["corrections"]=corrections
    return state,detail

def finalize(c,token,state,detail,*,log_id=None,ease=None):
    """Attach evidence to the final slice of the question exactly once."""
    if state not in STATES:raise ValueError("计时状态无效")
    row=c.execute("""SELECT day,detail FROM word_time WHERE token=? AND state IN
        ('active','paused','flipped') ORDER BY updated DESC LIMIT 1""",(token,)).fetchone()
    if not row:return False
    data={**json.loads(row["detail"]),**detail}
    c.execute("""UPDATE word_time SET state=?,detail=?,log_id=?,ease=?
                 WHERE token=? AND day=?""",(state,dump(data),log_id,ease,token,row["day"]))
    dirty(c,row["day"])
    return True


class Meter:
    """One visible question. Reopening a draft reuses its absolute slice counters."""
    def __init__(self,db,unit,token,mode,cfg,*,wall=time.time,mono=time.monotonic,active=True):
        identity=lexical(unit)
        if not identity:
            raise ValueError("仅计时词汇")
        self.db=db
        self.lex,self.word=identity
        self.token,self.mode=token,mode
        self.topic=digest(unit.get("id",""))[:24]
        self.target=target_for(unit)
        self.forms=attested_forms(unit)
        self.cid=unit.get("cid")
        self.wall,self.mono=wall,mono
        self.cfg=dict(zone=cfg["zone"],rollover=cfg["rollover"])
        self.active=active
        self.field="reading"
        self.stopped=False
        self.last_mono=int(mono()*1000)
        self.last_wall=wall()
        self._open(day_at(self.last_wall,self.cfg),self.last_wall)

    def _open(self,day,now):
        self.day=day
        with self.db.transaction(write=False) as c:
            row=c.execute("SELECT * FROM word_time WHERE token=? AND day=?",(self.token,day)).fetchone()
            if row and (row["lex"]!=self.lex or row["state"] not in ("active","paused","flipped")):
                raise ValueError("此题已结束，计时不会重复累计")
            self.previous=c.execute("SELECT coalesce(sum(ms),0) FROM word_time WHERE lex=? AND day=? AND token!=?",
                                    (self.lex,day,self.token)).fetchone()[0]
            self.other_days=c.execute("SELECT coalesce(sum(ms),0) FROM word_time WHERE token=? AND day!=?",
                                      (self.token,day)).fetchone()[0]
        self.ms=row["ms"] if row else 0
        self.persisted=self.ms
        self.started=row["started"] if row else now
        self.focus=Counter(json.loads(row["focus"]) if row else {})
        self.hints=json.loads(row["detail"]).get("hints",0) if row else 0

    @property
    def total(self):
        return self.previous+self.ms

    @property
    def elapsed(self):
        return self.other_days+self.ms

    def _add(self,ms):
        if ms>0:
            self.ms+=ms
            self.focus[self.field]+=ms

    def tick(self,active=None,*,field=None,flush=False):
        if self.stopped:return self.total
        now=self.wall()
        mono=int(self.mono()*1000)
        delta=mono-self.last_mono
        if not self.active or delta<0 or delta>MAX_TICK_MS:
            delta=0
        day=day_at(now,self.cfg)
        if day!=self.day:
            # Attribute fractions on either side of the local day boundary.
            boundary=midnight(self.day,self.cfg["zone"],self.cfg["rollover"])
            old=min(delta,max(0,round((boundary-self.last_wall)*1000))) if day>self.day else 0
            self._add(old)
            if self.ms:self._save("boundary",min(now,boundary))
            self._open(day,now-(delta-old)/1000)
            delta-=old
        self._add(delta)
        self.last_wall=now
        self.last_mono=mono
        was_active=self.active
        if active is not None:self.active=bool(active)
        if field is not None:self.field=field
        if flush or (was_active and not self.active) or self.ms-self.persisted>=CHECKPOINT_MS:
            self._save("active" if self.active else "paused",now)
        return self.total

    def hint(self):
        if not self.stopped:
            self.tick()
            self.hints+=1
            self._save("active" if self.active else "paused",self.last_wall)

    def _save(self,state,now):
        with self.db.transaction() as c:
            changed=c.execute("""INSERT INTO word_time
                (day,token,lex,word,mode,ms,started,updated,state,focus,detail,target,zone,rollover,cid,topic)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day,token) DO UPDATE SET ms=excluded.ms,updated=excluded.updated,
                state=excluded.state,focus=excluded.focus,detail=excluded.detail
                WHERE word_time.lex=excluded.lex AND word_time.ms<=excluded.ms
                    AND word_time.state IN ('active','paused','flipped')""",
                (self.day,self.token,self.lex,self.word,self.mode,self.ms,self.started,now,state,
                 dump(dict(self.focus)),dump(dict(hints=self.hints,forms=self.forms)),dump(self.target),
                 self.cfg["zone"],self.cfg["rollover"],self.cid,self.topic)).rowcount
            if changed:dirty(c,self.day)
        self.persisted=self.ms

    def stop(self,state="paused"):
        if not self.stopped:
            if state not in ("paused","flipped","skipped"):raise ValueError("非法计时终点")
            self.tick()
            self._save(state,self.last_wall)
            self.active=False
            self.stopped=True
        return self.total

    def finish(self,result,keymap=None):
        self.stop("flipped")
        with self.db.transaction() as c:
            return finalize(c,self.token,*grade_detail(result,keymap))

"""Attach a local template verdict to a confirmed desktop review, never grade it here."""
import json
import re
import time
from collections import Counter

from .engine import private_input
from .state import dump
from .timing import dirty

_RULES = (
    ("属格","genitive"),("与格","dative"),("宾格","accusative"),("变化类型|变格类型","declension_class"),
    ("介词支配格","case"),("比较级","comparative"),("最高级","superlative"),
    ("可分","separable"),("反身","reflexive"),("助动词.*分词|分词.*助动词","perfect"),("助动词","aux"),("分词","participle"),
    ("过去式|过去时","preterite"),("介词.*格|固定搭配","prep_case"),("介词","prep"),
    ("支配格|宾语|格位","case"),("复数","plural"),("冠词|词性","article"),
    ("释义|含义|中文|意思","meaning"),("听写","listen"),("变位|现在时","conjugation"),
    ("原形|拼写|单词|词头|德语词形","lemma"),("例句|填空","usage"))
def clean(rows):
    if not isinstance(rows,list) or len(rows)>64:return []
    found=[]
    for item in rows:
        if not isinstance(item,dict):continue
        values=[item.get(k,"") for k in ("field","given","expected","reason")]
        if any(not isinstance(v,str) or len(v)>240 or private_input(v) or
               re.search(r"[\x00-\x08\x0b-\x1f]|[a-zA-Z0-9_-]{40,}",v) for v in values):continue
        field,given,expected,why=[" ".join(v.split()) for v in values]
        if not field or not expected or given in ("","未填","未填写","未作答",expected):continue
        key=next((k for pattern,k in _RULES if re.search(pattern,field)),"vocabulary")
        if given.casefold()==expected.casefold():why="大小写或书写差异"
        elif given.lower().translate(str.maketrans("äöü","aou"))==expected.lower().translate(str.maketrans("äöü","aou")):why="变音符号"
        if "单数" in field and "冠词" not in why:key="lemma"
        if field=="介词支配格" and expected.lstrip("+") in ("D","A","G","N"):
            why="此介词要求 "+expected.lstrip("+")+" 格"
        row=dict(key=key,field=field,given=given,expected=expected,reason=why or field+"与参考答案不符")
        if row not in found:found.append(row)
    return found

def attach(c,token,log_id,rows):
    """Works in either callback order. Never resurrect an undone, ungraded or earlier turn."""
    if not rows:return False
    row=c.execute("""SELECT day,target,detail,ease,word FROM word_time WHERE token=? AND
                     mode='reviewer' AND state='rated' AND log_id=?""",(token,log_id)).fetchone()
    if not row:return False
    detail=json.loads(row["detail"])
    if "corrections" in detail or private_input(row["word"]):return False
    errors=Counter(x["key"] for x in rows)
    detail.update(corrections=rows,errors=dict(errors),reasons=dict(Counter(x["reason"] for x in rows)))
    c.execute("UPDATE word_time SET detail=? WHERE token=? AND log_id=?",(dump(detail),token,log_id))
    dirty(c,row["day"])
    target=json.loads(row["target"])
    if not target:return True
    from .reports import analyse
    for i,x in enumerate(rows):
        eid=f"reviewer-{token}-{i}"
        obs=f'Anki 原生复习 · {row["word"]} · {x["field"]} · {x["given"]} → {x["expected"]} · {x["reason"]}'
        event=dict(id=eid,**target,verified=True,kind="correction",occurred=row["day"],
                   mode="fsrs",priority="高" if row["ease"]==1 else "中",
                   field=x["field"],given=x["given"],expected=x["expected"],error_type=x["reason"],
                   observation=obs,next_training=analyse(dict(errors={x["key"]:1},attempts=1,focus_ms={}))[1],
                   sequence_ms=log_id,log_id=log_id,independent_correct=False)
        c.execute("INSERT INTO outbox(id,lane,body,due) VALUES(?,'notion',?,?)",
                  (eid,dump(event),time.time()+90))
    return True

"""Next learning day's local field quiz. No Anki scheduling writes."""
import json
import re
from datetime import date,timedelta
from .state import dump
from .timing import lexical
from .reports import _replace
from .drill_map import resolve

def candidates(data):
    found={}
    for w in data["words"]:
        pairs=[m for r in w["rounds"] for m in r["mistakes"]]+w.get("legacy_pairs",[])
        for m in pairs:
            if not m["expected"] or any(x in m["reason"] for x in ("待核","勿据此判弱","待复核")):continue
            key=(w["word"],m["field"],m["expected"],m["given"])
            if key in found:
                found[key]["times"]+=1
                continue
            match=re.match(r"(\d+)/2 套 · (\d+) 次",w["b1"])
            sets,hits=map(int,match.groups()) if match else (0,0)
            found[key]=dict(word=w["word"],field=m["field"],expected=m["expected"],given=m["given"],
                            seconds=w["seconds"],times=1,sets=sets,hits=hits)
    return list(found.values())

def build(data,focus):
    rows=candidates(data)
    if not isinstance(focus,list) or any(type(i)!=int or not 0<=i<len(rows) for i in focus):
        raise ValueError("抽考编号不在复盘记录内")
    ranked=[]
    for pos,i in enumerate(dict.fromkeys(focus)):
        r=rows[i]
        score=20*min(3,r["times"]-1)+min(30,r["seconds"]/4)+10*r["sets"]+min(8,r["hits"])+max(0,12-pos)
        ranked.append(dict(r,score=round(score,2)))
    return dict(day=(date.fromisoformat(data["day"])+timedelta(days=1)).isoformat(),
                items=sorted(ranked,key=lambda r:-r["score"]))

def bind(plan,rows):
    for item in plan["items"]:
        item["cards"]=sorted({r["cid"] for r in rows if r["word"]==item["word"] and r["cid"]
                              and r["state"] in ("rated","answered","assisted")})
    return plan

def save(folder,plan):
    root=folder/"daily_drills"
    if root.is_symlink():raise ValueError("抽考目录异常")
    root.mkdir(mode=0o700,exist_ok=True)
    _replace(root/(date.fromisoformat(plan["day"]).isoformat()+".json"),dump(plan))

def load(folder,day):
    path=folder/"daily_drills"/(day+".json")
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():return []
    try:
        p=json.loads(path.read_text())
        return p["items"] if p["day"]==day and isinstance(p["items"],list) else []
    except (OSError,ValueError,KeyError,TypeError):return []

def select(pool,items):
    index={}
    for u in pool:
        if pair:=lexical(u):index.setdefault(pair[1],[]).append(u)
    order={}
    for item in items:
        matches=[]
        for u in index.get(item["word"],[]):
            if item.get("cards") and u.get("cid") not in item["cards"]:continue
            keys=resolve(u,item["field"],item["expected"],item["given"])
            if keys:matches.append((u,keys))
        if not matches:continue
        u,keys=matches[0]
        # Shared inflections on the same note are tested once.
        if any(v["base"]!=u["base"] or ks!=keys or any(v["fields"][k]!=u["fields"][k] for k in keys)
               for v,ks in matches):continue
        if u["id"] not in order and len(order)>=10:continue
        selected=order.setdefault(u["id"],[])
        if ("meaning" in keys) != ("meaning" in selected) and selected:continue
        selected.extend(k for k in keys if k not in selected)
    return order

def start(engine,pool,deadline=None):
    day=engine.day
    plan=select(pool,load(engine.db.folder,day))
    if not plan:raise ValueError("没有匹配的错栏，请检查词卡是否已修改或暂停。")
    units=[dict(u,drill_fields=plan[u["id"]]) if u["id"] in plan else u for u in pool if lexical(u)]
    return engine.start(units,"daily",len(plan),0,deadline,targets={k:i for i,k in enumerate(plan)})

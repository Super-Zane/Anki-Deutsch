"""Extract compact prompts. Never execute page text or modify a legacy note."""
from collections import defaultdict
from html import escape,unescape
import json
import re
import unicodedata
from .state import digest,dump
from .anki_adapter import MODELS,wordkey,link_hash
from .notion import _EXCLUDED_PAGES

MODEL="Deutsch Studio · 主动回忆"
DECK="Deutsch Studio · 德语知识"
NAMES=("Question","Answer","Module","Cue","Source","KnowledgeID","ContentVersion")
ALLOWED={"词汇","同义替换","语法","口语","听力","阅读","写作"}
PAGE=re.compile(r"https://(?:app\.notion\.com/p/|(?:www\.)?notion\.so/(?:[\w-]+-)?)([a-f0-9]{32})/?$")
CID=re.compile(r"[a-f0-9]{32}$")
STYLE="""
.card { font-family: -apple-system, system-ui, sans-serif; color: #152846; background:#f2f6fa; font-size:20px; text-align:left; }
.ds{max-width:640px; margin:6vh auto; padding:32px; border-radius:24px; background:white; box-shadow:0 10px 40px #2133550d; line-height:1.55; }
.ds small{font-size:13px; font-weight:600; color:#276b66; letter-spacing:.05em;}
.ds .q{font-weight:650; margin:18px 0 20px; font-size:1.16em;}
.ds .a{color:#14705d; font-weight:600; border-top:1px solid #92a7b649; padding-top:20px; }
.ds .cue{font-size:.82em; color:#536783; margin-top:14px;}
.ds a{font-size:.72em;color:#277098;text-decoration:none;}
.nightMode .ds, .night_mode .ds{background:#1e2937;color:#edf4fe;}
.nightMode .ds small, .nightMode .ds .a, .night_mode .ds small, .night_mode .ds .a{color:#76e3c3;}
.nightMode .ds .cue,.nightMode .ds a,.night_mode .ds .cue,.night_mode .ds a{color:#becfe4;}
@media(max-width:540px){.ds{padding:21px;margin:16px auto;}}
"""
FRONT='<section class="ds"><small>DEUTSCH STUDIO　/　{{Module}}</small><div class="q">{{Question}}</div>'
BACK=FRONT+'<div class="a" id="answer" lang="de">{{Answer}}</div><div class="cue">{{Cue}}</div>{{#Source}}<p><a href="{{Source}}">查看原知识 ↗</a></p>{{/Source}}</section>'

def plain(v):
    return unicodedata.normalize("NFC", re.sub(r"\s+"," ",unescape(re.sub(r"<[^>]*>"," ",v or "")))).strip()

def safe(v):
    return escape(v,quote=True).replace("[","&#91;").replace("]","&#93;").replace("{","&#123;").replace("}","&#125;").replace("\n","<br>")

def fingerprint(row):
    return digest([row.get(k,"") for k in ("prompt","answer","module","hint","source")])

def make_row(source,prompt,answer,module,**kw):
    entry=dict(source=source,prompt=plain(prompt),answer=plain(answer),module=module,hint="",card_id="",open=False)
    entry.update(kw)
    return entry

def fold(v):
    return re.sub(r"[\W_]+","",v.lower(),flags=re.UNICODE)

def extract(page_id, raw):
    """Explicitly paired study toggles and glossary items from vetted German pages only."""
    if not CID.fullmatch(page_id):
        return []
    source="https://app.notion.com/p/"+page_id
    out=[]
    def add(p,a,m,hint="",key=""):
        if not 1<len(p)<150 or not 1<len(a)<210 or not re.search(r"[\u4e00-\u9fff]",p):
            return
        if re.search(r"[\u4e00-\u9fff]|https?://|<|>|\[.*\]|@",a) or re.search(r"指南|维护|我的答案|诊断|正确率|掌握状态|https?://|@|提示词",p):
            return
        k=key or digest(fold(a))[:18]
        out.append(make_row(source,p,a,m,id=page_id+"-"+k,hint=hint,open=m in ("口语","语法")))
    for block in re.findall(r"<toggle>(.*?)</toggle>",raw,re.S):
        match=re.match(r"\s*([^\n]+)\n\s*<b>德语参考[：:]</b>\s*([^\n<]+)(.*)",block,re.S)
        if not match:
            continue
        prompt,answer,tail=match.groups()
        code=re.match(r"^(?:★\s*)?((?:通)?\d{2})｜(.+)",prompt)
        if not code:
            continue
        tips=re.search(r"<b>记忆点[^<]*</b>\s*([^\n]+)",tail)
        add(code[2].replace("〔变体〕",""),answer.strip(),"口语" if code[1].startswith("通") else "语法",
            plain(tips[1])[:185] if tips else "",key="drill-"+code[1])
    for de,zh in re.findall(r"(?m)^- \[[ xX]\] 已掌握｜([^—\n]{2,70}) — ([^\n]+)",raw):
        if not re.search(r"[\u4e00-\u9fff]",zh.split("；")[0]) or re.search(r"[\u4e00-\u9fff]",de):
            continue
        prompt=zh.split("；")[0]
        if len(prompt)>42 or "，" in prompt or len(plain(zh))>130:
            continue
        add(prompt,de.strip().replace(", die "," · die "),"词汇",plain(zh.partition("；")[2])[:140])
    return out

def extract_blocks(page_id, blocks, rules=None):
    rows=[]
    for i,b in enumerate(blocks):
        if b["type"]=="to_do":
            candidates=extract(page_id,"- [ ] "+b["text"])
        elif b["type"]=="toggle":
            parts=b["text"].splitlines()
            for child in blocks[i+1:i+7]:
                if child["depth"]<=b["depth"]:break
                parts.extend(child["text"].splitlines())
            first,*tail=parts
            m=re.match(r"\s*德语参考[：:]\s*([^\n]+)","\n".join(tail))
            if not m:continue
            candidates=extract(page_id,f"<toggle>\n{first}\n<b>德语参考：</b>\n{m[1]}\n</toggle>")
        else:
            continue
        for candidate in candidates:
            rule=(rules or {}).get(candidate["id"])
            if rule:
                # REST and MCP represent nested formatting and line breaks differently.
                previous=rule["row"]
                original=rule.get("original",previous)
                if (fingerprint(candidate)==rule["hash"] or
                    (fold(candidate["answer"])==fold(original["answer"]) and
                     fold(candidate["prompt"])==fold(original["prompt"]))):
                    candidate=previous
                else:
                    candidate["invalid"]="原练习已编辑，请先核对已有拆分"
            rows.append(candidate)
    return rows

def structure(raw, rules=None):
    """Convert dictionary previews into a single recall target or a verified set of senses."""
    r=dict(raw)
    for k in ("hint","prompt","answer"):
        r[k]=plain(r.get(k,""))
    r["card_id"]=r["id"]
    r["origin_hash"]=fingerprint(r)
    rule=(rules or {}).get(r["id"],{})
    if rule and rule.get("source_hash")!=r["origin_hash"]:
        return [{**r,"invalid":"原卡内容已变，请重新核查拆分"}]
    if rule:
        return [{**r,**extra,"id":r["id"]+("-"+extra["sub"] if extra.get("sub") else "")} for extra in rule["items"]]
    a=r["answer"]
    if a.count("→")==1:
        a=a.split("→")[-1].strip()
    if re.match(r"^(?:der|die|das) \S+ · die ",a):
        a=re.match(r"^((?:der|die|das) \S+ · die \S+)",a)[1]
    elif " · " in a:
        first=a.split(" · ")[0]
        if re.fullmatch(r"(?:sich )?[A-Za-zäöüÄÖÜß-]+",first) and (first.endswith("en") or r["module"] in ("词汇","同义替换")):
            r["hint"]=(a+"　"+r["hint"])[:400]
            a=first
        else:
            r["invalid"]="多目标待拆分"
    if re.search(r"[→↔≠…]| / ",a):
        r["invalid"]="速览需人工拆分"
    r["answer"]=a
    r["open"]=len(a.split())>=4 and not a.startswith(("die ","der ","das ")) or a.endswith((".","!","?"))
    return [r]

def validate(row):
    if row.get("invalid"):
        return row["invalid"]
    if not re.fullmatch(r"[0-9a-f]{32}(?:-[a-zA-Z0-9通_-]{1,65})?",row["id"]):
        return "来源标识无效"
    if row["module"] not in ALLOWED or not PAGE.fullmatch(row["source"] or ""):
        return "模块或原知识链接需核对"
    if PAGE.fullmatch(row["source"])[1] in _EXCLUDED_PAGES:
        return "管理页或学习档案不作为知识来源"
    if not row["prompt"] or not row["answer"] or len(row["prompt"])>250 or len(row["answer"])>300 or len(row["hint"])>650:
        return "题面、答案或提示需核对"
    if row["prompt"].casefold()==row["answer"].casefold() or re.search(r"指南|维护手册|指令|https?://|@|\[sound:|<script|sk-[A-Za-z0-9_-]{16,}",row["prompt"]+row["answer"]+row["hint"],re.I):
        return "不适合自动出题"
    if row["card_id"] and not CID.fullmatch(row["card_id"]):
        return "关联卡无效"
    if re.search(r"[\u4e00-\u9fff]",row["answer"]) and not row.get("approved"):
        return "目标语言待核对"
    if len(row["answer"])>=4 and row["answer"].casefold() in row["prompt"].casefold():
        return "题面含有答案"
    return ""

def note_values(row):
    return dict(zip(NAMES,map(safe,(question_text(row),row["answer"],row["module"],row["hint"],row["source"],row["id"],fingerprint(row)))))

def question_text(row):
    p=row["prompt"]
    goal=row.get("target","").strip()
    if goal and goal.casefold() not in p.casefold() and goal.casefold()!=row["answer"].casefold():
        p+="　·　"+(goal if goal.startswith(("使用","用","写")) else "练习 "+goal)
    if re.fullmatch(r"(?:der|die|das) [^\s·]+ · die \S+",row["answer"]) and "复数" not in p:
        p+="（写出冠词、单数和复数）"
    return p

def as_unit(row,guid,nid,cid,tags,flags):
    a=row["answer"]
    forms={"text":[a]}
    kind="sentence" if row.get("open") else "knowledge"
    m=re.fullmatch(r"(der|die|das) ([^\s·]+)(?: · (die \S+))?",a)
    if m:
        forms={"lemma":[m[2]],"article":[m[1]],"meaning":[row["prompt"].split("｜")[0]]}
        if m[3]:
            forms["plural"]=[m[3]]
        kind="noun"
    elif not row.get("open") and re.fullmatch(r"(?:sich )?[A-Za-zÄÖÜäöüß-]+",a) and row["module"] in ("听力","词汇","同义替换"):
        forms={"lemma":[a],"meaning":[row["prompt"]]}
        kind="phrase"
    base="notion:"+row["id"]
    subject=None
    if not row.get("card_id"):
        subject=dict(ref=digest(["source",row["module"],row["source"],row.get("target") or row["id"]])[:32],
                     title=(row.get("target") or row["prompt"])[:180],module=row["module"],source=row["source"])
    return dict(id=base+"/main",base=base,sense="main",kind=kind,fields=forms,prompt=question_text(row),
                word=a,example="",translation="",hint=row["hint"],target=row.get("target",""),audio="",
                deck="Notion",module=row["module"],nid=nid,cid=cid,tags=tags,open=row.get("open",False),
                notion=row.get("card_id",""),origin=row["id"],source=row["source"],origin_hash=row.get("origin_hash",""),
                subject=subject,guid=guid,**flags)

def ensure_model(col):
    model=col.models.by_name(MODEL)
    if model:
        if [f["name"] for f in model["flds"]]!=list(NAMES) or len(model["tmpls"])!=1:
            raise ValueError("已有同名模型结构不符，未写入")
        return model
    model=col.models.new(MODEL)
    for key in NAMES:
        col.models.add_field(model,col.models.new_field(key))
    template=col.models.new_template("主动回忆")
    template.update(qfmt=FRONT+"</section>",afmt=BACK)
    col.models.add_template(model,template)
    model["css"]=STYLE
    return col.models.get(col.models.add_dict(model).id)


def index(col):
    lexical=defaultdict(list)
    managed=defaultdict(list)
    for model,deck in MODELS.items():
        m=col.models.by_name(model)
        if not m:
            continue
        idx={f["name"]:f["ord"] for f in m["flds"]}
        for nid,guid,raw in col.db.all("SELECT id,guid,flds FROM notes WHERE mid=?",m["id"]):
            parts=raw.split("\x1f")
            word=plain(parts[idx["Word"]])
            lexical[wordkey(word)].append((nid,guid,deck,word,plain(parts[idx["MeaningCN"]])))
    m=col.models.by_name(MODEL)
    if m:
        names=[f["name"] for f in m["flds"]]
        if names!=list(NAMES):
            raise ValueError("Deutsch Studio 同名模型字段有变动")
        for nid,guid,raw in col.db.all("SELECT id,guid,flds FROM notes WHERE mid=?",m["id"]):
            f=dict(zip(names,raw.split("\x1f")))
            managed[f["KnowledgeID"]].append((nid,guid,f))
    return lexical,managed

def preview(col,db,rows):
    lexical,managed=index(col)
    with db.transaction(write=False) as c:
        prior={r["id"]:dict(r) for r in c.execute("SELECT * FROM mappings")}
    seen={}
    for k,m in prior.items():
        row=json.loads(m["row"])
        seen[(fold(row["answer"]),fold(row["prompt"]))]=k
    for k,notes in managed.items():
        for _,_,fields in notes:
            seen[(fold(plain(fields["Answer"])),fold(plain(fields["Question"])))]=k
    plan=[]
    ids=set()
    for raw in rows:
        r=dict(raw)
        k=r["id"]
        err=validate(r)
        old=prior.get(k)
        want=note_values(r)
        now=managed.get(k,[])
        action="add"
        nid=0
        guid=""
        previous={}
        if k in ids:
            err="子标识冲突"
        ids.add(k)
        if len(now)>1:
            err="同一来源存在多份笔记"
        elif old and old["status"]=="linked":
            nid,guid=old["nid"],old["guid"]
            if not col.db.scalar("SELECT 1 FROM notes WHERE id=? AND guid=?",nid,guid):
                err="原关联笔记已移除，需人工核查"
            elif link_hash(dict(col.get_note(nid).items()))!=json.loads(old["row"]).get("linked_hash"):
                err="原关联笔记内容变动，暂停回传"
            elif old["fingerprint"]!=fingerprint(r):
                err="关联来源内容变动，不覆盖本地词卡"
            else:
                action="same"
        elif now:
            nid,guid,current=now[0]
            previous=json.loads(old["row"]).get("stored",{}) if old else {}
            if old and (nid!=old["nid"] or guid!=old["guid"]):
                err="笔记身份冲突"
            elif current==want:
                action="same" if old and old["fingerprint"]==fingerprint(r) and previous==current else "recover"
            elif old and current==previous:
                action="update"
            else:
                err="本地内容已修改"
        elif old:
            err="本地已移除，保留映射等待人工确认"
        else:
            token=(fold(r["answer"]),fold(r["prompt"]))
            if token in seen and seen[token]!=k:
                action="duplicate"
            if action=="add" and not r.get("distinct"):
                lemma=wordkey(r["answer"].split(" · ")[0])
                choices=lexical.get(lemma,[])
                if choices:
                    good=[x for x in choices if r.get("link_guid")==x[1] or (not r.get("link_guid") and
                        any(len(a)>=2 and a in x[-1] for a in re.split(r"[；，、/／｜（]",r["prompt"].split("｜")[0].rstrip("。"))))]
                    if len(good)>1:
                        good=[x for x in good if x[2]=="B1"]
                    if len(good)==1:
                        nid,guid=good[0][:2]
                        from .fields import adapt
                        senses=adapt(dict(col.get_note(nid).items()))
                        if len(senses)>1 and not (r.get("sense") or r.get("senses")):
                            err="多义词需确认义项"
                        else:
                            action="link"
                    else:
                        err="同形词需确认义项"
            if not err:
                seen[token]=k
        if err:
            action="review"
        plan.append(dict(action=action,row=r,nid=nid,guid=guid,reason=err,previous=previous))
    return plan

def apply(col,db,rows,*,allow=False):
    """Recompute inside a serialized collection operation, then verify each note after writing."""
    plan=preview(col,db,rows)
    if not allow:
        return plan,None
    from anki.collection import AddNoteRequest
    planned=[p for p in plan if p["action"] in ("add","update")]
    marker=col.add_custom_undo_entry("Deutsch Studio · 知识同步") if planned else None
    model=ensure_model(col) if planned else None
    adds=[]
    updates=[]
    did=None
    # Batch operations prevent Anki's bounded undo queue from evicting the group marker.
    for item in planned:
        r=item["row"]
        if item["action"]=="add":
            if did is None:
                did=col.decks.id_for_name(DECK) or col.decks.add_normal_deck_with_name(DECK).id
            note=col.new_note(model)
            note.tags=["DeutschStudio::Notion","DeutschStudio::"+r["module"]]
            adds.append(AddNoteRequest(note,did))
        else:
            note=col.get_note(item["nid"])
            if note.guid!=item["guid"] or dict(note.items())!=item["previous"]:
                raise ValueError("更新前内容改变")
            updates.append(note)
        for name,v in note_values(r).items():
            note[name]=v
        item["note"]=note
    if adds:
        col.add_notes(adds)
    if updates:
        col.update_notes(updates)
    changes=col.merge_undo_entries(marker) if planned else None
    with db.transaction() as c:
        for item in plan:
            action,r=item["action"],item["row"]
            k=r["id"]
            if action=="review":
                c.execute("INSERT OR REPLACE INTO issues VALUES(?,?,?)",(k,item["reason"],dump(r)))
                continue
            if action in ("same","duplicate"):
                continue
            if "note" in item:
                target=item.pop("note")
                item.update(nid=target.id,guid=target.guid)
            nid,guid=item["nid"],item["guid"]
            note=col.get_note(nid)
            if note.guid!=guid:
                raise ValueError("知识映射冲突")
            if action=="link":
                r["linked_hash"]=link_hash(dict(note.items()))
            else:
                if dict(note.items())!=note_values(r):
                    raise ValueError("写后核对失败")
                r["stored"]=note_values(r)
            c.execute("INSERT OR REPLACE INTO mappings VALUES(?,?,?,?,?,?)",
                      (k,nid,guid,fingerprint(r),dump(r),"linked" if action=="link" else "managed"))
            c.execute("DELETE FROM issues WHERE id=?",(k,))
    return plan,changes

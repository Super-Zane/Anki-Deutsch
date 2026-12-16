"""Daily Codex review. Read the local sidecar only, never open an Anki collection."""
import argparse, fcntl, json, os, re, sqlite3, sys, time
from pathlib import Path
from datetime import date
from deutsch_studio import reports, timing, vault, drill
from deutsch_studio.engine import private_input
from deutsch_studio.notion import Notion, NotionError, API_ROOT
from deutsch_studio.state import digest, dump

ROOT=Path.home()/"Library/Application Support/Anki2"
PROFILE=(ROOT/"账户 1").resolve()
DATABASE=ROOT/"addons21/deutsch_studio/user_files"/digest(str(PROFILE))[:20]/"training.sqlite3"
LOG=Path(__file__).resolve().parents[1]/".local"/"daily-review"
START="2026-12-14"

def enabled(c):
    cfg=json.loads(c.execute("select v from kv where k='settings'").fetchone()[0])
    ai=cfg.get('ai',{})
    return not cfg.get('disabled') and cfg.get('push') and ai.get('enabled') and ai.get('free_confirmed')

def packet(c,day):
    rows,history=reports._snapshot(c,day)
    if not rows:return None
    rep,_=reports._make_report(day,rows,history)
    words=reports.review_words(rep)
    if not words:return None
    by_id={w['id']:w for w in words}
    # Pre-upgrade events store one verified pair per sense. Match both local IDs.
    for row in rows:
        if row["lex"] not in by_id or row["state"] not in ("rated","assisted","answered"):continue
        w=by_id[row["lex"]]
        if row["mode"]=="fsrs" and not json.loads(row["detail"]).get("corrections") and row["log_id"]:
            for body, in c.execute("SELECT body FROM outbox WHERE lane='notion' AND status='sent' AND substr(id,1,32)=?",(row["token"],)):
                e=json.loads(body)
                if e.get("native_id")!=row["token"] or e.get("log_id")!=row["log_id"] or e.get("kind")!="correction":continue
                note=e.get("next_training","")
                if "已答对，不列为薄弱点" in note:continue
                entry=dict(field=e.get("field","").split("、")[0],given=e.get("given",""),expected=e.get("expected",""),reason=note)
                for x in timing.samples({"corrections":[entry]},row["ms"]):
                    w.setdefault("legacy_pairs",[]).append(x)
    for w in words:
        key=w.pop("id")
        w["rounds"]=[dict(ms=r["ms"],source=r["mode"],ease=r["ease"],state=r["state"],
                          mistakes=r["corrections"]) for r in next(v for v in rep["words"] if v["id"]==key)["rounds"]
                     if r["state"] in ("answered","assisted","rated")]
        if day=="2026-12-14" and w["word"]=="halten":
            for turn in w["rounds"]:
                for mistake in turn["mistakes"]:
                    if mistake["field"]=="现在时 du" and mistake["expected"]=="hälst":
                        mistake["expected"]="hältst"
                    if (mistake["field"],mistake["given"],mistake["expected"])==("支配格","für A","A"):
                        mistake.update(expected="für A",reason="旧版误判，搭配正确，勿据此判弱")
                        errors=w["errors"]
                        if errors.get("case",0)>1:errors["case"]-=1
                        else:errors.pop("case",None)
        for k in ("mistakes","round_seconds"):w.pop(k,None)
    return dict(day=day,words=words,ends=timing.midnight(day,rep['zone'],rep['rollover']),
                attempts=sum(len(w["rounds"]) for w in words))

def event(data,summary,plan,preview=False):
    day=data["day"]
    for value in (summary,plan):
        if not isinstance(value,str) or not 1<=len(value.strip())<=3800 or private_input(value) or re.search(r"[A-Za-z0-9_-]{40,}",value):
            raise ValueError("检查复盘文本的长度和隐私")
    title="德语每日复盘 · "+day
    return dict(id="ai-day-"+day+("-preview" if preview else "-final"),verified=True,
        subject=dict(title=title,ref=digest(title)[:32],module="词汇",source=""),mode="daily",kind="timing",
        occurred=day,priority="中",sequence_ms=int(data["ends"]*1000)-int(preview),
        observation=("阶段复盘" if preview else "日结复盘")+f' · {len(data["words"])} 个词 · {data["attempts"]} 次作答\n'+summary,
        next_training=plan)

def send(client,body,path):
    if path.exists():
        saved=json.loads(path.read_text())
        if saved.get("page"):return saved["page"]
        body=saved["event"]
    else:saved={"event":body,"pending":False}
    def save(**changes):
        saved.update(changes)
        reports._replace(path,dump(saved))
    try:
        page=client.push(body,pending_receipt=saved["pending"],before_receipt=lambda:save(pending=True))
    except NotionError as exc:
        if exc.receipt_rejected:save(pending=False)
        raise
    save(page=page,pending=False)
    return page

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["pending","read","publish","preview"])
    parser.add_argument("day",nargs="?")
    args=parser.parse_args()
    LOG.mkdir(exist_ok=True,parents=True)
    with (LOG/"lock").open("a") as lock,sqlite3.connect(DATABASE.as_uri()+"?mode=ro",uri=True) as c:
        fcntl.flock(lock,fcntl.LOCK_EX)
        c.row_factory=sqlite3.Row
        c.execute("BEGIN")
        if not enabled(c):print("已暂停，检查 AI 或 Notion 回传开关");return
        if args.action=="pending":
            for d,zone,hour in c.execute("select day,zone,rollover from word_time where day>=? and state in ('rated','answered','assisted') group by day,zone,rollover order by day",(START,)):
                dest=LOG/(d+".json")
                if time.time()>timing.midnight(d,zone,hour)+90 and not (dest.exists() and json.loads(dest.read_text()).get("page")):
                    print(d)
            return
        day=date.fromisoformat(args.day).isoformat()
        if day<START:raise ValueError("日期超出范围")
        data=packet(c,day)
        if not data:print("无有效作答");return
        key=digest(data)
        if args.action=="read":print(dump(dict(snapshot=key,candidates=drill.candidates(data),**data)));return
        preview=args.action=="preview"
        if preview != (time.time()<data["ends"]+90):raise ValueError("请核对学习日是否结束")
        path=LOG/(day+(".preview" if preview else "")+".json")
        if path.exists():
            saved=json.loads(path.read_text())
            if saved.get("page"):print("已核验",saved["page"]);return
            body=saved["event"]
        else:
            result=json.load(sys.stdin)
            if result["snapshot"]!=key:raise ValueError("学习记录已变化，请重新读取")
            body=event(data,result["summary"],result["plan"],preview)
            if not preview:
                quiz=drill.bind(drill.build(data,result["focus"]),reports._fetch(c,day))
                drill.save(DATABASE.parent,quiz)
                print("次日抽考候选",quiz["day"],len(quiz["items"]))
        c.rollback()
        client=Notion(vault.read(vault.account(PROFILE,API_ROOT)))
        client.validate()
        if not enabled(c):raise ValueError("同步已关闭")
        page=send(client,body,path)
        print("已核验 https://app.notion.com/p/"+page)
if __name__=="__main__":main()

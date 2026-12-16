import json
import os
from datetime import datetime,timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch,Mock
from zoneinfo import ZoneInfo

from deutsch_studio import timing,reports
from deutsch_studio.timing import Meter,lexical,color,display
from deutsch_studio.engine import Sprint,DEFAULT,day_at
from deutsch_studio.state import State,uid,digest
from deutsch_studio.bridge import deliver
from deutsch_studio.notion import Notion
from test_notion import MockNotion,CARD,rich_value,evidence

UNIT=dict(id="isolated/meaning_1",sense="meaning_1",base="isolated",kind="noun",deck="B1",
          fields={"lemma":["Unfall"],"article":["der"],"plural":["die Unfälle"],"meaning":["事故"]},
          word="der Unfall",module="词汇",prompt="事故",cid=1234567890123,new=False,
          subject={"ref":"abcd"*8,"title":"Anki B1 · der Unfall","module":"词汇","source":""})
OTHER={**UNIT,"id":"another/one","fields":{"lemma":["lesen"],"meaning":["阅读"]},"word":"lesen","kind":"verb","base":"another"}
GOOD=dict(valid=True,assisted=False,graded={"lemma":{"correct":True},"plural":{"correct":True}})
BAD=dict(valid=True,assisted=False,graded={"lemma":{"correct":True},"plural":{"correct":False,"error":"plural","given":"bad-private-answer"}})

class Clock:
    def __init__(self,t="2026-12-09T12:00:00"):
        self.stamp=datetime.fromisoformat(t).replace(tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        self.ms=0
    def wall(self):return self.stamp+self.ms/1000
    def mono(self):return self.ms/1000
    def spend(self,m,ms,field=None):
        if field:m.tick(field=field)
        while ms>0:
            dt=min(ms,1000)
            self.ms+=dt
            m.tick()
            ms-=dt
    def meter(self,db,unit=UNIT,token=None,task="sprint"):
        return Meter(db,unit,token or uid(),task,DEFAULT,wall=self.wall,mono=self.mono)

class TimeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=State(tmp.name)
        self.t=Clock()
        self.day=day_at(self.t.wall(),DEFAULT)

    def test_exact_limits_colour_and_visible_time(self):
        self.assertEqual(display(30000),"00:30")
        self.assertEqual(display(3661000),"61:01")
        for n,c in ((0,"normal"),(90000,"normal"),(90001,"yellow"),(120000,"yellow"),(120001,"red")):
            self.assertEqual(color(n),c)

    def test_timed_drill_and_regular_drafts_survive_switches_and_restart(self):
        e=Sprint(self.db,clock=self.t.wall)
        q=e.start([OTHER],"spell")
        e.draft(q["token"],{"lemma":"les"})
        first=self.t.meter(self.db,OTHER,q["token"],"spell")
        self.t.spend(first,8500);first.stop()
        n=e.start([UNIT],"timed",targets={UNIT["id"]:0})
        e.draft(n["token"],{"lemma":"Unf"})
        e=Sprint(State(self.db.folder),clock=self.t.wall)
        r=e.restore_other()
        self.assertEqual((r["token"],e.session["draft"]),(q["token"],{"lemma":"les"}))
        self.assertEqual(self.t.meter(self.db,OTHER,r["token"],"spell").total,8500)
        self.assertEqual(e.restore_other()["token"],n["token"])
        self.assertEqual(e.session["draft"],{"lemma":"Unf"})
        e.submit(n["token"],{"lemma":"Unfall","article":"der","plural":"die Unfälle"})
        self.assertIsNone(e.current())
        self.assertEqual(e.restore_other()["token"],q["token"])
        self.assertIsNone(self.db.get("parked"))

    def test_retries_unlimited_time_pause_resume_and_report(self):
        t=self.t
        first=t.meter(self.db)
        self.assertEqual(first.total,0)
        t.spend(first,10000,"lemma");t.spend(first,20000,"plural")
        first.stop("flipped")
        t.ms+=78000
        first.tick()
        first.finish(BAD)
        self.assertEqual(first.total,30000)
        t.spend(first,9000)
        self.assertEqual(t.meter(self.db,OTHER).total,0)
        self.db=State(self.db.folder)
        again=t.meter(self.db,{**UNIT,"id":"different/card","sense":"sense_2","deck":"A2"},task="spell")
        self.assertEqual(again.total,30000)
        t.spend(again,60000,"plural")
        self.assertEqual((again.total,color(again.total)),(90000,"normal"))
        again.tick(False);t.ms+=3600000;again.tick(True)
        self.assertEqual(again.total,90000)
        t.spend(again,5000)
        self.assertEqual(color(again.total),"yellow")
        again.finish(GOOD)
        last=t.meter(self.db,task="fsrs")
        t.spend(last,25000,"lemma")
        self.assertEqual(color(last.total),"yellow")
        t.spend(last,5000);last.finish(GOOD)
        self.assertEqual(last.total,125000)
        self.assertEqual(color(last.total),"red")
        self.assertEqual(reports.refresh(self.db),1)
        self.assertEqual(reports.refresh(self.db),0)
        rep=reports.report(self.db,self.day)
        self.assertEqual((rep["word_count"],rep["red"],rep["total_ms"],rep["candidates"]),(1,1,125000,1))
        w=rep["words"][0]
        self.assertEqual((w["attempts"],w["errors"],w["independent"],w["priority"]),(3,{"plural":1},2,"高"))
        self.assertEqual(w["focus_ms"],dict(lemma=40000,plural=85000))
        self.assertEqual([x["ms"] for x in w["rounds"]],[30000,65000,30000])
        self.assertEqual(w["b1"]["counts"],[1,2])
        self.assertEqual(w["b1"]["lemma_hits"],1)
        for ext in (".md",".json"):
            p=reports.folder(self.db)/(self.day+ext)
            for forbidden in ("bad-private-answer","1234567890123","abcd"*8,"isolated/meaning_1",first.token):
                self.assertNotIn(forbidden,p.read_text())
            self.assertEqual(p.stat().st_mode & 0o777,0o600)
        self.assertEqual(json.loads((reports.folder(self.db)/(self.day+".json")).read_text()),rep)
        req=reports.ai_request(rep)["words"][0]
        self.assertEqual(req["round_seconds"],[30,65,30])
        self.assertEqual(req["focus_seconds"],{"lemma":40,"plural":85})
        self.assertEqual(reports.targets(self.db,self.day,rep,[UNIT,OTHER]),{UNIT["id"]:0})

    def test_draft_checkpoint_restart_and_uncounted_sleep(self):
        t=self.t
        m=t.meter(self.db)
        t.spend(m,6000,"lemma")
        m2=t.meter(State(self.db.folder),token=m.token)
        self.assertEqual(m2.total,6000)
        t.ms+=129000
        m2.tick()
        t.spend(m2,7000)
        m2.hint()
        m2.stop()
        m3=t.meter(State(self.db.folder),token=m.token)
        self.assertEqual((m3.total,m3.hints),(13000,1))
        t.spend(m3,1000)
        m3.finish({**GOOD,"assisted":True})
        self.assertFalse(m3.finish(BAD))
        w=reports.report(self.db,self.day)["words"][0]
        self.assertEqual((w["ms"],w["assisted"],w["hints"],w["independent"]),(14000,1,1,0))
        with self.assertRaises(ValueError):t.meter(self.db,token=m.token)

    def test_day_slices_no_double_count_assessment(self):
        t=Clock("2026-12-14T03:59:58.500")
        m=t.meter(self.db)
        t.spend(m,2900,"lemma")
        self.assertEqual((m.day,m.total,m.elapsed),("2026-12-14",1400,2900))
        m.finish(BAD)
        self.assertEqual(reports.days(self.db),["2026-12-14","2026-12-13"])
        a=reports.report(self.db,"2026-12-13")["words"][0]
        b=reports.report(self.db,"2026-12-14")["words"][0]
        self.assertEqual((a["ms"],a["attempts"],b["ms"],b["attempts"]),(1500,0,1400,1))
        self.assertEqual(reports.refresh(self.db),2)
        t.ms+=86400000
        self.assertEqual(t.meter(self.db).total,0)

    def test_speed_compares_the_same_unaided_correct_exercise_only(self):
        t=self.t
        def one(duration,result=GOOD,**kwargs):
            m=t.meter(self.db,**kwargs)
            t.spend(m,duration)
            m.finish(result)
        one(89000)
        t.ms+=86400000*2
        one(15000);one(25000)
        one(24000,{**GOOD,"assisted":True})
        one(43000,BAD)
        one(78000,task="fsrs")
        one(1000,unit={**UNIT,"id":"isolated/second_meaning"})
        one(2000,dict(valid=True,graded={"lemma":{"correct":True}}))
        t.ms+=86400000*6
        one(11500);one(13500)
        today=day_at(t.wall(),DEFAULT)
        reports.refresh(self.db)
        rep=reports.report(self.db,today)
        w=rep["words"][0]
        self.assertEqual(w["comparison"],dict(mode="sprint",fields=["lemma","plural"],
                today_ms=12500,previous_ms=20000,change_ms=-7500,today_n=2,previous_n=2,lookback_days=7))
        self.assertIn("快了 7.5 秒",reports.markdown(rep))
        self.assertEqual(reports.ai_request(rep)["words"][0]["comparable"],dict(today_ms=12500,
                     previous_ms=20000,today_n=2,previous_n=2))
        self.assertEqual(rep,json.loads((reports.folder(self.db)/(today+".json")).read_text()))

    def test_production_sentence_and_sharp_s_boundaries(self):
        for k in ("transfer","generated","output"):
            self.assertIsNone(lexical({**UNIT,"task":k}))
        self.assertIsNone(lexical({"fields":{"text":["Guten Tag!"]}}))
        self.assertIsNone(lexical({"fields":{"lemma":["info@example.com"]}}))
        def ident(s):return lexical({"fields":{"lemma":[s]}})[0]
        self.assertNotEqual(ident("Maße"),ident("Masse"))
        self.assertNotEqual(ident("Morgen"),ident("morgen"))
        self.assertEqual(ident("schön"),ident("scho\u0308n"))
        self.assertIsNone(reports.frequency("in der Nähe")["sets"])
        self.assertEqual(reports.frequency("das Beispielxyz")["hits"],0)

    def test_engine_finalizes_and_undo_invalidates_score_and_timed_queue(self):
        t=self.t
        e=Sprint(self.db,clock=t.wall)
        q=e.start([UNIT])
        m=t.meter(self.db,token=q["token"])
        t.spend(m,93100,"plural")
        m.stop("flipped")
        e.submit(q["token"],dict(lemma="Unfall",article="der",plural="Unfallen"),m.ms)
        reports.refresh(self.db)
        self.assertEqual(len(self.db.due("notion",now=10**10)),2)
        e.undo()
        reports.refresh(self.db)
        self.assertEqual(self.db.due("notion",now=10**10),[])
        w=reports.report(self.db,e.day)["words"][0]
        self.assertEqual((w["ms"],w["attempts"],w["candidate"],w["errors"]),(93100,0,False,{}))
        self.assertEqual(t.meter(self.db).total,93100)
        self.assertEqual(self.db.summary(e.day)["attempts"],0)

    def test_notional_daily_upsert_outage_and_deliver_once(self):
        t=self.t
        m=t.meter(self.db);t.spend(m,94000);m.finish(BAD)
        reports.refresh(self.db)
        self.assertEqual(len(self.db.due("notion",now=t.wall()+600)),0)
        end=timing.midnight(self.day,"Asia/Shanghai",4)
        self.assertFalse(self.db.due("notion",now=end+89))
        first=self.db.due("notion",now=end+91)[0]
        m=t.meter(self.db);t.spend(m,45000);m.finish(GOOD)
        reports.refresh(self.db)
        second=self.db.due("notion",now=end+91)
        self.assertEqual(len(second),1)
        self.assertEqual(second[0]["id"],first["id"])
        self.assertIn("139 秒",second[0]["body"])
        with self.assertRaises(ValueError):self.db.receipt(first["id"],first["body"])
        event=json.loads(second[0]["body"])
        self.assertEqual(event["kind"],"timing")
        self.assertNotIn("fsrs_next",event)
        server=MockNotion()
        client=Notion("fixture-only",opener=server)
        with self.db.transaction() as c:c.execute("update outbox set due=0")
        def lost(method,path,body,result):
            if method=="POST" and path==["pages"]:raise TimeoutError()
        server.hook=lost
        self.assertEqual(deliver(self.db,client),0)
        self.assertEqual(server.created,1)
        server.hook=None
        with self.db.transaction() as c:c.execute("update outbox set due=0")
        self.assertEqual(deliver(State(self.db.folder),Notion("fixture-only",opener=server)),1)
        reports.refresh(self.db,self.day)
        self.assertEqual(deliver(self.db,client),0)
        self.assertEqual(server.created,1)
        self.assertEqual(server.pages[CARD]["properties"]["下次复习"]["date"],None)

    def test_day_receipt_does_not_replace_correction_or_change_fsrs(self):
        api=MockNotion()
        client=Notion("fixture",opener=api)
        original=evidence(occurred="2026-12-09",sequence_ms=12,priority="中")
        page=client.push(original)
        timed=evidence(id="timer",kind="timing",mode="daily",occurred="2026-12-09",
                       sequence_ms=77,observation="耗时 95 秒",priority="高",field="词形")
        self.assertEqual(client.push(timed),page)
        self.assertEqual(client.push(timed),page)
        self.assertEqual(api.created,1)
        props=api.pages[page]["properties"]
        self.assertEqual(rich_value(props["最新观察"]["rich_text"]),original["observation"])
        self.assertEqual(props["证据类型"]["select"]["name"],"真实纠错")
        self.assertEqual(props["复习优先级"]["select"]["name"],"高")
        self.assertIsNone(api.pages[CARD]["properties"]["下次复习"]["date"])

    def test_ambiguous_senses_have_only_a_local_aggregate(self):
        a=UNIT
        b={**UNIT,"id":"isolated/other","subject":{**UNIT["subject"],"ref":"caef"*8}}
        whole=timing.whole_card([a,b])
        self.assertFalse(timing.target_for(whole))
        m=self.t.meter(self.db,a);self.t.spend(m,94000);m.stop()
        m=self.t.meter(self.db,b);self.t.spend(m,1000);m.finish(BAD)
        reports.refresh(self.db)
        self.assertEqual(reports.report(self.db,self.day)["total_ms"],95000)
        self.assertEqual(self.db.due("notion",now=10**10),[])

    def test_unsaved_report_retry_and_stale_ai(self):
        m=self.t.meter(self.db);self.t.spend(m,20000);m.finish(GOOD)
        with patch.object(reports,"_replace",side_effect=OSError("full")):
            with self.assertRaises(OSError):reports.refresh(self.db)
        self.assertEqual(reports.refresh(State(self.db.folder)),1)
        rep=reports.report(self.db,self.day)
        mock=Mock()
        mock.review_time.return_value=dict(status="ok",result=dict(summary="测试",items=[]))
        with patch("deutsch_studio.bridge.ai_worker",return_value=mock):
            reports.review_ai(self.db,"offline",rep)
        self.assertIn("ai",reports.report(self.db,self.day))
        n=self.t.meter(self.db);self.t.spend(n,5000);n.finish(BAD)
        self.assertNotIn("ai",reports.report(self.db,self.day))

    def test_legacy_migration_preserves_every_old_row(self):
        c=sqlite3.connect(self.db.file)
        c.execute("insert into kv values('original','[1,2]')")
        c.execute("drop table word_time")
        c.execute("drop table output_attempts")
        c.execute("drop table time_dirty")
        c.execute("pragma user_version=2")
        c.commit();c.close()
        db=State(self.db.folder)
        self.assertEqual(db.get("original"),[1,2])
        with db.transaction(write=False) as c:
            self.assertEqual(c.execute("pragma integrity_check").fetchone()[0],"ok")
            self.assertEqual(c.execute("pragma user_version").fetchone()[0],4)

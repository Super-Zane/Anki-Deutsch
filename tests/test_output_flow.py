"""End-to-end checks for the separation of production and word recall."""
import json
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
from deutsch_studio import output, reports
from deutsch_studio.bridge import make_request,deliver
from deutsch_studio.engine import DEFAULT,Sprint,day_at
from deutsch_studio.state import State,dump
from deutsch_studio.notion import Notion
from deutsch_studio.output_tasks import make_generation
from deutsch_studio.timing import lexical
from test_notion import MockNotion
from test_timing import UNIT,OTHER,Clock,BAD
from test_output_tasks import grade_result,generated

ANSWER="Obwohl ich müde war, beobachtete ich den Unfall ganz genau."
REFERENCE="Obwohl der Unfall gefährlich war, wurde niemand verletzt."
PROMPT="描述一次发生事故时出乎意料的情况。"

class Production(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=State(tmp.name)
        self.t=Clock()
        self.day=day_at(self.t.wall(),DEFAULT)
        self.col=SimpleNamespace(db=Mock())
        self.col.db.all.return_value=[(UNIT["cid"],100000)]
        self.other={**OTHER,"cid":2222}
        m=patch.object(output,"catalog",return_value=[UNIT,self.other])
        self.addCleanup(m.stop)
        self.mock_catalog=m.start()
        self.worker=Mock()
        patcher=patch.object(output,"ai_worker",return_value=self.worker)
        self.addCleanup(patcher.stop)
        patcher.start()
        self.worker.generate.side_effect=lambda req:dict(status="ok",result=generated(req,PROMPT,REFERENCE))
        self.worker.grade.side_effect=lambda req:dict(status="ok",result=grade_result(req))

    def pool(self):
        return output.learned(self.col,self.db,self.day)

    def answer(self):
        s=output.plan(self.db,self.pool(),1,"obwohl")
        output.save(self.db,s,replace=True)
        res=output.generate(self.db,"fixture",s)
        self.assertEqual(res["status"],"ok")
        s=output.set_question(self.db,s,res["exercise"])
        s["draft"]=ANSWER
        output.save(self.db,s)
        return s

    def test_only_learned_words_and_unambiguous_personal_history(self):
        self.assertEqual([i["unit"]["word"] for i in self.pool()],["der Unfall"])
        self.col.db.all.return_value=[]
        self.assertFalse(self.pool())
        e=Sprint(self.db,clock=self.t.wall)
        q=e.start([self.other])
        self.assertFalse(self.pool())
        e.submit(q["token"],{"lemma":"lesen"})
        self.assertEqual([i["unit"]["word"] for i in self.pool()],["lesen"])
        e.undo()
        self.assertFalse(self.pool())
        for k in ("transfer","output","generated"):
            with self.assertRaises(ValueError):e.start([UNIT],k)
            self.assertFalse(make_request(dict(unit={**UNIT,"fields":{**UNIT["fields"],k:["Unfall"]}},
                                          keys=[k],prompt="造句"),{k:"Ich teste."}))

    def test_slow_scope_and_dedup(self):
        t=self.t
        m=t.meter(self.db);t.spend(m,92000);m.finish(BAD)
        self.assertTrue(self.pool()[0]["slow"])
        p=output.plan(self.db,self.pool()*2,5,scope="slow",query="事故")
        self.assertEqual(len(p["items"]),1)
        self.assertEqual(output.current(p)["lex"],lexical(UNIT)[0])
        with self.assertRaises(ValueError):output.plan(self.db,self.pool(),scope="missed")
        self.t.ms+=7*24*3600*1000
        self.day=day_at(t.wall(),DEFAULT)
        self.assertFalse(self.pool()[0]["slow"])

    def test_draft_recovery_one_commit_and_atomic_undo(self):
        e=Sprint(self.db,clock=self.t.wall)
        q=e.start([UNIT])
        e.draft(q["token"],{"lemma":"Unfa"})
        before=self.db.get("session")
        meter=self.t.meter(self.db,token=q["token"])
        self.t.spend(meter,31500);meter.stop()
        initial=reports.report(self.db,self.day)
        s=self.answer()
        self.db=State(self.db.folder)
        self.assertEqual(self.db.get(output.SESSION),s)
        result=output.grade(self.db,"fixture",s)
        self.assertEqual(result["status"],"ok")
        req=self.worker.grade.call_args.args[0]
        self.assertEqual(req["reference"],"")
        self.assertNotIn(REFERENCE,dump(req))
        v=result["feedback"]
        b=output.record(self.db,s,v,DEFAULT,self.t.wall())
        with self.assertRaises(ValueError):output.record(self.db,s,v,DEFAULT,self.t.wall())
        self.assertEqual(output.stats(self.db,self.day)["independent"],1)
        event=json.loads(self.db.due("notion",now=10**12)[0]["body"])
        self.assertEqual((event["mode"],event["kind"]),("output","retest"))
        self.assertNotIn(ANSWER,dump(event))
        self.assertNotIn(REFERENCE,dump(event))
        self.assertTrue(event["transfer"])
        self.assertNotIn("fsrs_next",event)
        after=output.undo(self.db,b)
        self.assertTrue(after["assisted"])
        self.assertFalse(output.past(self.db))
        self.assertFalse(self.db.due("notion",now=10**12))
        output.record(self.db,after,v,DEFAULT,self.t.wall())
        self.assertEqual(output.stats(self.db,self.day),dict(total=1,independent=0,assisted=1,missed=0))
        self.assertFalse(self.db.due("notion",now=10**12))
        self.assertEqual(self.db.get("session"),before)
        self.assertFalse(self.db.fields())
        self.assertEqual(self.db.summary(self.day)["attempts"],0)
        self.assertEqual(reports.report(self.db,self.day),initial)

    def test_uncertain_offline_changed_draft_and_assisted_never_emit_wrong_evidence(self):
        s=self.answer()
        self.worker.grade.side_effect=lambda req:dict(status="pending",retryable=True)
        self.assertEqual(output.grade(self.db,"fixture",s)["status"],"pending")
        self.worker.grade.side_effect=lambda req:dict(status="ok",result=grade_result(req,
                                       uncertainty={"uncertain":True,"reason":"unknown"}))
        self.assertEqual(output.grade(self.db,"fixture",s)["status"],"pending")
        with self.assertRaises(ValueError):output.record(self.db,s,dict(passed=None),DEFAULT)
        output.save(self.db,{**s,"draft":"Nachtrag"})
        with self.assertRaises(ValueError):output.record(self.db,s,dict(passed=True,semantic=True,
            grammar=True,target=True),DEFAULT,self.t.wall())
        self.assertFalse(self.db.due("notion",now=10**12))
        self.assertFalse(output.past(self.db))

    def test_failed_target_requeues_same_structure_and_is_distinct_from_spelling(self):
        s=self.answer()
        s["draft"]="Gestern sah ich einen Unfall."
        output.save(self.db,s)
        self.worker.grade.side_effect=lambda req:dict(status="ok",result=grade_result(req,
                                         fields=dict(text="partial"),target_met=False))
        v=output.grade(self.db,"fixture",s)["feedback"]
        self.assertFalse(v["passed"])
        b=output.record(self.db,s,v,DEFAULT,self.t.wall())
        self.assertEqual(b["missed"],1)
        p=output.plan(self.db,self.pool(),scope="missed")
        self.assertEqual(output.current(p)["structure"],"obwohl")
        self.assertFalse(self.db.fields())
        self.assertEqual(output.generate(self.db,"fixture",p)["status"],"invalid")
        self.db.set("settings",dict(push=True))
        with self.db.transaction() as c:c.execute("UPDATE outbox SET due=0")
        n=MockNotion()
        client=Notion("mock-only",opener=n)
        self.assertEqual(deliver(self.db,client),1)
        self.assertEqual(deliver(self.db,client),0)
        self.assertEqual(n.created,1)
        with self.assertRaises(ValueError):output.undo(self.db,b)
        self.assertEqual(output.stats(self.db,self.day)["missed"],1)

if __name__=="__main__":unittest.main()

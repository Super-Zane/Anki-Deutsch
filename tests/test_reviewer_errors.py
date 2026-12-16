import json
import tempfile
import unittest
from deutsch_studio import timing,reports
from deutsch_studio.bridge import deliver
from deutsch_studio.state import State
from deutsch_studio.notion import Notion
from deutsch_studio.reviewer_errors import clean,attach
from test_timing import Clock
from test_notion import MockNotion

SAMPLE=dict(field="复数（含冠词）",given="die Grunder",expected="die Gründe",reason="复数词形错误")

class NativeErrorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=State(tmp.name)
        t=Clock()
        self.m=t.meter(self.db,task="reviewer")
        t.spend(self.m,2900)
        self.m.stop("flipped")
        self.rows=clean([SAMPLE,SAMPLE])
        self.assertEqual(len(self.rows),1)

    def rate(self,c):
        self.assertTrue(timing.finalize(c,self.m.token,"rated",{},log_id=101,ease=3))
        self.assertTrue(attach(c,self.m.token,101,self.rows))
        self.assertFalse(attach(c,self.m.token,101,self.rows))

    def test_checked_only_and_undo(self):
        with self.db.transaction() as c:
            self.assertFalse(attach(c,self.m.token,101,self.rows))
            self.rate(c)
            self.assertFalse(attach(c,self.m.token,102,self.rows))
        self.assertFalse(self.db.due("notion"))
        self.assertEqual(len(self.db.due("notion",now=10**10)),1)
        with self.db.transaction() as c:
            timing.ungrade(c,self.m.token)
            self.assertFalse(attach(c,self.m.token,101,self.rows))
        self.assertFalse(self.db.due("notion",now=10**10))
        self.assertFalse(reports.report(self.db,self.m.day)["words"][0]["errors"])

    def test_delivery_and_privacy(self):
        with self.db.transaction() as c:
            self.rate(c)
            c.execute("UPDATE outbox SET due=0")
        rep=reports.report(self.db,self.m.day)
        self.assertEqual(rep["words"][0]["errors"],{"plural":1})
        request=reports.ai_request(rep)
        self.assertEqual(request["words"][0]["mistakes"],[{**SAMPLE,"ms":2900}])
        self.assertNotIn(self.m.token,json.dumps(request))
        api=MockNotion()
        client=Notion("fixture-only",opener=api)
        self.assertEqual(deliver(self.db,client),1)
        self.assertEqual(deliver(self.db,client),0)
        self.assertEqual(api.created,1)
        data=json.dumps(api.blocks,ensure_ascii=False)
        for part in ("die Grunder","die Gründe","复数词形错误","Anki 原生复习"):
            self.assertIn(part,data)
        with self.db.transaction() as c:
            timing.ungrade(c,self.m.token)
            self.assertEqual(c.execute("SELECT error FROM outbox").fetchone()[0],"native_undo")

    def test_reject_ambiguous_and_private(self):
        for value in ("","未填","die Gründe","john@example.org","https://example.org",123,None):
            self.assertFalse(clean([{**SAMPLE,"given":value}]))
        self.assertFalse(clean(None))
        self.assertEqual(clean([{**SAMPLE,"given":"die Grunde"}])[0]["reason"],"变音符号")

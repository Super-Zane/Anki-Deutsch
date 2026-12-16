import unittest,tempfile
from test_timing import UNIT,OTHER,State,Sprint,Clock
from deutsch_studio import drill

class Quiz(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db=State(t.name)
        self.engine=Sprint(self.db,clock=Clock().wall)
        self.data=dict(day="2026-12-08",words=[dict(word="der Unfall",seconds=28,b1="2/2 套 · 4 次",
            rounds=[dict(mistakes=[dict(field="冠词",given="das",expected="der",reason="错")])])])

    def test_focus(self):
        self.data["words"].append(dict(self.data["words"][0],word="der Test",b1="样题未命中"))
        plan=drill.build(self.data,[1,0,0])
        self.assertEqual([r["word"] for r in plan["items"]],["der Unfall","der Test"])
        self.assertRaises(ValueError,drill.build,self.data,[-1])
        self.assertFalse(drill.build(self.data,[])["items"])
        self.assertEqual(plan["day"],self.engine.day)

    def test_source(self):
        other=dict(UNIT,cid=43,id="another",base="another")
        plan=drill.build(self.data,[0])
        self.assertFalse(drill.select([UNIT,other],plan["items"]))
        drill.bind(plan,[dict(word=UNIT["word"],cid=UNIT["cid"],state="rated")])
        self.assertEqual(drill.select([UNIT,other],plan["items"]),{UNIT["id"]:["article"]})

    def test_fields_and_restore(self):
        e=self.engine
        old=e.start([OTHER])
        drill.save(self.db.folder,drill.build(self.data,[0]))
        q=drill.start(e,[UNIT,OTHER])
        self.assertEqual(q["keys"],["article"])
        self.assertNotIn("der Unfall",q["prompt"])
        self.assertEqual(e.resume_slot("before_daily")["token"],old["token"])
        self.assertEqual(e.resume_slot("daily_saved")["token"],q["token"])
        e.submit(q["token"],{"article":"der"})
        self.assertEqual(len(e.hist),1)
        self.assertEqual(e.undo()["keys"],["article"])

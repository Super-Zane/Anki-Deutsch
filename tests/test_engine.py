import json
from pathlib import Path
import tempfile
import time
import unittest
from deutsch_studio.state import State
from deutsch_studio.engine import Sprint,identity,required,stage,visible,update,DEFAULT,day_at,prepare


def unit(i=0):
    f=dict(lemma=["abhängen"],prep=["von"],case=["D"],preterite=["hing ab"],participle=["abgehangen"],aux=["haben"])
    if i:
        f=dict(lemma=["Wort"+str(i)],article=["das"],plural=["die Wörter"])
    return dict(id=str(i),base=str(i),kind="verb" if not i else "noun",sense="s1",fields=f,word=f['lemma'][0],
                module="词汇",prompt="取决于" if not i else "测试",new=False,deck="B1",example="Wir müssen davon abhängen.")

class EngineTest(unittest.TestCase):
    def setUp(self):
        self.root=tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.db=State(self.root.name)
        self.t=1797200000
        self.e=Sprint(self.db,clock=lambda:self.t)
        self.pool=[unit(i) for i in range(7)]

    def go(self,bad="",assisted=False):
        q=self.e.current()
        vals={k:("falsch" if k==bad else q["unit"]["fields"][k][0]) for k in q["keys"]}
        return self.e.submit(q["token"],vals,111,assisted=assisted)

    def test_repair_gap_resume_and_exit(self):
        self.e.start(self.pool)
        self.assertEqual(self.e.current()['keys'],list(unit()["fields"]))
        self.go('participle')
        for _ in range(3):
            self.assertNotEqual(self.e.current()['unit']['id'],'0')
            self.go()
        q=self.e.current()
        self.assertEqual(q['keys'],['lemma','participle'])
        self.e.draft(q['token'],{'lemma':'abh'},elapsed=60)
        self.e=Sprint(self.db,clock=lambda:self.t)
        self.assertEqual(self.e.session['draft'],{'lemma':'abh'})
        self.assertFalse(self.go()['passed'])
        for _ in range(3):self.go()
        self.assertEqual(self.e.current()['keys'],['lemma','participle'])
        self.assertTrue(self.go()['passed'])
        self.assertIsNone(self.e.current())
        self.assertEqual(self.e.hist[identity(unit(),'prep')]['attempts'],1)
        self.assertEqual(self.e.hist[identity(unit(),'lemma')]['attempts'],3)
        self.assertEqual(self.e.hist[identity(unit(),'participle')]['independent'],2)
        self.assertEqual(len(self.e.session['passed']),7)
        self.assertEqual(self.db.summary(self.e.day)['words'],7)

    def test_stable_fail_and_check(self):
        u=unit()
        for i in range(2):
            self.e.start([u])
            self.go()
            self.t+=86400
        self.e.start([u])
        self.assertEqual(self.e.current()['keys'],['lemma'])
        self.go()
        self.t+=86400*2
        self.e.start(self.pool)
        self.assertIn("prep",self.e.current()['keys'])
        self.go('prep')
        x=self.e.hist[identity(u,"prep")]
        self.assertEqual(stage(x,self.e.day),'weak')
        self.assertEqual(x['independent'],2)
        self.assertEqual(x['cross_ok'],1)

    def test_hints_skips_no_success(self):
        self.e.start(self.pool)
        self.go(assisted=True)
        self.assertTrue(all(not v['independent'] for v in self.e.hist.values()))
        q=self.e.current()
        self.e.submit(q['token'],{},skip=True)
        self.assertEqual(self.db.summary(self.e.day)['attempts'],1)

    def test_undo_and_race(self):
        self.pool[0]['notion']='a'*32
        self.e.start(self.pool)
        other=Sprint(self.db,clock=lambda:self.t)
        q=self.e.current()
        self.go('participle')
        with self.assertRaises(ValueError):other.submit(q['token'],{})
        with self.assertRaises(ValueError):self.e.submit(q['token'],{})
        self.assertEqual(self.db.metrics()['notion/ready'],1)
        self.assertEqual(self.e.undo()['unit']['id'],'0')
        self.assertEqual(self.e.hist,{})
        self.assertTrue(self.e.session['assisted'])
        self.assertNotIn("notion/ready",self.db.metrics())

    def test_dictation_requires_playback(self):
        self.e.start(self.pool,'listen')
        q=self.e.current()
        with self.assertRaises(ValueError):self.go()
        self.assertTrue(self.e.submit(q['token'],dict(listen="abhängen"),heard=True)['passed'])
        self.assertNotIn(identity(unit(),'lemma'),self.e.hist)

    def test_ai_unknown_deferred(self):
        u={**unit(),"fields":{"text":["Ich bin hier."]},"open":True,"kind":"sentence"}
        self.e.start([u])
        q=self.e.current()
        r=self.e.submit(q['token'],{'text':'Ich bin da.'},ai=dict(status='pending'),pending={'answer':'Ich bin da.'})
        self.assertFalse(r['passed'])
        self.assertFalse(self.e.hist)
        self.assertEqual(self.db.metrics()['ai/ready'],1)

    def test_single_word_is_deferred(self):
        self.e.start([unit()])
        self.go('participle')
        self.assertIsNone(self.e.current())
        self.assertIn('0',self.e.session['pending'])

    def test_clock_expiry(self):
        self.e.start(self.pool,seconds=.1)
        self.go()
        self.assertIsNone(self.e.current())
        self.assertEqual(self.e.session['ms'],111)

    def test_thresholds(self):
        u=unit()
        for d,n in [(0,1),(1,3),(3,7),(7,14)]:
            self.t+=d*86400
            self.e.start([u]);self.go()
            self.assertEqual(self.e.hist[identity(u,'prep')]['due'],day_at(self.t+86400*n,DEFAULT))

    def test_no_prompt_leak(self):
        u=unit();u['prompt']='取决于（abhängen）'
        self.assertNotIn('abhängen',self.e.start([u])['prompt'])

    def test_last_target_uses_spacers_without_inflating_total(self):
        self.e.start(self.pool,count=1)
        self.go('participle')
        for cycle in range(2):
            for _ in range(3):
                self.assertTrue(self.e.current()["spacer"])
                self.go()
            self.assertEqual(self.e.current()["unit"]["id"],"0")
            self.assertEqual(self.go()["passed"],cycle==1)
        self.assertIsNone(self.e.current())
        self.assertEqual(self.e.session["spacers"],6)
        self.assertEqual(self.e.session["total"],1)
        self.assertEqual(self.e.session["passed"],["0"])

    def test_recent_answer_still_assisted_after_restart(self):
        self.e.start(self.pool)
        self.go()
        self.e=Sprint(self.db,clock=lambda:self.t+5)
        self.e.start([unit()])
        self.assertTrue(self.go()["assisted"])
        self.assertEqual(self.e.hist[identity(unit(),'lemma')]['independent'],1)

    def test_weak_mode_returns_to_failed_direction(self):
        q=self.e.start([unit()],"listen")
        self.e.submit(q["token"],{"listen":"ab"},heard=True)
        self.e.start(self.pool[1:4])
        for _ in range(3):self.go()
        q=self.e.start(self.pool,"weak",count=1)
        self.assertEqual(q["keys"],["listen"])
        self.assertEqual(q["unit"]["id"],"0")

    def test_meaningful_prompt_changes_reset_sentence_only(self):
        a={**unit(),"fields":{"text":["Ich bin hier."]},"target":"A"}
        b={**a,"target":"B"}
        self.assertNotEqual(identity(a,"text"),identity(b,"text"))
        self.assertEqual(identity(a,"text"),identity({**a,"hint":"B"},"text"))

    def test_legitimate_local_variant_is_scoped_to_one_task(self):
        from deutsch_studio.bridge import make_request
        u={**unit(),"fields":{"text":["Ich bin hier."]},"open":True,"kind":"sentence"}
        self.e.cfg['variants']={identity(u,"text"):["Hier bin ich."]}
        q=self.e.start([u])
        ans={"text":"Hier bin ich."}
        self.assertIsNone(make_request(q,ans,self.e.cfg["variants"]))
        self.assertTrue(self.e.submit(q["token"],ans)["passed"])
        self.assertNotIn(identity({**u,"prompt":"另一问题"},"text"),self.e.cfg["variants"])

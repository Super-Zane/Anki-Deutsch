"""Compact entry must preserve the evidence of each individual recall."""
import json
import tempfile
import unittest
import unicodedata
from types import SimpleNamespace

from deutsch_studio.anki_adapter import native_grade
from deutsch_studio.engine import (Sprint, identity, question_fields, required, visible)
from deutsch_studio.fields import adapt, grade
from deutsch_studio.noun_input import (DRAFT, NUMBERS, at_cursor, components, compose_draft,
                                       parse_noun, shorthand, with_suffix)
from deutsch_studio.separation import Separation, reference_forms
from deutsch_studio.state import State


def unit(name="Haus", article="das", plural="die Häuser", *, key=None, sense="s1", others=(), only=False):
    word=article+" "+name
    raw={"Word":word,"Type":"名词","MeaningCN":"测试词","QuizData":json.dumps({"key":key or "B1:"+name}),
         "GrammarQuizData":json.dumps({"fields":[
            {"key":"singular","answer":"kein Singular" if only else word},
            {"key":"plural","answer":plural,"accepted":list(others)}]})}
    item,=adapt(raw)
    return {**item,"sense":sense,"id":name+"/"+sense,"base":name,"deck":"B1","module":"词汇"}


def result(u,line,keys=None):
    fields=keys or question_fields(u)
    given=parse_noun(u,fields,line)
    return {k:grade(k,v,u["fields"][k]) for k,v in given.items()}


def wrong(u,line,keys=None):
    return {k for k,r in result(u,line,keys).items() if not r["correct"]}


class Nouns(unittest.TestCase):
    def test_user_examples(self):
        u=unit()
        for line in ("s Haus .er","s Haus  .er","das Haus 。er","s Haus，.er","s Haus ／ ¨er","s Haus / :er",
                     "s Haus / u-er","s Haus die Häuser","s Haus Häuser","s Haus / die Häuser",
                     unicodedata.normalize("NFD","das Haus, Häuser")):
            self.assertEqual(parse_noun(u,question_fields(u),line),
                             {"article":"das","lemma":"Haus","plural":"die Häuser"},line)
        for key in ("B1:Wasser","a2:das Wasser:水"):
            water=unit("Wasser","das","die Wasser / die Wässer",key=key)
            for text in ("s Wasser k","s Wasser X","das Wasser kein Plural","s Wasser die Wasser",
                         "das Wasser die Wässer","s Wasser .","s Wasser -"):
                self.assertFalse(wrong(water,text),text)
            self.assertEqual(wrong(water,"s Wasser"),{"plural"})

    def test_legacy_suffixes_and_ending_only_cases(self):
        cases=[
            ("der","Lehrer","die Lehrer","-"),("der","Tisch","die Tische","-e"),
            ("die","Familie","die Familien","n"),("die","Beratung","die Beratungen","-en"),
            ("das","Kind","die Kinder","er"),("das","Foto","die Fotos","-s"),
            ("die","Ärztin","die Ärztinnen","-nen"),("die","Mutter","die Mütter","."),
            ("der","Ball","die Bälle",".e"),("das","Buch","die Bücher",".er"),
            ("der","Unfall","die Unfälle",".e"),("das","Krankenhaus","die Krankenhäuser",".er"),
            ("der","Garten","die Gärten","¨"),("die","Tochter","die Töchter",":"),
            ("der","Apfel","die Äpfel","."),("das","Mädchen","die Mädchen","-"),
        ]
        for a,s,p,code in cases:
            with self.subTest(s=s):
                self.assertFalse(wrong(unit(s,a,p),f"{a} {s} {code}"))
        self.assertEqual(shorthand(".en"),".en")
        self.assertEqual(shorthand("¨n"),".n")
        self.assertEqual(shorthand("u-er"),".er")

    def test_irregular_plurals_cannot_be_guessed(self):
        u=unit("Museum","das","die Museen")
        for raw in ("s Museum / Museen","das Museum / die Museen","s Museum Museen","s Museum，Museen"):
            self.assertFalse(wrong(u,raw))
        for raw in ("s Museum -en","s Museum / Museen falsch","s Museum / das Museen","s Museum / -"):
            self.assertEqual(wrong(u,raw),{"plural"},raw)

    def test_preserve_case_diacritics_order_and_incorrect_fields(self):
        u=unit()
        for a in ("den","e","der","ein","dem","eine","des"):
            self.assertEqual(wrong(u,a+" Haus .er"),{"article"})
        self.assertEqual(wrong(u,"Haus .er"),{"article"})
        self.assertEqual(wrong(u,"s haus / die Häuser"),{"lemma"})
        self.assertEqual(wrong(u,"s Haus die häuser"),{"plural"})
        self.assertEqual(result(u,"s Haus -er")["plural"]["error"],"umlaut")
        self.assertEqual(wrong(u,"s Haus k"),{"plural"})
        self.assertEqual(wrong(u,"s Haus die Haüser"),{"plural"})
        self.assertIn("lemma",wrong(u,"s .er"))
        self.assertIn("lemma",wrong(u,"s Huas .er"))
        self.assertEqual(wrong(u,""),{"article","lemma","plural"})
        self.assertEqual(wrong(u,"s Haus .er / .er"),{"plural"})
        self.assertEqual(wrong(u,"s Haus .er extra"),{"plural"})
        self.assertEqual(wrong(u,"s Haus .er -n"),{"plural"})

    def test_optional_absence_is_not_an_invariant_or_a_win(self):
        u=unit("Atem","der","kein Plural")
        self.assertNotIn("plural",required(u))
        self.assertIn("plural",question_fields(u))
        self.assertTrue(result(u,"r Atem")["plural"]["skipped"])
        for x in ("k","x","K","X","kpl","k. Pl.","kein Plural","无复数"):
            self.assertFalse(wrong(u,"r Atem "+x),x)
            self.assertFalse(result(u,"r Atem "+x)["plural"]["skipped"])
        for x in ("-","0","不变","零变化","-e","die Atem"):
            self.assertEqual(wrong(u,"r Atem "+x),{"plural"},x)
        for x in ("k","X","kein Plural"):
            self.assertEqual(wrong(unit("Ball","der","die Bälle"),"r Ball "+x),{"plural"})

    def test_word_is_already_plural(self):
        eltern=unit("Eltern","die","die Eltern",only=True)
        self.assertTrue(eltern["plural_only"])
        self.assertEqual(question_fields(eltern),["lemma","article"])
        self.assertFalse(wrong(eltern,"e Eltern"))
        self.assertEqual(wrong(eltern,"e Eltern k"),{"lemma"})
        self.assertFalse(wrong(unit("Pommes frites","die","die Pommes frites",only=True),"e Pommes frites"))

    def test_retries_do_not_change_requested_field_ids(self):
        u=unit()
        for keys in (("lemma","plural"),("lemma","article"),("lemma",)):
            self.assertFalse(wrong(u,"s Haus .er",keys))
            self.assertEqual(set(parse_noun(u,keys,"s Haus .er")),set(keys))
        self.assertFalse(wrong(u,"Haus .er",("lemma","plural")))
        self.assertFalse(wrong(u,"s Haus",("lemma","article")))
        self.assertFalse(wrong(u,"Haus",("lemma",)))
        self.assertEqual(components(u,("lemma","article","prep","plural")),("article","lemma","plural"))
        for mode in ("spell","listen","meaning"):
            keys=visible({**u,"fields":{**u["fields"],"listen":["Haus"]}},mode,{},"2026-12-14")
            self.assertEqual(components(u,keys),())

    def test_shortcuts_and_cursor_positions(self):
        u=unit()
        keys=components(u,question_fields(u))
        self.assertEqual(NUMBERS,{"5":"-","6":"-e","7":"-n","8":"-en","9":".e","0":".er"})
        for old in ("s Haus  ","s Haus -e","s Haus k","s Haus / die Häuser","s Haus die Häuser"):
            for new in NUMBERS.values():
                self.assertEqual(with_suffix(u,keys,old,new),"s Haus "+new)
        self.assertEqual(with_suffix(u,keys,"s",".er"),"s")
        self.assertEqual(with_suffix(u,keys,"",".er"),"")
        for s,field in (("","article"),("d","article"),("s","article"),("s ","lemma"),("das Haus","lemma"),
                        ("s Haus  ","plural"),("s Haus /","plural"),("s Haus .er","plural")):
            self.assertEqual(at_cursor(u,keys,s,len(s)),field,s)
        self.assertEqual(at_cursor(u,keys,"s Haus .er",4),"lemma")
        self.assertEqual(at_cursor(u,("lemma","plural"),"Haus ",5),"plural")

    def test_original_correction_only_on_exact_reference(self):
        self.assertEqual(unit(plural="die Haüser")["fields"]["plural"],["die Häuser"])
        self.assertEqual(unit(plural="die Haüser",key="custom")["fields"]["plural"],["die Haüser"])
        self.assertEqual(unit(plural="die Häuser")["fields"]["plural"],["die Häuser"])
        self.assertEqual(unit("Zeitpunkt","der","die e")["fields"]["plural"],["die Zeitpunkte"])
        opts=unit("Umtausch","der","die Umtaüsche / die Umtausche / die Umtäusche")["fields"]["plural"]
        self.assertEqual(opts,["die Umtäusche","die Umtausche"])
        self.assertEqual(wrong(unit(plural="die Haüser"),"s Haus die Haüser"),{"plural"})

    def test_shared_spelling_does_not_merge_plural_grades(self):
        first=unit("Mutter","die","die Mütter")
        second=unit("Mutter","die","die Muttern",sense="s2")
        q=dict(units=[first,second],keys=[(0,"s1","lemma"),(1,"s1","article"),(2,"s1","plural"),
                                        (3,"s2","article"),(4,"s2","plural")])
        def submit(line):
            a=parse_noun(first,("lemma","article","plural"),"e Mutter .")
            b=parse_noun(second,("article","plural"),line)
            ans={str(i):(a if s=="s1" else b)[k] for i,s,k in q["keys"]}
            return native_grade(q,ans)[1]
        for v in ("e -n","e Mutter / -n","e Mutter -n","die / Muttern","e die Muttern"):
            self.assertEqual(submit(v),3,v)
        for v in ("e .","e FALSCH / -n","r -n","e FALSCH -n","e","e k"):
            self.assertEqual(submit(v),1,v)
        with self.assertRaises(ValueError):
            native_grade(q,{"0":"Mutter"})

    def test_resume_1_1_and_exact_compact_draft(self):
        u=unit(); keys=components(u,question_fields(u))
        old={"lemma":"Haus","article":"das","plural":"die Häuser"}
        self.assertEqual(parse_noun(u,keys,compose_draft(u,keys,old)),old)
        for text in ("s Haus   .er","s Haus ","s ",""," r  "):
            self.assertEqual(compose_draft(u,keys,{DRAFT:text}),text)
        self.assertEqual(compose_draft(u,keys,{"article":"s","plural":"die Häuser"}),"s / die Häuser")
        self.assertEqual(wrong(u,"s / die Häuser"),{"lemma"})

    def test_native_focus_scope_and_reversible_reference(self):
        class Note(dict):
            def note_type(self):
                return {"name":"德语B1词汇 (歌德+教材)"}
        note=Note(QuizData='{"key":"B1:Haus"}',Plural="die Haüser",GrammarQuizData='{"answer":"die Haüser"}',
                  DeclensionTable="<tr>Haüsern</tr>")
        card=SimpleNamespace(note=lambda:note)
        raw='<main id="a2-shell"><input value="Haüser"></main>'+note["GrammarQuizData"]+note["DeclensionTable"]
        adapter=Separation(None)
        self.assertEqual(adapter.render(raw,card,"reviewQuestion"),raw)
        adapter.enabled=True
        question=adapter.render(raw,card,"reviewQuestion")
        self.assertIn("ds-noun-focus",question)
        self.assertIn('value="Haüser"',question)
        self.assertIn("Häusern",question)
        self.assertEqual(adapter.render(question,card,"reviewQuestion").count("ds-noun-focus"),1)
        self.assertEqual(adapter.render(raw,card,"previewQuestion"),raw)
        self.assertNotIn("ds-noun-focus",adapter.render(raw,card,"reviewAnswer"))
        self.assertEqual(reference_forms(raw,dict(note,QuizData='{"key":"B1:Baum"}')),raw)
        self.assertEqual(note["Plural"],"die Haüser")
        adapter.detach()
        self.assertEqual(adapter.render(raw,card,"reviewQuestion"),raw)


class SprintNouns(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db=State(folder.name)
        self.engine=Sprint(self.db,clock=lambda:1797200000)

    def start(self, target):
        fillers=[unit("Test"+str(n),"das","die Tests") for n in range(7)]
        q=self.engine.start([target,*fillers],count=1,targets={target["id"]:0})
        self.assertEqual(q["unit"]["id"],target["id"])
        return q

    def send(self, line, assisted=False):
        q=self.engine.current()
        u=q["unit"]
        raw={DRAFT:line}
        values=parse_noun(u,q["keys"],line,supplied=True)
        return self.engine.submit(q["token"],values,3400,assisted=assisted,raw_draft=raw)

    def retry(self):
        for _ in range(3):
            q=self.engine.current()
            self.assertTrue(q["spacer"])
            self.engine.submit(q["token"],{k:q["unit"]["fields"][k][0] for k in q["keys"]})
        return self.engine.current()

    def test_empty_optional_is_not_logged_as_success(self):
        u=unit("Atem","der","kein Plural")
        self.start(u)
        self.assertTrue(self.send("r Atem")["passed"])
        self.assertNotIn(identity(u,"plural"),self.engine.hist)

    def test_blank_cannot_clear_known_weak_plural(self):
        u=unit("Atem","der","kein Plural")
        self.start(u)
        self.assertFalse(self.send("r Atem -e")["passed"])
        self.assertEqual(self.retry()["keys"],["lemma","plural"])
        again=self.send("Atem")
        self.assertEqual(again["graded"]["plural"]["error"],"missing")
        self.assertFalse(again["passed"])
        self.assertEqual(self.engine.session["pending"][u["id"]],["plural"])
        self.assertEqual(self.retry()["keys"],["lemma","plural"])
        self.assertFalse(self.send("Atem x")["passed"])

    def test_hidden_correct_fields_not_credited(self):
        u=unit()
        self.start(u)
        self.send("r Haus .er")
        self.assertEqual(self.retry()["keys"],["lemma","article"])
        scores=self.send("s Haus .er")
        self.assertTrue(scores["graded"]["article"]["correct"])
        self.assertNotIn("plural",scores["graded"])
        self.assertEqual(self.engine.hist[identity(u,"plural")]["attempts"],1)

    def test_voluntary_incorrect_component_is_identified(self):
        u=unit()
        self.start(u)
        self.send("s Haus -er")
        self.assertEqual(self.retry()["keys"],["lemma","plural"])
        scores=self.send("r Haus .er")
        self.assertEqual(scores["graded"]["article"]["error"],"article")
        self.assertEqual(self.engine.hist[identity(u,"article")]["errors"],1)
        self.assertFalse(scores["passed"])

    def test_undo_restores_raw_spacing_and_removes_all_credits(self):
        u=unit()
        self.start(u)
        scores=self.send("s Haus  .er")
        self.assertTrue(scores["passed"])
        self.assertEqual(len(self.engine.hist),3)
        self.engine.undo()
        self.assertEqual(self.engine.session["draft"],{DRAFT:"s Haus  .er"})
        self.assertTrue(self.engine.session["assisted"])
        self.assertEqual(self.db.fields(),{})

    def test_paste_is_never_independent(self):
        u=unit()
        self.start(u)
        scores=self.send("s Haus .er",assisted=True)
        self.assertTrue(scores["assisted"])
        self.assertFalse(any(r["independent"] for r in scores["graded"].values()))
        self.assertTrue(all(v["assisted"]==1 for v in self.engine.hist.values()))

import unittest
from deutsch_studio import colours as c

class Palette(unittest.TestCase):
    def test_gender(self):
        items=[]
        for a,t in zip(('der','die','das'),('#F6B94C','#4C91D3','#34836F')):
            u=dict(kind='noun',fields={'article':[a]},word=a+' Band')
            items.append(u)
            self.assertEqual(c.lexical(u),t)
            self.assertEqual(c.lexical(u,'plural'),'#9876D0')
            for dark in (True,False):
                q=c.question(u,'<提示>',1,False,dark)
                self.assertNotIn(t,q)
                self.assertIn('&lt;提示&gt;',q)
        c.annotate(items,{})
        for u in items:
            self.assertEqual(c.group(u,False,True),c.lexical(u))
            self.assertNotEqual(c.group(u,True,True),c.group(u,True))

    def test_usage(self):
        rows=[dict(kind='verb',fields={'preterite':[x],'participle':['gesandt']}) for x in ('a','b','b','a')]
        c.annotate(rows,{})
        self.assertEqual([r['colour_group'] for r in rows],[0,1,1,0])
        for dark,t in enumerate(('#3BB887','#A5E4C8')):
            html=c.question(rows[1],'发送',2,True,dark)
            self.assertIn(t,html)
            self.assertIn(c.GROUPS[dark][1],html)
            self.assertEqual(html.count('发送'),2)

class Examples(unittest.TestCase):
    def test_adjective(self):
        for dark in (False,True):
            text=c.example_html("Recht, rechten & gerecht <x>",dict(kind="adj",fields={"lemma":["recht"]}),dark)
            self.assertEqual(text.count("</span>"),2)
            self.assertIn("&amp; gerecht &lt;x&gt;",text)
    def test_noun(self):
        text=c.example_html("Haus Häuser Hausaufgaben",dict(kind="noun",fields={"lemma":["Haus"],"article":["das"],"plural":["die Häuser"]}))
        self.assertIn("#34836F",text)
        self.assertIn("#9876D0",text)
        self.assertIn(">ä</span>us",text)
        self.assertIn(">er</span>",text)
    def test_verb(self):
        u=dict(kind="verb",fields={"lemma":["abhauen"],"present_er":["haut ab"],"participle":["abgehauen"]})
        self.assertEqual(c.example_html("Er haut heute ab.",u).count("</span>"),2)
        self.assertEqual(c.example_html("Er ist abgehauen.",u).count("</span>"),1)

class GrammarTags(unittest.TestCase):
    def test_senses(self):
        fields={"separable":["trennbar"],"reflexive":["nicht"]}
        u=dict(word="anmelden",kind="verb",fields=fields)
        self.assertEqual(c.grammar_tags(u),("可分动词",))
        fields.update(reflexive=["sich"],reflexive_case=["A"])
        self.assertEqual(c.grammar_tags(u),("可分动词","反身动词 · sich + Akk."))
    def test_conjunction(self):
        u=dict(word="als",kind="conj",prompt="作为")
        self.assertNotIn("从句引导词",c.grammar_tags(u))
        self.assertIn("从句引导词",c.grammar_tags(dict(u,prompt="当……时")))
        self.assertEqual(c.grammar_tags(dict(kind="adj",pos_label="形容词／副词")),("形容词","副词"))

class BackColourTest(unittest.TestCase):
    def test_same_gender_same_colour(self):
        for kind,article in [('noun','die'),('noun','der'),('noun','das'),('verb',''),('adj',''),('prep','')]:
            u=dict(kind=kind,fields={'article':[article]},colour_group=0)
            other=dict(u,colour_group=1)
            for dark in (False,True):
                self.assertNotEqual(c.group(u,dark),c.group(other,dark))
                self.assertEqual(c.group(u,dark,True),c.group(other,dark,True))
            if c.lexical(u):self.assertEqual(c.group(other,False,True),c.lexical(u))

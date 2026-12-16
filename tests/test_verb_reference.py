import unittest
from deutsch_studio.engine import question_fields,visible

def verb(word,forms):
    f={"lemma":[word],"separable":["trennbar"],"aux":["haben"]}
    f.update({"present_"+k:[v] for k,v in zip(("ich","du","er"),forms)})
    return dict(kind="verb",fields=f,base="test",sense="one")

class VerbReference(unittest.TestCase):
    def test_regular(self):
        for word,forms in [
            ("abhauen",("haue ab","haust ab","haut ab")),
            ("arbeiten",("arbeite","arbeitest","arbeitet")),
            ("heißen",("heiße","heißt","heißt")),
            ("anmelden",("melde mich an","meldest dich an","meldet sich an")),
            ("sammeln",("sammle","sammelst","sammelt"))]:
            u=verb(word,forms)
            self.assertEqual(question_fields(u),["lemma","aux"])
            self.assertEqual(visible(u,"sprint",{},"2026-12-14"),["lemma","aux"])
    def test_irregular(self):
        u=verb("abgeben",("gebe ab","gibst ab","gibt ab"))
        self.assertEqual(question_fields(u),["lemma","aux","present_du","present_er"])
        self.assertEqual(len(question_fields(verb("sein",("bin","bist","ist")))),5)

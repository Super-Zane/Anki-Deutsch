import unittest

from deutsch_studio.anki_adapter import native_grade
from deutsch_studio.engine import question_fields
from deutsch_studio.entry import split_pair
from deutsch_studio.fields import adapt
from test_fields import card, form


class HaltenTests(unittest.TestCase):
    def test_b1_scopes_the_fixed_preposition_and_direct_cases(self):
        source = card(
            "halten", "动词", "握住；保持；举行；停靠；认为",
            [
                form("verb_infinitive", "halten"),
                form("past", "hielt"),
                form("participle_2_aux", "haben gehalten"),
                form("verb_case", "A", policy="required_special"),
                {**form("fixed_pattern_1_preposition", "von+D"), "prompt": "搭配含义：认为……/对……有看法"},
                {**form("fixed_pattern_2_preposition", "für+A"), "prompt": "搭配含义：把……认为……"},
            ],
            [
                {"id": "sense_1", "canonicalAnswer": "握住；保持；举行"},
                {"id": "sense_2", "canonicalAnswer": "停靠、停车"},
                {"id": "sense_3", "canonicalAnswer": "认为、把……看作（für + A）"},
            ],
            key="B1:halten", Prepositions="halten für + A 认为",
        )
        hold, stop, consider, opinion = adapt(source)
        self.assertEqual(opinion["fields"]["prep"],["von"])
        self.assertEqual(opinion["fields"]["case"],["D"])
        self.assertNotIn("direct_case",question_fields(opinion))
        self.assertEqual(hold["fields"]["case"], ["A"])
        self.assertNotIn("case", question_fields(stop))
        self.assertNotIn("direct_case", question_fields(stop))
        for sense in (hold, stop):
            self.assertNotIn("prep", sense["fields"])
            self.assertNotIn("prep_case", sense["fields"])
        self.assertEqual(consider["fields"]["prep"], ["für"])
        self.assertEqual(consider["fields"]["case"], ["A"])
        self.assertEqual(consider["fields"]["direct_case"], ["A"])
        self.assertTrue({"prep", "case", "direct_case"}.issubset(question_fields(consider)))

        question = {
            "units": [consider],
            "keys": [(0, consider["sense"], "prep"), (1, consider["sense"], "case"),
                     (2, consider["sense"], "direct_case")],
        }
        prep, case = split_pair("für a")
        _, rating = native_grade(question, {"0": prep, "1": case, "2": "a"})
        self.assertEqual(rating, 3)
        _, rating = native_grade(question, {"0": prep, "1": case, "2": "d"})
        self.assertEqual(rating, 1)

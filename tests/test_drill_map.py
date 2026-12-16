import unittest

from deutsch_studio.drill_map import resolve


class DrillMapTests(unittest.TestCase):
    def test_noun_combination_targets_only_wrong_component(self):
        unit = {
            "kind": "noun",
            "fields": {"article": ["das"], "lemma": ["Thema"], "plural": ["die Themen"]},
        }
        self.assertEqual(resolve(unit, "单数（含冠词）（义项一）", "das Thema", "e Thema"), ["article"])
        self.assertEqual(resolve(unit, "单数(含冠词)", "das Thema", "s Tehma"), ["lemma"])
        self.assertEqual(resolve(unit, "用法 2 德语单数（含冠词）", "das Thema", "e Thema"), ["article"])
        self.assertEqual(resolve(unit, "单数（含冠词）", "das Thema"), ["article", "lemma"])
        self.assertEqual(resolve(unit, "单数（含冠词）", "der Thema", "e Thema"), [])
        self.assertEqual(resolve(unit, "复数（含冠词）", "die Themen", "Themaen"), ["plural"])
        self.assertEqual(resolve(unit, "复数", "die Themen", "Themen"), [])

    def test_irregular_perfect_can_target_auxiliary_or_participle(self):
        unit = {
            "kind": "verb",
            "fields": {"aux": ["haben"], "participle": ["abgehangen"], "perfect": ["haben abgehangen"]},
        }
        self.assertEqual(resolve(unit, "用法一 · 完成时 · 取决于", "haben abgehangen (von)", "s abgehangen"), ["aux"])
        self.assertEqual(resolve(unit, "助动词和第二分词", "haben abgehangen", "h abgehängt"), ["participle"])
        self.assertEqual(resolve(unit, "完成时", "haben abgehangen", "abgehangen"), ["aux"])
        self.assertEqual(resolve(unit, "完成时", "haben abgehangen", "h abgehangen"), [])
        self.assertEqual(resolve(unit, "完成时", "sein abgehangen", "h abgehangen"), [])
        optional = {**unit, "optional": ["participle"]}
        self.assertEqual(resolve(optional, "助动词 + 第二分词（按义项）", "haben abgehangen", "s"), ["aux"])

    def test_grammar_variants_preserve_required_pairs(self):
        unit = {
            "kind": "verb",
            "fields": {"prep_case": ["bei + D", "für + A"], "perfect": ["haben Formeins", "sein Formzwei"]},
        }
        self.assertEqual(resolve(unit, "固定搭配", "für A", "für d"), ["prep_case"])
        self.assertEqual(resolve(unit, "perfect", "h Formeins", "s Formeins"), ["perfect"])
        self.assertEqual(resolve(unit, "perfect", "h Formeins", "s Formzwei"), [])
        self.assertEqual(resolve(unit, "固定搭配", "bei A", "bei d"), [])

    def test_case_roles_do_not_conflate_prepositional_and_direct_objects(self):
        unit = {
            "kind": "verb",
            "fields": {"prep": ["von"], "case": ["D"], "direct_case": ["A"]},
        }
        self.assertEqual(resolve(unit, "固定介词和支配格", "von + D", "von A"), ["case"])
        self.assertEqual(resolve(unit, "固定介词和支配格", "von + D", "von"), ["case"])
        self.assertEqual(resolve(unit, "固定介词和支配格", "von + D", "mit Dat."), ["prep"])
        self.assertEqual(resolve(unit, "固定搭配 1 · 介词＋格", "von + D", "von A"), ["case"])
        self.assertEqual(resolve(unit, "宾语格", "A"), ["direct_case"])
        self.assertEqual(resolve(unit, "介词支配格", "+Dat."), ["case"])
        self.assertEqual(resolve(unit, "宾语格", "+Dat."), [])
        direct_only = {"kind": "verb", "fields": {"case": ["A"]}}
        self.assertEqual(resolve(direct_only, "宾语格", "A"), ["case"])
        self.assertEqual(resolve(direct_only, "介词支配格", "A"), [])
        self.assertEqual(resolve(direct_only, "用法 1 · 介词支配格", "A"), [])

    def test_exact_key_and_reference_required(self):
        unit = {
            "kind": "verb",
            "fields": {"preterite": ["hing ab"], "present_du": ["hängst ab"], "reflexive": ["nicht"]},
        }
        self.assertEqual(resolve(unit, "过去式（取决于）", "hing ab", "hängte ab"), ["preterite"])
        self.assertEqual(resolve(unit, "过去式（取下）", "hängte ab", "hing ab"), [])
        self.assertEqual(resolve(unit, "现在时 du", "hängst ab", "hangst ab"), ["present_du"])
        self.assertEqual(resolve(unit, "是否反身", "nicht（非反身，可留空）", "sich"), ["reflexive"])
        self.assertEqual(resolve(unit, "现在时", "hängst ab", "hangst ab"), [])
        self.assertEqual(resolve(unit, "释义判断", "正确", "错误"), [])

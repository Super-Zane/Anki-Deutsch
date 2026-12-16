import json
import unittest

from deutsch_studio.fields import adapt, grade


def card(word, kind, meaning, grammar_fields=(), senses=(), constructions=(), key="", **extra):
    grammar = {
        "fields": list(grammar_fields),
        "senses": list(senses),
        "constructions": list(constructions),
    }
    return {
        "Word": word, "Type": kind, "MeaningCN": meaning,
        "GrammarQuizData": json.dumps(grammar, ensure_ascii=False),
        "QuizData": json.dumps({"key": key}, ensure_ascii=False),
        **extra,
    }


def form(key, answer, *accepted, policy=""):
    return {"key": key, "answer": answer, "accepted": list(accepted), "blankPolicy": policy}


class AdaptTests(unittest.TestCase):
    def test_noun_article_plural_special_declension_and_example(self):
        source = card("der Name", "名词", "名字", [
            form("singular", "der Name"), form("plural", "die Namen"),
            form("genitive", "des Namens", "Namens", policy="required_special"),
            form("dative", "dem Namen", "Namen", policy="required_special"),
            form("accusative", "den Namen", "Namen", policy="required_special"),
            form("declension_class", "gemischt"),
        ], ExampleBilingual=(
            '<ol><li><div class="ex-de" data-speak="Wie ist Ihr Name?">Wie ist Ihr Name?</div>'
            '<div class="ex-cn">请问您叫什么名字？</div></li></ol>'
        ), Pronunciation="[sound:../bad.wav][sound:Name 01.ogg]")
        item, = adapt(source)
        self.assertEqual(item["word"], "der Name")
        self.assertEqual(item["fields"]["lemma"], ["Name"])
        self.assertEqual(item["fields"]["article"], ["der"])
        self.assertEqual(item["fields"]["plural"], ["die Namen"])
        self.assertEqual(item["fields"]["accusative"], ["den Namen", "Namen"])
        self.assertNotIn("genitive", item["optional"])
        self.assertEqual(item["example"], "Wie ist Ihr Name?")
        self.assertEqual(item["translation"], "请问您叫什么名字？")
        self.assertEqual(item["audio"], "Name 01.ogg")
        self.assertEqual(item["prompt"], "名字")

    def test_empty_source_and_sound_dont_create_fake_fields(self):
        item, = adapt(card("das Wissen", "名词", "知识", Pronunciation="[sound:https:%2f%2fexample.wav]"))
        self.assertNotIn("plural", item["fields"])
        self.assertEqual(item["audio"], "")
        self.assertEqual(adapt({}), [])

    def test_known_no_plural_is_distinct_from_missing(self):
        item, = adapt(card("das Wissen", "名词", "知识", [form("plural", "kein Plural", "kPl.")]))
        self.assertIn("plural", item["optional"])
        self.assertEqual(item["fields"]["plural"][0], "kein Plural")
        self.assertTrue(grade("plural", "", item["fields"]["plural"])["skipped"])
        self.assertTrue(grade("plural", "k. Pl.", item["fields"]["plural"])["correct"])
        self.assertEqual(grade("plural", "", ["die Bände"])["error"], "missing")
        self.assertEqual(grade("plural", "", [])["error"], "unavailable")

    def test_homographs_stay_linked_to_correct_gender_and_plural(self):
        source = card("das Band / der Band / die Band", "名词", "带子；卷；乐队", [
            form("singular_1", "das Band"), form("plural_1", "die Bänder"),
            form("singular_2", "der Band"), form("plural_2", "die Bände"),
            form("singular_3", "die Band"), form("plural_3", "die Bands"),
        ], [
            {"id": "sense_1", "canonicalAnswer": "带子"},
            {"id": "sense_2", "canonicalAnswer": "卷"},
            {"id": "sense_3", "canonicalAnswer": "乐队"},
        ])
        result = adapt(source)
        self.assertEqual([x["fields"]["article"] for x in result], [["das"], ["der"], ["die"]])
        self.assertEqual([x["fields"]["plural"] for x in result], [["die Bänder"], ["die Bände"], ["die Bands"]])
        self.assertTrue(all(x["fields"]["lemma"] == ["Band"] for x in result))

    def test_older_abhaengen_json_follows_runtime_senses_and_shared_tenses(self):
        source = card("ab/hängen", "动词", "取决于；取下；甩掉、闲逛", [
            form("verb_infinitive", "abhängen"), form("past", "hing ab"),
            form("participle_2_aux", "haben abgehangen (von)"),
            form("fixed_pattern_1_preposition", "von + D"),
            form("sense_meaning_3", "甩掉；闲逛"),
        ], [
            {"id": "sense_1", "canonicalAnswer": "取决于（von + D）"},
            {"id": "sense_2", "canonicalAnswer": "取下"},
            {"id": "sense_3", "canonicalAnswer": "甩掉、闲逛"},
        ], key="B1:abhängen")
        result = adapt(source)
        self.assertEqual([x["sense"] for x in result], [f"sense_{n}" for n in range(1, 5)])
        self.assertEqual([x["fields"]["preterite"][0] for x in result], ["hing ab", "hängte ab", "hängte ab", "hing ab"])
        self.assertEqual([x["fields"]["participle"][0] for x in result], [
            "abgehangen", "abgehängt", "abgehängt", "abgehangen",
        ])
        self.assertEqual(result[0]["prompt"], "取决于")
        self.assertEqual(result[0]["fields"]["prep"], ["von"])
        self.assertNotIn("prep", result[2]["fields"])
        self.assertNotIn("闲逛", result[2]["fields"]["meaning"])
        self.assertEqual(result[2]["shared"]["perfect"], "sense_2")
        self.assertEqual(result[3]["shared"]["perfect"], "sense_1")

    def test_motion_and_transitive_use_keep_auxiliary_bound_to_sense(self):
        result = adapt(card("fahren", "动词", "开车；乘车", [
            form("verb_infinitive", "fahren"), form("participle_2_aux", "sein / haben gefahren"),
        ], [{"canonicalAnswer": "行驶；乘车去"}, {"canonicalAnswer": "驾驶某辆车"}], key="B1:fahren"))
        self.assertEqual([x["fields"]["aux"] for x in result], [["sein"], ["haben"]])
        self.assertEqual(result[1]["shared"]["participle"], "sense_1")
        self.assertNotIn("perfect", result[1]["shared"])

    def test_construction_scopes_and_case_pairs(self):
        result = adapt(card("ankommen", "动词", "到达；取决于", [
            form("verb_infinitive", "ankommen"),
            form("verb_case_use_1", "kein Kasus", policy="optional_default"),
            form("verb_case_use_2", "kein Kasus", policy="optional_default"),
        ], [{"canonicalAnswer": "到达"}, {"canonicalAnswer": "取决于"}], [
            {"id": "construction_2", "senseId": "sense_2", "pattern": "es kommt auf + A an"},
        ]))
        self.assertNotIn("prep", result[0]["fields"])
        self.assertEqual(result[1]["fields"]["case"], ["A"])
        self.assertEqual(result[1]["fields"]["direct_case"], ["kein Kasus"])
        item, = adapt(card("arbeiten", "动词", "工作", [
            form("fixed_pattern_1_preposition", "bei + D / für + A"),
        ]))
        self.assertEqual(item["fields"]["prep_case"], ["bei + D", "für + A"])
        self.assertNotIn("prep", item["fields"])
        self.assertTrue(grade("prep_case", "für Akk.", item["fields"]["prep_case"])["correct"])
        self.assertFalse(grade("prep_case", "für D", item["fields"]["prep_case"])["correct"])

    def test_regular_forms_remain_available_and_optional(self):
        item, = adapt(card("lernen", "动词", "学习", [
            form("past", "lernte", policy="optional_regular_form"),
            form("participle_2_aux", "haben gelernt", "haben", policy="required_auxiliary"),
        ]))
        self.assertEqual(item["fields"]["preterite"], ["lernte"])
        self.assertEqual(item["fields"]["participle"], ["gelernt"])
        self.assertIn("preterite", item["optional"])
        self.assertIn("participle", item["optional"])
        self.assertNotIn("aux", item["optional"])
        self.assertFalse(grade("perfect", "haben", item["fields"]["perfect"])["correct"])

    def test_auxiliary_and_participle_cannot_cross_in_coupled_alternatives(self):
        item, = adapt(card("Beispiel", "动词", "示例", [
            form("participle_2_aux", "haben Formeins", "sein Formzwei"),
        ]))
        self.assertEqual(item["fields"]["perfect"], ["haben Formeins", "sein Formzwei"])
        self.assertNotIn("aux", item["fields"])
        self.assertNotIn("participle", item["fields"])
        self.assertFalse(grade("perfect", "haben Formzwei", item["fields"]["perfect"])["correct"])

    def test_retirement_phrase_uses_the_right_infinitive_and_present_form(self):
        source = card("in Rente gehen/sein (D)", "动词", "退休／已退休", [
            form("verb_infinitive", "in Rente gehen/sein"),
            form("present_ich", "gehe in Rente / bin in Rente"),
        ], key="B1:in Rente gehen/sein")
        source["GrammarQuizData"] = json.dumps({
            **json.loads(source["GrammarQuizData"]),
            "lexicalEntries": [{"lemma": "in Rente gehen", "partOfSpeech": "动词"}],
        })
        result = adapt(source)
        self.assertEqual([x["fields"]["lemma"] for x in result], [["in Rente gehen"], ["in Rente sein"]])
        self.assertEqual([x["fields"]["present_ich"] for x in result], [["gehe in Rente"], ["bin in Rente"]])


class GradeTests(unittest.TestCase):
    def test_unambiguous_legitimate_alternatives(self):
        self.assertTrue(grade("aux", "H", ["haben"])["correct"])
        self.assertTrue(grade("case", "+Dat.", ["D"])["correct"])
        self.assertTrue(grade("case", "A + D", ["D+A"])["correct"])
        self.assertTrue(grade("reflexive", "j", ["sich"])["correct"])
        self.assertTrue(grade("declension_class", "g", ["gemischt"])["correct"])
        self.assertFalse(grade("case", "P", ["A"])["correct"])

    def test_spelling_and_character_feedback(self):
        self.assertTrue(grade("plural", "die Ha\u0308user", ["die Häuser"])["correct"])
        self.assertEqual(grade("lemma", "haus", ["Haus"])["error"], "capitalization")
        self.assertEqual(grade("plural", "die Hauser", ["die Häuser"])["error"], "umlaut")
        self.assertEqual(grade("lemma", "Strasse", ["Straße"])["error"], "eszett")
        result = grade("lemma", "Strasse", ["Straße", "Strasse"])
        self.assertEqual(result["region"], "瑞士标准德语")
        self.assertFalse(grade("lemma", "ein Paar", ["ein paar"])["correct"])
        result = grade("perfect", "h gelasst", ["haben gelassen"])
        self.assertEqual(result["error"], "participle")
        self.assertEqual(result["diff"][0]["given"], "t")
        self.assertEqual(result["diff"][0]["expected"], "en")
        self.assertEqual(grade("perfect", "s gelassen", ["haben gelassen"])["error"], "auxiliary")
        self.assertTrue(grade("perfect", "h gelassen", ["haben gelassen"])["correct"])
        self.assertFalse(grade("cloze", "s gegangen", ["ist gegangen"])["correct"])

    def test_case_scope_is_not_polluted_by_finite_verb_or_regions(self):
        self.assertEqual(grade("case", "N", ["kein Kasus"])["error"], "case")
        self.assertEqual(grade("case", "A / D", ["D+A"])["error"], "case")
        self.assertEqual(grade("perfect", "s gesessen", ["haben gesessen", "sein gesessen"])["region"],
                         "德国南部、奥地利、瑞士")


if __name__ == "__main__":
    unittest.main()

import unittest

from deutsch_studio.fields import grade
from deutsch_studio.timing import grade_detail, samples


class DetailSamplesTests(unittest.TestCase):
    def test_studio_uses_confirmed_typed_fields_and_original_round_duration(self):
        plural = {**grade("plural", "die Grunde", ["die Gründe"]), "given": "die Grunde"}
        blank = {**grade("lemma", "", ["Grund"]), "given": ""}
        result = dict(valid=True, graded={"0": plural, "1": blank})
        state, detail = grade_detail(result, {"0": "plural", "1": "lemma"})
        self.assertEqual(state, "answered")
        self.assertEqual(detail["errors"], {"plural": 1, "lemma": 1})
        self.assertEqual(samples(detail, 4567), [
            dict(field="复数（含冠词）", given="die Grunde", expected="die Gründe",
                 reason="变音符号", ms=4567),
        ])
        for flags in (dict(valid=False), dict(skipped=True)):
            _, detail = grade_detail({**result, **flags}, {"0": "plural", "1": "lemma"})
            self.assertEqual(samples(detail, 4567), [])
            self.assertEqual(detail["errors"], {"plural": 1, "lemma": 1})

    def test_legacy_reviewer_rows_are_sanitized_without_mutating_local_data(self):
        valid = dict(key="article", field="冠词", given="das  Arbeit",
                     expected="die Arbeit", reason="阴性冠词")
        rows = [valid, valid, {**valid, "given": "someone@example.org"},
                {**valid, "expected": "https://example.org"},
                {**valid, "field": "x"*241}, {**valid, "reason": "\u202e"},
                {**valid, "given": "未填写"}, {**valid, "given": "die Arbeit"}, None]
        self.assertEqual(samples({"corrections": rows}, 1250), [
            dict(field="冠词", given="das Arbeit", expected="die Arbeit",
                 reason="阴性冠词", ms=1250),
        ])
        self.assertEqual(valid["given"], "das  Arbeit")
        self.assertEqual(samples({"corrections": rows}, True), [])
        self.assertEqual(samples({}, 1250), [])

    def test_local_studio_report_also_excludes_private_values(self):
        wrong = dict(correct=False, expected="die Arbeit", error="article",
                     given="person@example.org")
        _, detail = grade_detail(dict(valid=True, graded={"article": wrong}))
        self.assertEqual(detail["errors"], {"article": 1})
        self.assertNotIn("corrections", detail)

import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from deutsch_studio.output_tasks import STRUCTURES, make_generation, make_grade, validate_exercise, verdict
from deutsch_studio.provider import Provider


VERB = {
    "id": "anki:raw-local-guid/main",
    "word": "abhängen",
    "kind": "verb",
    "fields": {
        "lemma": ["abhängen"], "meaning": ["取决于"], "separable": ["trennbar"],
        "present_er": ["er hängt ab"], "preterite": ["hing ab"],
        "perfect": ["haben abgehangen"], "prep_case": ["von + D"],
    },
    "source": "https://example.invalid/private",
    "nid": 1234567890123,
    "example": "Unrelated source sentence which must not be sent.",
}
NOUN = {
    "id": "noun",
    "kind": "noun",
    "fields": {"lemma": ["Unfall"], "meaning": ["事故"], "plural": ["die Unfälle"], "genitive": ["des Unfalls"]},
}
VOCAB = {
    "id": "reflexive",
    "kind": "verb",
    "fields": {"lemma": ["sich freuen"], "meaning": ["感到高兴"], "present_ich": ["ich freue mich"]},
}
ADJECTIVE = {
    "id": "adjective",
    "kind": "adj",
    "fields": {"lemma": ["günstig"], "meaning": ["划算的"], "comparative": ["günstiger"]},
}
PROMPT = "你和朋友讨论周末的徒步计划。请说明天气不好，但出发还是取决于路线是否安全。"
REFERENCE = "Obwohl das Wetter schlecht ist, hängt unsere Entscheidung von der Strecke ab."


def generated(request, prompt=PROMPT, reference=REFERENCE, **kwargs):
    return {
        "knowledge_id": request["knowledge_id"],
        "exercises": [{"kind": "production", "prompt": prompt, "reference": reference,
                       "target": request["target"], **kwargs}],
    }


def grade_result(exercise, **kwargs):
    return {
        "knowledge_id": exercise["knowledge_id"],
        "fields": {"text": "correct"},
        "semantic_correct": True, "grammar_correct": True, "target_met": True,
        "errors": [], "correction": "", "alternatives": [], "needs_practice": False,
        "explanation": "意思明确并使用了指定结构。",
        "uncertainty": {"uncertain": False, "reason": ""},
        "next_step": "在另一个生活场景里试一次。",
        **kwargs,
    }


class _Response(io.BytesIO):
    def getcode(self):
        return 200


def _wire(result):
    return _Response(json.dumps({"choices": [{
        "finish_reason": "stop",
        "message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)},
    }]}).encode())


class OutputTasksTests(unittest.TestCase):
    def exercise(self, unit=VERB, structure="obwohl", prompt=PROMPT, reference=REFERENCE):
        request = make_generation(unit, structure, 1)
        return validate_exercise(unit, structure, request, generated(request, prompt, reference))

    def test_generation_is_single_b1_task_with_nonce_and_minimum_context(self):
        first = make_generation(VERB, "obwohl", 1)
        self.assertEqual(first, make_generation(VERB, "obwohl", 1))
        self.assertNotEqual(first["knowledge_id"], make_generation(VERB, "obwohl", 2)["knowledge_id"])
        self.assertNotEqual(first["knowledge_id"], make_generation(VERB, "weil", 1)["knowledge_id"])
        self.assertEqual((first["count"], first["level"]), (1, "B1"))
        self.assertIn("abhängen", first["target"])
        self.assertIn("取决于", first["target"])
        self.assertIn("obwohl", first["target"])
        self.assertEqual(json.loads(first["source"])["exercise_kind"], "production")
        serialized = json.dumps(first)
        for private in ("raw-local-guid", "example.invalid", "1234567890123", "Unrelated source"):
            self.assertNotIn(private, serialized)
        for key in ("dass", "um_zu", "sowohl_als_auch", "weder_noch", "konjunktiv_ii", "vorschlag", "kompromiss"):
            self.assertIn(key, STRUCTURES)

    def test_accepts_attested_surface_forms_and_structures(self):
        cases = (
            (VERB, "obwohl", REFERENCE),
            (VERB, "obwohl", "Obwohl es spät war, hing die Entscheidung vom Wetter ab."),
            (VERB, "weil", "Ich warte, weil alles vom Wetter abhängt."),
            (VERB, "zu_infinitiv", "Es ist riskant, so stark von einer Person abzuhängen."),
            (NOUN, "weil", "Wir mussten warten, weil sich zwei Unfälle ereignet hatten."),
            (NOUN, "obwohl", "Obwohl die Straße frei war, warnte uns die Polizei vor weiteren Unfällen."),
            (NOUN, "relativsatz", "Der Unfall, den wir gesehen haben, war zum Glück nicht schlimm."),
            (VOCAB, "obwohl", "Obwohl die Wohnung klein ist, freue ich mich auf den Besuch."),
            (ADJECTIVE, "sowohl_als_auch", "Wir suchen sowohl eine günstige Unterkunft als auch eine gute Verbindung."),
            (NOUN, "weder_noch", "Zum Glück gab es weder einen Unfall noch eine Verspätung."),
            (NOUN, "je_desto", "Je früher wir einen Unfall melden, umso schneller kommt Hilfe."),
            (NOUN, "konjunktiv_ii", "Ich würde den Unfall sofort der Polizei melden."),
            (NOUN, "vorschlag", "Wir könnten den Unfall erst melden und dann einen Arzt rufen."),
        )
        for unit, structure, reference in cases:
            with self.subTest(reference=reference):
                exercise = self.exercise(unit, structure, prompt="向朋友解释日常生活中遇到的一件事。", reference=reference)
                self.assertEqual(set(exercise), {"prompt", "reference", "target", "knowledge_id"})
                self.assertEqual(exercise["reference"], reference)

    def test_rejects_wrong_target_wrong_structure_and_leaking_prompt(self):
        request = make_generation(VERB, "obwohl", "run-1")
        cases = (
            generated(request, prompt="这次出差是否按计划进行取决于工作会议，天气虽然恶劣也要按时赶到。"),
            generated(request, reference="Obwohl es regnet, entscheidet das Team gemeinsam."),
            generated(request, reference="Wir kommen. Die Entscheidung hängt vom Wetter ab."),
            generated(request, reference="Das Wort „obwohl“ hängt von der Grammatik ab."),
            generated(request, prompt=PROMPT + " Bitte: abhängen"),
            generated(request, prompt=PROMPT + " Obwohl das Wetter"),
            generated(request, prompt="请翻译成德语：" + PROMPT),
            generated(request, prompt="你" * 241),
            generated(request, prompt=PROMPT + " 请回信 person@example.com。"),
            generated(request, target="任意表达"),
            generated(request, kind="translation"),
            dict(generated(request), knowledge_id="a" * 64),
        )
        for response in cases:
            with self.subTest(response=response):
                with self.assertRaisesRegex(ValueError, "练习|题"):
                    validate_exercise(VERB, "obwohl", request, response)
        zu_request = make_generation(VERB, "zu_infinitiv", "run-1")
        with self.assertRaises(ValueError):
            validate_exercise(VERB, "zu_infinitiv", zu_request, generated(
                zu_request, reference="Der Ausgang hängt davon ab, ob du zu den Bergen fährst.",
            ))
        paired_request = make_generation(NOUN, "weder_noch", "run-1")
        with self.assertRaises(ValueError):
            validate_exercise(NOUN, "weder_noch", paired_request, generated(
                paired_request, reference="Es gab weder noch einen Unfall.",
            ))

    def test_rejects_bad_inputs_without_echoing_secrets(self):
        bad = copy.deepcopy(VERB)
        bad["fields"]["meaning"] = ["取决于 password: secret-value"]
        with self.assertRaisesRegex(ValueError, "^练习数据缺失或含有不适合发送的内容。$"):
            make_generation(bad, "obwohl", "run-1")
        for nonce in (True, -1, "one two", "x" * 65):
            with self.subTest(nonce=nonce):
                with self.assertRaises(ValueError):
                    make_generation(VERB, "obwohl", nonce)
        with self.assertRaises(ValueError):
            make_generation(VERB, "unknown", 1)
        exercise = self.exercise()
        with self.assertRaises(ValueError):
            make_grade(exercise, "Meine Nummer ist +49 177 34567890.")

    def test_make_grade_and_valid_alternative(self):
        exercise = self.exercise()
        answer = "  Obgleich es regnet, hängt alles vom Wetter ab.  "
        grade = make_grade(exercise, answer)
        self.assertEqual(grade["answer"], answer)
        self.assertEqual(grade["fields"], {"text": answer})
        self.assertEqual(grade["target"], exercise["target"])
        self.assertEqual(grade["reference"], "")
        self.assertNotIn(exercise["reference"], json.dumps(grade,ensure_ascii=False))
        alternative = "Es hängt vom Wetter ab, obwohl uns beides recht wäre."
        grade = grade_result(exercise, alternatives=[alternative, alternative, "Alles wird gut."])
        response = verdict(VERB, "obwohl", exercise, REFERENCE, grade)
        self.assertEqual(
            (response["passed"], response["semantic"], response["grammar"], response["target"]),
            (True, True, True, True),
        )
        self.assertEqual(response["alternatives"], [alternative])

    def test_provider_contract_end_to_end_with_mock_transport(self):
        request = make_generation(VERB, "obwohl", "mock-session")
        exercise = self.exercise()
        exercise["knowledge_id"] = request["knowledge_id"]
        transport = Mock(side_effect=[_wire(generated(request)), _wire(grade_result(exercise))])
        with tempfile.TemporaryDirectory() as directory:
            provider = Provider(
                Path(directory), {"enabled": True, "free_confirmed": True}, "mock-output-tests-key",
                opener=transport,
            )
            generation = provider.generate(request)
            self.assertEqual(generation["status"], "ok")
            exercise = validate_exercise(VERB, "obwohl", request, generation["result"])
            graded = provider.grade(make_grade(exercise, REFERENCE))
            self.assertEqual(graded["status"], "ok")
            self.assertTrue(verdict(VERB, "obwohl", exercise, REFERENCE, graded["result"])["passed"])
            self.assertEqual(transport.call_count, 2)
            payload=json.loads(transport.call_args.args[0].data)
            self.assertEqual(json.loads(payload["messages"][1]["content"])["reference"],"")

    def test_rejects_both_observed_gaps_between_reference_and_situation(self):
        unit=dict(kind="noun",word="der Zug",fields=dict(lemma=["Zug"],meaning=["火车"]))
        req=make_generation(unit,"obwohl",0)
        for f in ("output_api","output_api_retest"):
            earlier=json.loads((Path(__file__).resolve().parent/"fixtures"/(f+".json")).read_text())["generation"]
            with self.subTest(sample=f), self.assertRaises(ValueError):
                validate_exercise(unit,"obwohl",req,generated(req,earlier["prompt"],earlier["reference"]))
        ref="Obwohl das Wetter schlecht war, kam ich mit dem Zug pünktlich zur Arbeit."
        self.exercise(unit,"obwohl","你是如何在坏天气中坐火车准时到达的？",ref)
        with self.assertRaises(ValueError):
            self.exercise(unit,"obwohl","你是如何在坏天气中坐火车准时到达的？",ref.replace("pünktlich ",""))

    def test_target_failure_is_separate_from_semantics_and_grammar(self):
        exercise = self.exercise()
        answer = "Das Wetter ist schlecht. Trotzdem hängt die Entscheidung von der Strecke ab."
        response = verdict(VERB, "obwohl", exercise, answer, grade_result(exercise))
        self.assertEqual(
            (response["passed"], response["semantic"], response["grammar"], response["target"]),
            (False, True, True, False),
        )
        response = verdict(
            VERB, "obwohl", exercise, "Obwohl es regnet, habe ich das Bild abgehängt.",
            grade_result(exercise, target_met=False),
        )
        self.assertEqual((response["passed"], response["target"]), (False, False))
        no_comma = REFERENCE.replace(",", "")
        response = verdict(
            VERB, "obwohl", exercise, no_comma,
            grade_result(exercise, grammar_correct=False, fields={"text": "partial"}, correction=REFERENCE),
        )
        self.assertEqual((response["passed"], response["grammar"], response["target"]), (False, False, True))
        self.assertEqual(response["correction"], REFERENCE)

    def test_unverified_word_and_model_conflicts_wait_for_review(self):
        exercise = self.exercise()
        answer = "Obwohl es regnet, fährt der Bus nach Hause."
        result = grade_result(exercise)
        self.assertIsNone(verdict(VERB, "obwohl", exercise, answer, result)["passed"])
        invented = grade_result(exercise, errors=[{"field": "text", "original": "er singen"}])
        self.assertIsNone(verdict(VERB, "obwohl", exercise, REFERENCE, invented)["passed"])
        uncertainty = grade_result(exercise, uncertainty={"uncertain": True, "reason": "上下文不足"})
        self.assertIsNone(verdict(VERB, "obwohl", exercise, REFERENCE, uncertainty)["passed"])
        contradiction = grade_result(exercise, fields={"text": "incorrect"})
        self.assertIsNone(verdict(VERB, "obwohl", exercise, REFERENCE, contradiction)["passed"])
        alien = grade_result(exercise, knowledge_id="0" * 64)
        self.assertIsNone(verdict(VERB, "obwohl", exercise, REFERENCE, alien)["passed"])
        exact_reference_denied = grade_result(exercise, semantic_correct=False)
        self.assertIsNone(verdict(VERB, "obwohl", exercise, REFERENCE, exact_reference_denied)["passed"])
        with self.assertRaises(ValueError):
            verdict(NOUN, "obwohl", exercise, REFERENCE, result)


if __name__ == "__main__":
    unittest.main()

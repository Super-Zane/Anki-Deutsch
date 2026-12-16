"""Isolated B1 output exercises. This module builds and checks requests only."""

from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata


_SUBORDINATE = {
    "weil": "原因从句 · weil",
    "obwohl": "让步从句 · obwohl",
    "dass": "内容从句 · dass",
    "wenn": "条件或反复时间从句 · wenn",
    "als": "过去一次的时间从句 · als",
    "damit": "目的从句 · damit",
    "ob": "间接一般疑问句 · ob",
    "bevor": "时间从句 · bevor",
    "nachdem": "时间从句 · nachdem",
    "waehrend": "时间从句 · während",
    "sobald": "时间从句 · sobald",
    "sodass": "结果从句 · sodass",
}
_PAIRS = {
    "sowohl_als_auch": ("并列 · sowohl … als auch", "sowohl", ("als auch",)),
    "nicht_nur_sondern_auch": ("递进 · nicht nur … sondern auch", "nicht nur", ("sondern auch",)),
    "weder_noch": ("双重否定 · weder … noch", "weder", ("noch",)),
    "entweder_oder": ("二选一 · entweder … oder", "entweder", ("oder",)),
    "einerseits_andererseits": ("对比 · einerseits … andererseits", "einerseits", ("andererseits",)),
    "zwar_aber": ("承认与转折 · zwar … aber", "zwar", ("aber",)),
    "je_desto": ("程度关系 · je … desto / umso", "je", ("desto", "umso")),
}
STRUCTURES = {
    **_SUBORDINATE,
    "relativsatz": "关系从句 · der / die / das / denen",
    "zu_infinitiv": "不定式结构 · zu + Infinitiv",
    "um_zu": "目的不定式 · um … zu",
    "ohne_zu": "否定伴随 · ohne … zu",
    **{key: value[0] for key, value in _PAIRS.items()},
    "konjunktiv_ii": "第二虚拟式 · würde / hätte / wäre / könnte",
    "vorschlag": "委婉建议 · könnten / wie wäre es / vorschlagen",
    "kompromiss": "协商折中 · Kompromiss / sich einigen / einverstanden",
}

_HAN = re.compile(r"[\u3400-\u9fff]")
_WORD = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_MARKUP = re.compile(r"<[/!a-zA-Z]|\x60\x60\x60")
_PRIVATE = re.compile(
    r"https?://|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    r"|\b(?:gsk_|ntn_|secret_|sk-|ghp_|xox[baprs]-)[a-z0-9_-]{12,}"
    r"|(?:密码|令牌|password|bearer|api[_ -]?key)\s*[:=： ]\s*\S+"
    r"|(?<![\w\d])\+?\d(?:[\s().-]*\d){9,}(?!\d)",
    re.IGNORECASE,
)
_ID = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
_ARTICLES = frozenset(("der", "die", "das", "dem", "den", "des", "ein", "eine", "einem", "einer", "eines", "einen"))
_SUBJECTS = frozenset(("ich", "du", "er", "sie", "es", "wir", "ihr", "sich"))
_AFTER_ZU = _ARTICLES | frozenset(("allen", "beiden", "denen", "diesen", "einigen", "ihnen", "vielen", "wenigen"))
_PREFIXES = tuple(sorted({
    "auseinander", "zusammen", "zurück", "heraus", "herein", "hinauf", "hinaus", "hinunter",
    "vorbei", "weiter", "wieder", "statt", "teil", "fest", "fern", "fort", "frei", "heim",
    "her", "hin", "auf", "aus", "bei", "ein", "los", "mit", "nach", "vor", "weg", "ab", "an", "um", "zu",
}, key=lambda value: (-len(value), value)))
_FORM_FIELDS = (
    "lemma", "plural", "genitive", "dative", "accusative", "comparative", "superlative",
    "present_ich", "present_du", "present_er", "present_wir", "present_ihr", "present_sie",
    "preterite", "participle", "perfect",
)
_CONTEXTS = (
    "安排学习或课程", "与朋友协商周末计划", "处理日常出行问题", "讨论工作或实习安排",
    "在店铺、图书馆或社区联系他人", "解释一次日常选择和原因",
)
_BAD_INPUT = "练习数据缺失或含有不适合发送的内容。"
_BAD_EXERCISE = "这道题的题干、词汇或结构未通过校验。"
_PENDING = "这次造句需要复核，暂不判为通过。"


def _plain(value, limit, *, required=True):
    if (
        not isinstance(value, str) or len(value) > limit or (required and not value.strip())
        or _CONTROL.search(value) or _MARKUP.search(value) or _PRIVATE.search(value)
    ):
        raise ValueError(_BAD_INPUT)
    return value


def _words(text):
    return tuple(word.casefold() for word in _WORD.findall(unicodedata.normalize("NFC", text)))


def _positions(words, phrase):
    size = len(phrase)
    return (index for index in range(len(words) - size + 1) if words[index:index + size] == phrase)


def _contains(words, phrase):
    return next(_positions(words, phrase), None) is not None


def _options(fields, key):
    values = fields.get(key, ())
    if not isinstance(values, (tuple, list)) or len(values) > 24:
        raise ValueError(_BAD_INPUT)
    return [_plain(value, 180).strip() for value in values]


def _bare(words, kind, key):
    if not words:
        return words
    if kind == "noun" and words[0] in _ARTICLES:
        return words[1:]
    if key == "perfect" and words[0] in ("haben", "sein", "hat", "ist"):
        return words[1:]
    if kind == "verb" and words[0] in _SUBJECTS:
        return words[1:]
    return words


def _stem_forms(infinitive):
    if infinitive.endswith("en"):
        stem = infinitive[:-2]
    elif infinitive.endswith(("eln", "ern")):
        stem = infinitive[:-1]
    else:
        return set()
    if len(stem) < 2:
        return set()
    connecting_e = bool(re.search(r"(?:[dt]|[bcdfgkpstvwxz][mn])$", stem))
    second = "est" if connecting_e else "t" if stem.endswith(("s", "x", "z")) else "st"
    plural = "et" if connecting_e else "t"
    return {infinitive, stem + "e", stem + second, stem + plural}


@dataclass(frozen=True)
class _Lexeme:
    label: str
    meaning: str
    forms: frozenset
    split: frozenset

    def occurs(self, text):
        words = _words(text)
        if any(_contains(words, phrase) for phrase in self.forms):
            return True
        for clause in re.split(r"[,;.!?\n]+", text):
            tokens = _words(clause)
            if any(
                stem in tokens and prefix in tokens[tokens.index(stem) + 1:]
                for stem, prefix in self.split
            ):
                return True
        return False


def _lexeme(unit):
    if not isinstance(unit, dict) or not isinstance(unit.get("fields"), dict):
        raise ValueError(_BAD_INPUT)
    fields = unit["fields"]
    lemmas = _options(fields, "lemma")
    meanings = _options(fields, "meaning")
    if not lemmas or not meanings or not _HAN.search(meanings[0]):
        raise ValueError(_BAD_INPUT)
    label = lemmas[0]
    if _HAN.search(label) or not _words(label):
        raise ValueError(_BAD_INPUT)
    kind = unit.get("kind")
    if kind not in ("noun", "verb", "adj"):
        first = _words(label)[0]
        if fields.get("article") or first in _ARTICLES:
            kind = "noun"
        elif first == "sich" or any(fields.get(key) for key in ("separable", "preterite", "participle", "present_er")):
            kind = "verb"
        elif fields.get("comparative") or fields.get("superlative"):
            kind = "adj"
    forms = set()
    split = set()
    for key in _FORM_FIELDS:
        for value in _options(fields, key):
            tokens = _bare(_words(value), kind, key)
            if not tokens or _HAN.search(value) or tokens in {("kein", "plural"), ("nur", "plural"), ("fehlend",)}:
                continue
            forms.add(tokens)
            if kind == "noun" and key == "plural" and not tokens[-1].endswith(("n", "s")):
                forms.add((*tokens[:-1], tokens[-1] + "n"))
    if kind == "adj":
        for form in tuple(forms):
            if len(form) == 1:
                root = form[0].removesuffix("e") if form[0].endswith("e") else form[0]
                forms.update((root + ending,) for ending in ("e", "en", "em", "er", "es"))
            elif len(form) == 2 and form[0] == "am" and form[1].endswith("en"):
                root = form[1][:-2]
                forms.update((root + ending,) for ending in ("e", "en", "em", "er", "es"))
    if kind == "verb":
        separation = [value.casefold() for value in _options(fields, "separable")]
        allow_guess = any(value in ("trennbar", "可分", "j", "ja", "是") for value in separation)
        for lemma in lemmas:
            tokens = _bare(_words(lemma), kind, "lemma")
            if len(tokens) != 1:
                continue
            infinitive = tokens[0]
            prefix = next((
                value for value in _PREFIXES
                if infinitive.startswith(value) and len(infinitive) > len(value) + 2
                and (allow_guess or any(
                    (len(form) > 1 and form[-1] == value) or form[0].startswith(value + "ge")
                    for form in forms
                ))
            ), "")
            base = infinitive.removeprefix(prefix)
            generated = _stem_forms(base)
            if prefix:
                forms.add((prefix + "zu" + base,))
                split.update((stem, prefix) for stem in generated)
                for form in tuple(forms):
                    if len(form) == 2 and form[-1] == prefix:
                        split.add(form)
                        forms.add((prefix + form[0],))
                        forms.discard(form)
                forms.update((prefix + stem,) for stem in generated)
            else:
                forms.update((stem,) for stem in generated)
    forms = {form for form in forms if all(not _HAN.search(word) for word in form)}
    if not forms:
        raise ValueError(_BAD_INPUT)
    return _Lexeme(label, meanings[0], frozenset(forms), frozenset(split))


def _has_zu(text):
    tokens = _WORD.findall(unicodedata.normalize("NFC", text))

    def infinitive(word):
        return word in ("tun", "sein") or (len(word) >= 4 and word.endswith(("en", "ern", "eln")))

    for left, right in zip(tokens, tokens[1:]):
        if left.casefold() == "zu" and right.islower() and right not in _AFTER_ZU and infinitive(right):
            return True
    for token in tokens:
        for prefix in _PREFIXES:
            head = prefix + "zu"
            if token.lower().startswith(head) and infinitive(token[len(head):]):
                return True
    return False


def _has_structure(text, structure):
    # Quoting a connector by itself does not use the structure.
    text = re.sub(r'[„“"«»‘’][^\W\d_]+[„“"«»‘’]', "", text)
    clauses = [clause.strip() for clause in re.split(r"[,;.!?\n]+", text) if clause.strip()]
    words = _words(text)
    if structure in _SUBORDINATE:
        marker = {"waehrend": "während"}.get(structure, structure)
        for clause in clauses:
            tokens = _words(clause)
            if len(tokens) >= 3 and tokens[0] == marker:
                return len(clauses) >= 2
            if len(tokens) >= 4 and tokens[0] in ("auch", "nur", "gerade", "und", "aber", "doch") and tokens[1] == marker:
                return len(clauses) >= 2
        return False
    if structure in _PAIRS:
        _, first, seconds = _PAIRS[structure]
        left = _words(first)
        for index in _positions(words, left):
            rest = words[index + len(left):]
            for second in seconds:
                right = _words(second)
                if any(0 < stop < len(rest) - len(right) for stop in _positions(rest, right)):
                    return True
        return False
    if structure == "relativsatz":
        return any(
            re.match(r"(?i)(?:(?:mit|für|an|bei|in|auf|von)\s+)?(?:der|die|das|den|dem|denen|dessen|deren|welcher|welche|welches)\b", clause)
            and len(_words(clause)) >= 3
            for clause in clauses[1:]
        )
    if structure == "zu_infinitiv":
        return _has_zu(text)
    if structure in ("um_zu", "ohne_zu"):
        marker = structure.split("_")[0]
        return len(clauses) >= 2 and any(
            _words(clause)[:1] == (marker,) and _has_zu(clause) for clause in clauses
        )
    if structure == "konjunktiv_ii":
        return any(word in {
            "wäre", "wärest", "wärst", "wären", "wärt", "hätte", "hättest", "hätten", "hättet",
            "würde", "würdest", "würden", "würdet", "könnte", "könntest", "könnten", "könntet",
            "müsste", "müsstest", "müssten", "müsstet", "sollte", "solltest", "sollten", "solltet",
            "dürfte", "dürftest", "dürften", "dürftet", "möchte", "möchtest", "möchten", "möchtet",
        } for word in words)
    if structure == "vorschlag":
        return any(_contains(words, _words(phrase)) for phrase in (
            "wir könnten", "könnten wir", "wir sollten", "wie wäre es", "lass uns", "lasst uns",
            "lassen sie uns", "ich schlage", "vorschlagen", "was hältst du davon",
        ))
    return any(word in {
        "kompromiss", "kompromisse", "einverstanden", "einigen", "einige", "einigt", "geeinigt",
    } for word in words) or _contains(words, ("uns", "einig"))


def _structure(structure):
    if not isinstance(structure, str) or structure not in STRUCTURES:
        raise ValueError("请选择有效的 B1 输出结构。")
    return STRUCTURES[structure]


def _target(lexeme, structure):
    return f"使用词汇「{lexeme.label}」表达义项「{lexeme.meaning}」，并正确使用「{_structure(structure)}」。"


def _exercise(value):
    if not isinstance(value, dict):
        raise ValueError(_BAD_EXERCISE)
    identifier = value.get("knowledge_id")
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ValueError(_BAD_EXERCISE)
    return {
        "prompt": _plain(value.get("prompt"), 240).strip(),
        "reference": _plain(value.get("reference"), 650).strip(),
        "target": _plain(value.get("target"), 500).strip(),
        "knowledge_id": identifier,
    }


def make_generation(unit: dict, structure: str, nonce: str | int) -> dict:
    """Prepare one production request keyed to a learned sense and this exercise."""
    lexeme = _lexeme(unit)
    target = _target(lexeme, structure)
    if not (
        (type(nonce) is int and 0 <= nonce < 2 ** 64)
        or (isinstance(nonce, str) and _NONCE.fullmatch(nonce))
    ):
        raise ValueError(_BAD_INPUT)
    identity = (unit.get("id") or unit.get("sense") or lexeme.label)
    if not isinstance(identity, str) or len(identity) > 300 or _CONTROL.search(identity):
        raise ValueError(_BAD_INPUT)
    stamp = hashlib.sha256(json.dumps(
        [identity, lexeme.label, lexeme.meaning, structure, nonce], ensure_ascii=False,
    ).encode()).hexdigest()
    context = _CONTEXTS[int(stamp[:4], 16) % len(_CONTEXTS)]
    source = {
        "exercise_kind": "production",
        "prompt_format": "只提出一个开放式生活问题，人物、结果、时间、原因由答题者自由补充。",
        "reference_format": "德语参考必须自然地同时使用目标词的指定义项与目标结构。",
        "known_word": lexeme.label, "known_sense": lexeme.meaning, "structure": _structure(structure),
        "preferred_context": context, "variation": stamp[-12:],
        "visible_prompt": "不要在题面写德语目标词、德语参考句或任何参考句片段。避免逐字翻译题和私人信息。",
    }
    return {"knowledge_id": stamp, "source": json.dumps(source, ensure_ascii=False), "target": target, "count": 1, "level": "B1"}


def _valid_reference(text, lexeme, structure):
    return len(_words(text)) >= 3 and not _HAN.search(text) and lexeme.occurs(text) and _has_structure(text, structure)

# Reject conspicuous missing constraints in generated material. These are
# conservative generation checks, never a rule to mark a learner's answer wrong.
_SCENES = (
    ("天气|下雨|暴雨|下雪","wetter|regen|regne|nass|schnei|schnee|gewitter|sturm|sonn|kalt|heiß|nebel|wind|glatt"),
    ("出差|商务旅行","dienst|geschäft|geschäfts|beruf|arbeit|termin|konferenz|kunde|messe"),
    ("晚点|延误|迟到","spät|verspät|verzöger|pünktlich|rechtzeitig|verpass"),
    ("按时|准时|没有迟到|没迟到","pünktlich|rechtzeitig|nicht zu spät|zur richtigen zeit|planmäßig|wie geplant|früh genug"),
    ("实习","praktik|ausbildung|praxissemester"),
    ("火车|列车","zug|züge|bahn|ice|express"),
    ("飞机|航班","flug|flieg|flog|geflog|airline"),
    ("租房|房租","miet|wohnung|zimmer|wohnheim"),
    ("图书馆","bibliothek|bücherei"),
    ("考试|测验","prüf|examen|klausur|test|abitur"),
    ("生病|感冒|发烧","krank|erkält|fieber|grippe|gesund|arzt|ärzt|wohl|schmerz"),
    ("交通事故|车祸","unfall|unfälle|zusammenstoß|kollision|crash|verunglück"),
    ("明天(?!气)|明日","morgen|nächsten tag|folgenden tag"),
    ("昨天|昨日","gestern|vortag|tag zuvor"),
)

def same_situation(prompt,reference):
    de=reference.lower()
    return all(not re.search(cn,prompt) or re.search(match,de) for cn,match in _SCENES)


def validate_exercise(unit: dict, structure: str, request: dict, generated_result: dict) -> dict:
    """Validate one Provider.generate result before showing a learner its prompt."""
    lexeme = _lexeme(unit)
    target = _target(lexeme, structure)
    if (
        not isinstance(request, dict) or request.get("target") != target
        or type(request.get("count")) is not int or request["count"] != 1 or request.get("level") != "B1"
        or not isinstance(generated_result, dict) or generated_result.get("knowledge_id") != request.get("knowledge_id")
    ):
        raise ValueError(_BAD_EXERCISE)
    items = generated_result.get("exercises")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError(_BAD_EXERCISE)
    item = items[0]
    if item.get("kind") != "production" or item.get("target") != target:
        raise ValueError(_BAD_EXERCISE)
    exercise = _exercise({**item, "knowledge_id": request["knowledge_id"]})
    prompt, reference = exercise["prompt"], exercise["reference"]
    if (
        not 6<=len(_HAN.findall(prompt))<=65
        or re.search(r"中译德|逐字翻译|翻译[成为]德语", prompt)
        or lexeme.occurs(prompt)
        or not _valid_reference(reference, lexeme, structure)
        or not same_situation(prompt,reference)
    ):
        raise ValueError(_BAD_EXERCISE)
    prompt_words, reference_words = _words(prompt), _words(reference)
    if any(_contains(prompt_words, reference_words[index:index + 3]) for index in range(len(reference_words) - 2)):
        raise ValueError(_BAD_EXERCISE)
    return exercise


def make_grade(exercise: dict, answer: str) -> dict:
    """Grade independently from the generated example. Keep exact answer offsets."""
    exercise = _exercise(exercise)
    answer = _plain(answer, 1000)
    return {**exercise, "reference": "", "answer": answer, "fields": {"text": answer}}


def _verdict(passed=None, semantic=None, grammar=None, target=None, *, explanation=_PENDING,
             correction="", alternatives=(), next_step=""):
    return {
        "passed": passed, "semantic": semantic, "grammar": grammar, "target": target,
        "explanation": explanation, "correction": correction, "alternatives": list(alternatives),
        "next_step": next_step,
    }


def _has_valid_errors(result, answer):
    errors = result.get("errors", [])
    if not isinstance(errors, list) or len(errors) > 12:
        return False
    for error in errors:
        if not isinstance(error, dict) or error.get("field") not in (None, "text"):
            return False
        original = error.get("original", "")
        start, end = error.get("start"), error.get("end")
        if not isinstance(original, str) or (original and original not in answer):
            return False
        if start is not None or end is not None:
            if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(answer):
                return False
            if answer[start:end] != original:
                return False
    return True


def _maybe_unpunctuated_subordinate(answer, structure):
    if structure not in _SUBORDINATE:
        return False
    marker = {"waehrend": "während"}.get(structure, structure)
    words = _words(answer)
    return any(
        2 < len(words) - index and len(words) >= 5
        and (structure != "als" or words[index + 1] in _SUBJECTS - {"sich"})
        for index in _positions(words, (marker,))
    )


def verdict(unit: dict, structure: str, exercise: dict, answer: str, result: dict) -> dict:
    """Resolve validated AI axes with independently checkable word and structure evidence."""
    lexeme = _lexeme(unit)
    exercise = _exercise(exercise)
    answer = _plain(answer, 1000)
    if exercise["target"] != _target(lexeme, structure) or not _valid_reference(exercise["reference"], lexeme, structure):
        raise ValueError(_BAD_EXERCISE)
    if not isinstance(result, dict) or result.get("knowledge_id") != exercise["knowledge_id"]:
        return _verdict()
    uncertainty = result.get("uncertainty")
    flags = [result.get(key) for key in ("semantic_correct", "grammar_correct", "target_met")]
    if (
        not isinstance(uncertainty, dict) or uncertainty.get("uncertain") is not False
        or any(flag is not None and type(flag) is not bool for flag in flags)
        or not _has_valid_errors(result, answer)
    ):
        return _verdict()
    semantic, grammar, target = flags
    if answer.strip() == exercise["reference"] and any(flag is False for flag in flags):
        return _verdict()
    fields = result.get("fields", {})
    text_verdict = fields.get("text") if isinstance(fields, dict) else None
    if text_verdict not in ("correct", "partial", "incorrect") or (
        all(flag is True for flag in flags) and text_verdict != "correct"
    ):
        return _verdict(semantic=semantic, grammar=grammar)
    # Missing punctuation belongs to grammar when the subordinate clause is recognizable.
    used_structure = _has_structure(answer, structure) or (
        target is True and grammar is False and _maybe_unpunctuated_subordinate(answer, structure)
    )
    if not used_structure:
        return _verdict(
            False, semantic, grammar, False,
            explanation=f"作答没有显示所需结构「{_structure(structure)}」。",
            next_step="保留原意，用指定结构重写。",
        )
    if target is True and not lexeme.occurs(answer):
        return _verdict(semantic=semantic, grammar=grammar)
    if any(flag is None for flag in flags):
        return _verdict(semantic=semantic, grammar=grammar, target=target)
    try:
        explanation = _plain(result.get("explanation", ""), 500, required=False).strip()
        correction = _plain(result.get("correction", ""), 650, required=False).strip()
        next_step = _plain(result.get("next_step", ""), 400, required=False).strip()
        options = result.get("alternatives", [])
        if not isinstance(options, list) or len(options) > 12:
            return _verdict(semantic=semantic, grammar=grammar, target=target)
        alternatives = [
            text for value in options
            if (text := _plain(value, 650, required=False).strip()) and _valid_reference(text, lexeme, structure)
            and same_situation(exercise["prompt"], text)
        ]
    except ValueError:
        return _verdict(semantic=semantic, grammar=grammar, target=target)
    passed = semantic and grammar and target
    # Prevent a common model error in follow-up instructions. A separate
    # sentence with trotzdem does not use the trained subordinating connector.
    if structure=="obwohl" and "trotzdem" in next_step.lower():
        next_step="下次尝试把 obwohl 从句换到另一侧，注意从句动词的位置。"
    if passed or not (correction and _valid_reference(correction, lexeme, structure)
                      and same_situation(exercise["prompt"],correction)):
        correction = ""
    return _verdict(
        passed, semantic, grammar, target,
        explanation=explanation or ("已满足语义、语法和训练目标。" if passed else "本次尚未满足全部训练要求。"),
        correction=correction, alternatives=dict.fromkeys(alternatives), next_step=next_step,
    )

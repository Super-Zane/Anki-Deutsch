"""Match a recorded wrong answer to a currently trainable vocabulary field."""

import re
import unicodedata

from .fields import AUX_ALIASES, LABELS, grade
from .noun_input import parse_noun


_LABELS = {
    **{label: key for key, label in LABELS.items()},
    "中文释义": "meaning",
    "释义选择": "meaning",
    "德语 → 中文": "meaning",
    "德语词形": "lemma",
    "原型（不含冠词）": "lemma",
    "动词原形": "lemma",
    "原形": "lemma",
    "完整单词": "lemma",
    "德语拼写": "lemma",
    "单数": "singular",
    "单数（含冠词）": "singular",
    "德语单数（含冠词）": "singular",
    "复数": "plural",
    "复数拼写": "plural",
    "德语复数（含冠词）": "plural",
    "德语形式（仅复数）": "plural",
    "属格（第二格）": "genitive",
    "与格（第三格）": "dative",
    "宾格（第四格）": "accusative",
    "变化类型": "declension_class",
    "动词过去式": "preterite",
    "过去时": "preterite",
    "完成时": "perfect",
    "助动词 + 第二分词": "perfect",
    "完成时（助动词 + 第二分词）": "perfect",
    "固定搭配": "prep_case",
    "介词 + 格": "prep_case",
    "介词＋格": "prep_case",
    "介词+格": "prep_case",
    "介词支配格": "prepositional_case",
    "宾语格": "direct_case",
    "动词支配格": "direct_case",
    "直接格支配": "direct_case",
}
_FIELD_KEYS = set(LABELS) | {"recognize", "singular"}
_AUX = "|".join(AUX_ALIASES)


def _key(field):
    def lookup(label):
        if label in _FIELD_KEYS:
            return label
        if label in _LABELS:
            return _LABELS[label]
        # Older card templates use ASCII brackets in some noun labels.
        return _LABELS.get(label.translate(str.maketrans("()", "（）")))

    if key := lookup(field):
        return key
    # The reviewer adds the usage caption in brackets or after a middle dot.
    # These captions can contain other grammar terms, so only exact labels count.
    parts = re.split(r"\s*·\s*", field)
    matches = set()
    for part in parts:
        part = re.sub(r"^(?:用法|义项)\s*\d+\s+", "", part)
        for label in (part, re.sub(r"\s*[（(][^（(]*[）)]$", "", part)):
            if key := lookup(label.strip()):
                matches.add(key)
                break
    return next(iter(matches)) if len(matches) == 1 else None


def _accepted(fields, key, answer):
    return bool(answer and fields.get(key) and grade(key, answer, fields[key])["correct"])


def _pair(value):
    match = re.fullmatch(r"([^\W\d_]+)(?:\s*[+＋]\s*|\s+)(.+)", value)
    return match.groups() if match else (value, "")


def _perfect(value):
    match = re.fullmatch(rf"({_AUX})\s+(.+)", value, re.I)
    if match:
        return match.groups()
    return (value, "") if value.lower() in AUX_ALIASES else ("", value)


def _without_parenthetical(value):
    return re.sub(r"\s*[（(][^（(]*[）)]$", "", value).strip()


def _wrong_parts(fields, keys, reference, actual):
    # A stale reference must be rejected even if one component still matches.
    if any(not _accepted(fields, key, value) for key, value in zip(keys, reference)):
        return []
    if actual is None:
        return list(keys)
    return [key for key, value in zip(keys, actual) if not _accepted(fields, key, value)]


def resolve(unit, field, expected, given=None):
    """Return matching current keys for a verified mistake, or an empty list."""
    if not isinstance(field, str) or not isinstance(expected, str):
        return []
    if given is not None and not isinstance(given, str):
        return []
    fields = unit["fields"]
    key = _key(" ".join(field.split()))
    answer = " ".join(unicodedata.normalize("NFC", expected).split())
    given = " ".join(unicodedata.normalize("NFC", given).split()) if given is not None else None
    if not key or not answer:
        return []

    if key == "singular":
        if unit.get("kind") != "noun" or unit.get("plural_only"):
            return []
        keys = ("article", "lemma")
        if not all(fields.get(k) for k in keys):
            return []
        article, _, lemma = answer.partition(" ")
        actual = parse_noun(unit, keys, given) if given is not None else None
        return _wrong_parts(fields, keys, (article, lemma), None if actual is None else actual.values())
    if key == "perfect":
        answer = _without_parenthetical(answer)
        if fields.get("aux") and fields.get("participle"):
            actual = None if given is None else _perfect(given)
            mismatches = _wrong_parts(fields, ("aux", "participle"), _perfect(answer), actual)
            if actual and not actual[1] and "participle" in unit.get("optional", []):
                return [k for k in mismatches if k != "participle"]
            return mismatches
    if key == "prep_case" and fields.get("prep") and fields.get("case"):
        return _wrong_parts(fields, ("prep", "case"), _pair(answer),
                            None if given is None else _pair(given))
    if key == "direct_case" and not fields.get("direct_case"):
        if fields.get("prep") or fields.get("prep_case") or unit.get("kind") != "verb":
            return []
        key = "case"
    if key == "prepositional_case":
        if unit.get("kind") != "prep" and not fields.get("prep"):
            return []
        key = "case"
    if key == "reflexive":
        answer = _without_parenthetical(answer)
    if key == "recognize":
        key = "meaning"
    if key == "plural":
        if given is not None and unit.get("kind") == "noun" and fields.get("lemma") and not unit.get("plural_only"):
            given = parse_noun(unit, ("plural",), given)["plural"]
        if unit.get("plural_only"):
            if not _accepted(fields, key, answer):
                return []
            key = "lemma"
            answer = answer.removeprefix("die ")
            if given is not None:
                given = given.removeprefix("die ")
    return [key] if _accepted(fields, key, answer) and not _accepted(fields, key, given) else []

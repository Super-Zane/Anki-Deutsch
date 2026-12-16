"""Compact noun entry from the original A2/B1 cards. No Qt, no collection access."""
from __future__ import annotations

import re
import unicodedata

from .fields import NO_PLURAL

ARTICLES = {"r": "der", "e": "die", "s": "das", "der": "der", "die": "die", "das": "das"}
# Keep an incorrect inflected article in the article slot. It must not move
# the following correctly typed lemma and ending into the wrong fields.
_ARTICLE_TOKENS = set(ARTICLES) | {
    "den", "dem", "des", "ein", "eine", "einer", "einen", "einem", "eines",
    "kein", "keine", "keiner", "keinen", "keinem", "keines",
}
ORDER = ("article", "lemma", "plural")
NUMBERS = dict(zip("567890", ("-", "-e", "-n", "-en", ".e", ".er")))
LETTERS = dict(zip("1234", "äöüß"))
COMPOSE = dict(zip("aouAOUs", "äöüÄÖÜß"))
DRAFT = "@noun"
_MARKS = str.maketrans("。．，／：－–—", "..,/:---")
_SEPARATOR = re.compile(r"\s*[/,]\s*")
_CODE = re.compile(r"(?:-?(nen|en|er|e|n|s)|[.¨:](-?|er|e|en|n)|u-?(er|e|en|n)?)", re.I)


def _clean(text):
    return " ".join(unicodedata.normalize("NFC", text).translate(_MARKS).split())


def shorthand(text):
    """Return a suffix instruction. An empty result means a literal form."""
    value = _clean(text).lower()
    if value in {"k", "x", "无"} or NO_PLURAL.fullmatch(value):
        return "k"
    if value in {"-", "0", "不变", "零变化"}:
        return "-"
    if value in {"umlaut", "变音"}:
        return "."
    match = _CODE.fullmatch(value)
    if not match:
        return ""
    if match[1]:
        return "-" + match[1]
    return "." + (match[2] or match[3] or "").strip("-")


def _plural(stem, raw, options):
    if not raw:
        return ""
    code = shorthand(raw)
    if code == "k":
        return "kein Plural"
    if not code:
        # Omitting die is allowed. An explicit incorrect article stays incorrect.
        if raw.split()[0].lower() in _ARTICLE_TOKENS:
            return raw
        return "die " + raw
    if not stem:
        return raw
    if code[0] == "-":
        return "die " + stem + code[1:]
    # Construct only forms that differ from the typed stem by exactly one
    # umlaut, plus the typed ending. The target can disambiguate a compound.
    # Treat au as one cluster so a learner will never be taught "Haüser".
    possible = []
    for vowel in re.finditer(r"[aA][uU]|[aAoOuU]", stem):
        i = vowel.start()
        possible.append("die " + stem[:i] + COMPOSE[stem[i]] + stem[i+1:] + code[1:])
    return next((form for form in possible if form in options), possible[-1] if possible else raw)


def _parts(unit, keys, text):
    """Parse syntactic positions only. Do not complete the learner's spelling."""
    text = _clean(text)
    halves = _SEPARATOR.split(text, maxsplit=1) if not unit.get("plural_only") else [text]
    tokens = halves[0].split()
    article = ""
    if tokens and tokens[0].lower() in _ARTICLE_TOKENS:
        first = tokens.pop(0)
        article = ARTICLES.get(first.lower(), first)
    if len(halves) == 2:
        if "lemma" not in keys and tokens and " ".join(tokens) not in unit["fields"]["lemma"]:
            return article, "", " ".join(tokens) + " / " + halves[1]
        if "lemma" in keys:
            count = len(unit["fields"]["lemma"][0].split())
            if len(tokens) > count:
                # A duplicated suffix must not turn the correct noun into a
                # spelling error or silently discard the conflicting answer.
                return article, " ".join(tokens[:count]), " ".join(tokens[count:]) + " / " + halves[1]
        return article, " ".join(tokens), halves[1]
    if unit.get("plural_only") or "plural" not in unit["fields"]:
        return article, " ".join(tokens), ""
    if "lemma" not in keys:
        # A whole-card question asks a shared spelling only once. A later
        # sense has a separate article/plural answer, such as "e -n".
        if len(tokens) > 1 and tokens[0] in unit["fields"]["lemma"]:
            tokens.pop(0)
        return article, "", " ".join(tokens)
    size = len(unit["fields"]["lemma"][0].split())
    if len(tokens) == 1 and shorthand(tokens[0]):
        return article, "", tokens[0]
    return article, " ".join(tokens[:size]), " ".join(tokens[size:])


def parse_noun(unit, keys, text, *, supplied=False):
    """Expand only requested fields, optionally keeping volunteer answers on retries."""
    article, lemma, plural = _parts(unit, keys, text)
    # Only the already shared spelling of a secondary sense may be implicit.
    stem = lemma if "lemma" in keys else unit["fields"]["lemma"][0]
    answers = {"article": article, "lemma": lemma,
               "plural": _plural(stem, plural, unit["fields"].get("plural", []))}
    result = {key: answers[key] for key in keys}
    if supplied and "lemma" in keys:
        for key in ("article", "plural"):
            if key in unit["fields"] and answers[key] and not (key=="plural" and unit.get("plural_only")):
                result[key] = answers[key]
    return result


def components(unit, keys):
    if unit.get("kind") != "noun":
        return ()
    fields = tuple(k for k in ORDER if k in keys)
    return fields if len(fields) >= 2 else ()


def compose_draft(unit, keys, draft):
    """Resume shorthand verbatim, or compose old 1.1 separate-field drafts."""
    if DRAFT in draft:
        return draft[DRAFT]
    head = " ".join(draft[k].strip() for k in ("article", "lemma") if k in keys and draft.get(k))
    tail = draft.get("plural", "").strip() if "plural" in keys else ""
    if not tail:
        return head
    return (head + " / " + tail) if "lemma" in keys else (head + " " + tail).strip()


def at_cursor(unit, keys, text, position):
    """Estimate the current component for the focus indicator and time report."""
    prefix = text[:position].translate(_MARKS)
    if "/" in prefix or "," in prefix:
        return "plural" if "plural" in keys else keys[-1]
    tokens = prefix.split()
    done = len(tokens) if prefix and prefix[-1].isspace() else max(0, len(tokens)-1)
    if tokens and tokens[0].lower() in _ARTICLE_TOKENS:
        if done == 0 and "article" in keys:
            return "article"
        done = max(0, done-1)
    elif "article" in keys and (not tokens or (not done and tokens[0].lower() in {"d", "de", "di", "da"})):
        return "article"
    if "lemma" in keys and ("plural" not in keys or done < len(unit["fields"]["lemma"][0].split())):
        return "lemma"
    return "plural" if "plural" in keys else keys[-1]


def with_suffix(unit, keys, text, code):
    """Like the old chips, another key replaces the ending without duplicating it."""
    if "plural" not in unit["fields"] or unit.get("plural_only"):
        return text
    left = _SEPARATOR.split(text.strip(), maxsplit=1)[0].split()
    article = int(bool(left and left[0].lower() in _ARTICLE_TOKENS))
    count = len(unit["fields"]["lemma"][0].split()) if "lemma" in keys else 0
    if len(left) < article + count or not left or (count and len(left) == 1 and shorthand(left[0])):
        return text
    return " ".join(left[:article + count] + [code])

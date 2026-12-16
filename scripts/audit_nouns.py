"""Exercise noun shorthand against the private, disconnected A2 and B1 baseline."""
from argparse import ArgumentParser
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re

from deutsch_studio.fields import NO_PLURAL, adapt, grade
from scripts.collection_test import DB
from scripts.verify_release import connect


MODELS = (("A2", 1609327451), ("B1", 1789227678045))
FIELDS = ("lemma", "article", "plural")
RETRY = ("lemma", "plural")
ARTICLES = {"der": "r", "die": "e", "das": "s"}
ENDS = ("nen", "en", "er", "e", "n", "s")
UMLAUT_ENDS = ("er", "en", "e", "n", "")
DEUMLAUT = str.maketrans("äöüÄÖÜ", "aouAOU")
SHORTCUTS = ("-", *("-" + ending for ending in ENDS), *("." + ending for ending in UMLAUT_ENDS))


def plural_forms(lemma, plural):
    """Derive the form labels from the expected pairs, independently of the input parser."""
    codes = set()
    if lemma == plural:
        codes.add("-")
    for ending in ENDS:
        if lemma + ending == plural:
            codes.add("-" + ending)
    for ending in UMLAUT_ENDS:
        if lemma + ending != plural and lemma.translate(DEUMLAUT) + ending == plural.translate(DEUMLAUT):
            codes.add("." + ending)
    return codes


def safe_spelling(form):
    return bool(re.fullmatch(r"[^\W\d_]+(?:[ '’\-][^\W\d_]+)*", form))


def audit(db, deck, mid, resolve):
    fields = [
        name
        for (name,) in db.execute("SELECT name FROM fields WHERE ntid=? ORDER BY ord", (mid,))
    ]
    if not {"Word", "GrammarQuizData"}.issubset(fields):
        raise ValueError("The noun audit requires the A2 and B1 note models.")

    inventory, checks, failed = Counter(), Counter(), Counter()
    examples = []

    def check(unit, shape, text, name, negative=None):
        checks[name] += 1
        try:
            answer = resolve(unit, shape, text)
            if set(answer) != set(shape) or any(not isinstance(value, str) for value in answer.values()):
                issue = "field_keys_or_values"
            else:
                wrong = {key for key in shape if grade(key, answer[key], unit["fields"][key])["correct"] is not True}
                issue = "wrong=" + ",".join(sorted(wrong)) if wrong != ({negative} if negative else set()) else ""
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            issue = type(exc).__name__
        if issue:
            failed[name] += 1
            if len(examples) < 8:
                examples.append({"sense_index": inventory["noun_senses"], "check": name, "issue": issue})

    for (raw,) in db.execute("SELECT flds FROM notes WHERE mid=? ORDER BY id", (mid,)):
        inventory["notes"] += 1
        note = dict(zip(fields, raw.split("\x1f"), strict=True))
        for adapted in adapt(note):
            unit = {**adapted, "deck": deck}
            if unit["kind"] != "noun":
                continue
            inventory["noun_senses"] += 1
            opts = unit["fields"]
            lemmas = opts.get("lemma") or []
            articles = [article for article in opts.get("article", []) if article in ARTICLES]
            plural_options = opts.get("plural") or []
            if unit.get("plural_only"):
                inventory["plural_only"] += 1
                if not lemmas or not articles or any(not safe_spelling(lemma) for lemma in lemmas):
                    inventory["plural_only_needs_review"] += 1
                    continue
                if resolve is not None:
                    for lemma in lemmas:
                        for article in articles:
                            shape = ("lemma", "article")
                            check(unit, shape, f"{ARTICLES[article]} {lemma}", "plural_only_short_article")
                            check(unit, shape, f"{article} {lemma}", "plural_only_full_article")
                continue
            no_plural = any(NO_PLURAL.fullmatch(option) for option in plural_options)
            if no_plural:
                inventory["no_plural_marker"] += 1
            plurals = [part.removeprefix("die ") for part in plural_options if not NO_PLURAL.fullmatch(part)]
            if no_plural and plurals:
                inventory["no_plural_and_plural_variants"] += 1
            if not plural_options:
                inventory["unknown_plural"] += 1
            if not lemmas or not articles or not plural_options:
                inventory["missing_form"] += 1
                continue
            spellings = lemmas + plurals
            if any("(" in word or ")" in word for word in spellings):
                inventory["parenthesized_forms"] += 1
                if any(map(safe_spelling, lemmas)) and (no_plural or any(map(safe_spelling, plurals))):
                    inventory["parenthesized_with_plain_form"] += 1
                continue
            if any(not safe_spelling(word) for word in spellings):
                inventory["other_special_spelling_or_label"] += 1
                continue

            inventory["eligible_senses"] += 1
            multi_word = any(" " in word for word in [*lemmas, *plurals])
            inventory["multi_word" if multi_word else "single_word"] += 1
            if len(articles) > 1:
                inventory["multiple_articles"] += 1
            lemma, article = lemmas[0], articles[0]
            if plurals and not multi_word and any(plural_forms(lemma, plural) for plural in plurals):
                inventory["shortenable_primary"] += 1
            if resolve is None:
                continue
            head = f"{ARTICLES[article]} {lemma}"
            first_plural = "k" if no_plural else "die " + plurals[0]
            if lemma == "Wasser" and article == "das":
                # Both historical decks explicitly accepted k/x on this otherwise plural-bearing word.
                check(unit, FIELDS, head + " k", "wasser_legacy_k")
                check(unit, FIELDS, head + " x", "wasser_legacy_x")
            elif not no_plural:
                check(unit, FIELDS, head + " k", "reject_incorrect_no_plural", "plural")
            else:
                check(unit, FIELDS, head + " k", "explicit_no_plural_k")
                check(unit, FIELDS, head + " x", "explicit_no_plural_x")

            for plural in plurals:
                check(unit, FIELDS, f"{head} / die {plural}", "complete_plural_with_article")
                check(unit, FIELDS, f"{head} / {plural}", "complete_plural_without_article")
                if not multi_word:
                    check(unit, FIELDS, f"{article} {lemma} die {plural}", "complete_plural_without_separator")
            check(unit, RETRY, f"{lemma} / {first_plural}", "partial_retry_full_form")
            check(unit, FIELDS, f"{lemma} / {first_plural}", "reject_missing_article", "article")
            for variant in lemmas[1:]:
                check(unit, FIELDS, f"{article} {variant} / {first_plural}", "singular_variant")
            for variant in articles[1:]:
                check(unit, FIELDS, f"{ARTICLES[variant]} {lemma} / {first_plural}", "article_variant")

            if (wrong_article := next((value for value in ARTICLES if value not in articles), None)):
                check(unit, FIELDS, f"{ARTICLES[wrong_article]} {lemma} / {first_plural}", "reject_incorrect_article", "article")
            wrong_case = lemma[0].swapcase() + lemma[1:]
            if wrong_case not in lemmas:
                check(unit, FIELDS, f"{article} {wrong_case} / {first_plural}", "reject_incorrect_singular_case", "lemma")
            if plurals:
                plural = plurals[0]
                wrong_case = plural[0].swapcase() + plural[1:]
                if wrong_case not in plurals:
                    check(unit, FIELDS, f"{head} / die {wrong_case}", "reject_incorrect_plural_case", "plural")
                no_umlaut = plural.translate(DEUMLAUT)
                if no_umlaut not in plurals:
                    check(unit, FIELDS, f"{head} / die {no_umlaut}", "reject_missing_umlaut", "plural")
            if "ß" in lemma:
                wrong_ss = lemma.replace("ß", "s")
                if wrong_ss not in lemmas:
                    check(unit, FIELDS, f"{article} {wrong_ss} / {first_plural}", "reject_incorrect_eszett", "lemma")

            if multi_word or not plurals:
                continue
            for variant in lemmas:
                codes = set().union(*(plural_forms(variant, plural) for plural in plurals))
                for code in sorted(codes):
                    check(unit, FIELDS, f"{ARTICLES[article]} {variant}  {code}", "shortcut_" + code)
                    check(unit, RETRY, f"{variant} {code}", "partial_retry_shortcut")
                    plain = "-" + code[1:]
                    if code.startswith(".") and plain not in codes and (plain != "-" or not no_plural):
                        check(unit, FIELDS, f"{ARTICLES[article]} {variant} {plain}", "reject_missing_umlaut_shortcut", "plural")
                unsupported = next((code for code in SHORTCUTS if code not in codes and code != "-"), None)
                if unsupported:
                    check(unit, FIELDS, f"{ARTICLES[article]} {variant} {unsupported}", "reject_incorrect_shortcut", "plural")

    if not inventory["noun_senses"] or resolve and not checks:
        raise ValueError("No noun audit cases were found.")
    return {"inventory": inventory, "checks": checks, "failure_counts": failed, "examples": examples}


def main():
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--inventory", action="store_true", help="Count noun forms without calling the parser.")
    args = cli.parse_args()
    if DB.resolve() != Path(".local/profile/collection.anki2").absolute():
        raise ValueError("The audit source must be the private project copy.")
    resolve = None
    if not args.inventory:
        from deutsch_studio.noun_input import parse_noun
        resolve = parse_noun
    with closing(connect(DB)) as database:
        result = {deck: audit(database, deck, mid, resolve) for deck, mid in MODELS}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(any(summary["failure_counts"] for summary in result.values()))


if __name__ == "__main__":
    raise SystemExit(main())

"""Keyboard-first answer fields. Compact UI, separate logical grading keys."""
from __future__ import annotations

import re
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton

from .engine import LABEL
from .fields import AUX_ALIASES
from .colours import span, BASE
from .noun_input import _parts, ARTICLES
from .noun_input import (COMPOSE, DRAFT, LETTERS, NUMBERS, at_cursor, compose_draft,
                         parse_noun, shorthand, with_suffix)

_NOFOCUS = Qt.FocusPolicy.NoFocus
_LETTER_KEYS = {"perfect","prep","prep_case","lemma", "plural", "listen", "participle", "perfect", "preterite", "genitive",
                "dative", "accusative", "comparative", "superlative", "antonym"}
_PLACEHOLDER = {
    "perfect":"h / s + 第二分词", "case": "A / D / G / N", "lemma": "完整拼写", "aux": "haben / sein", "prep_case": "介词 + 格",
    "plural": "填写复数，整卡同词可用简写", "text": "输入德语表达", "meaning": "一个准确的中文词义即可",
    "recognize": "用中文写出词义",
}


def split_pair(text):
    parts=re.split(r"[+＋\s]+",text.strip(),maxsplit=1)
    return parts[0],parts[1] if len(parts)>1 else ""


def split_perfect(text):
    first,rest=split_pair(text)
    if not rest and first.lower() not in AUX_ALIASES:
        return "",first
    return AUX_ALIASES.get(first.lower(),first),rest.strip()


def _caption(text, name="fieldLabel"):
    w = QLabel(text)
    w.setObjectName(name)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setFocusPolicy(_NOFOCUS)
    return w


def _chip(text, description, action):
    w = QPushButton(text)
    w.setObjectName("quickKey")
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.setAutoDefault(False)
    w.setDefault(False)
    w.setFocusPolicy(_NOFOCUS)
    w.setToolTip(description)
    w.setAccessibleName(description)
    w.clicked.connect(lambda checked=False: action())
    return w


def _mark(w, active):
    if w.property("current") is active:
        return
    w.setProperty("current", active)
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


class Entry(QLineEdit):
    def __init__(self, host, unit, ids, draft):
        super().__init__()
        self.host = host
        self.unit = unit
        self.ids = ids  # logical field name -> original sprint/native id
        self.keys = tuple(ids)
        self.pair = set(ids)=={"prep","case"}
        self.perfect_pair = set(ids)=={"aux","participle"}
        self.group = len(ids) > 1 and not (self.pair or self.perfect_pair)
        self.first = self.keys[0]
        self.idx = ids.get("lemma", ids[self.first])
        self.can_combine = self.group or (self.first=="lemma" and unit.get("kind")=="noun"
            and unit.get("task") in ("sprint","weak","mixed","timed") and not host.native
            and "article" in unit["fields"])
        self.letters = ((self.first in _LETTER_KEYS or self.first.startswith("present_") or self.group)
                        and not any(c.isdigit() for k in ids for v in unit["fields"][k] for c in v))
        self.composing = False
        self.mirror = None
        self.captions = {}
        self.chips = {}
        self.setObjectName("nounLine" if self.group else "answerLine")
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.setMaxLength(1500 if self.group else 1000)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled,True)
        self.setAcceptDrops(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        if self.perfect_pair:
            self.setText(draft.get("perfect_raw"," ".join((draft.get("aux",""),draft.get("participle",""))).strip()))
            title="助动词 + 第二分词"
            self.captions[self.first]=_caption(title)
            self.setAccessibleName(title)
            self.setPlaceholderText("h / s + 第二分词")
            self.setToolTip("h = haben，s = sein。用空格分开，也可以写完整助动词。")
        elif self.pair:
            self.setText(draft.get("pair_raw"," ".join((draft.get("prep",""),draft.get("case",""))).rstrip()))
            title="固定介词 + 支配格"
            self.captions["prep"]=_caption(title)
            self.setAccessibleName(title)
            self.setPlaceholderText("介词 + 格用空格分开，格可写 a / d / g / n")
        elif self.group:
            self.setText(compose_draft(unit, self.keys, draft))
            titles = {"article": "冠词", "lemma": "复数" if unit.get("plural_only") else "单数", "plural": "复数"}
            self.captions = {k: _caption(titles[k]) for k in self.keys}
            self.setAccessibleName("、".join(titles[k] for k in self.keys) + "合填")
            parts = {"article": "r / e / s", "lemma": "复数全词" if unit.get("plural_only") else "单数全词",
                     "plural": "复数全词或简写"}
            self.setPlaceholderText("    +    ".join(parts[k] for k in self.keys))
            self.setAccessibleDescription("用空格分开各项。r 代表 der，e 代表 die，s 代表 das。复数可用斜杠分隔。")
        else:
            self.setText(draft.get(DRAFT, draft.get(self.idx, "")) if self.can_combine else draft.get(self.idx, ""))
            title = LABEL.get(self.first, self.first)
            self.captions[self.first] = _caption(title)
            self.setAccessibleName(title)
            self.setPlaceholderText(_PLACEHOLDER.get(self.first, ""))
        self.textEdited.connect(host.queue_draft)
        self.returnPressed.connect(host.submit)
        self.cursorPositionChanged.connect(self.refresh)
        self.textChanged.connect(self.refresh)
        self.refresh()

    def add_compact(self, layout):
        heading = QHBoxLayout()
        heading.setSpacing(8)
        for n, caption in enumerate(self.captions.values()):
            if n:
                heading.addWidget(_caption("›", "divider"))
            heading.addWidget(caption)
        heading.addStretch()
        if "article" in self.keys:
            heading.addWidget(_caption("r  der     e  die     s  das", "keyHelp"))
        elif "lemma" in self.keys:
            heading.addWidget(_caption("这次可省略冠词", "keyHelp"))
        layout.addLayout(heading)
        layout.addWidget(self)
        if "plural" in self.keys:
            keys = QHBoxLayout()
            keys.setSpacing(5)
            for digit, code in [*NUMBERS.items(), ("", "-er"), ("", "-s"), ("", "."), ("", "k")]:
                text = (digit + "  " if digit else "") + ("k / x  无复数" if code == "k" else code)
                desc = {"-": "复数不变", ".": "只变音", "k": "无复数，k 或 x"}.get(
                    code, ("变音并加 " if code.startswith(".") else "加 ") + code[1:])
                w = _chip(text, (digit + "  " if digit else "") + desc, lambda c=code: self.suffix(c))
                keys.addWidget(w, 2 if code == "k" else 1)
                self.chips[code] = w
            layout.addLayout(keys)
        letters = QHBoxLayout()
        letters.setSpacing(5)
        for digit, char in LETTERS.items():
            letters.addWidget(_chip(digit + "  " + char, "输入 " + char, lambda c=char: self.letter(c)))
        letters.addStretch()
        if "plural" in self.keys:
            self.mirror = _caption("", "keyHelp")
            self.mirror.setTextFormat(Qt.TextFormat.RichText)
            letters.addWidget(self.mirror)
            self.refresh()
        layout.addLayout(letters)

    def answers(self):
        if self.perfect_pair:
            aux,part=split_perfect(self.text())
            return {self.ids["aux"]:aux,self.ids["participle"]:part}
        if self.pair:
            prep,case=split_pair(self.text())
            return {self.ids["prep"]:prep,self.ids["case"]:case}
        if not self.can_combine:
            if self.host.native and self.first=="plural" and self.unit.get("kind")=="noun" and shorthand(self.text()):
                return {self.idx: parse_noun(self.unit,self.keys,self.text())["plural"]}
            return {self.idx: self.text()}
        values = parse_noun(self.unit, self.keys, self.text(), supplied=not self.host.native)
        return {self.ids.get(k,k): v for k, v in values.items()}

    def draft_item(self):
        if self.perfect_pair:return ("perfect_raw",self.text())
        if self.pair:return ("pair_raw",self.text())
        return (DRAFT if self.can_combine else self.idx, self.text())

    def active_key(self):
        if self.perfect_pair:return "participle" if re.search(r"[+＋\s]",self.text()[:self.cursorPosition()].lstrip()) else "aux"
        if self.pair:return "case" if re.search(r"[+＋\s]",self.text()[:self.cursorPosition()].lstrip()) else "prep"
        if self.group:
            return at_cursor(self.unit, self.keys, self.text(), self.cursorPosition())
        return self.first

    def refresh(self, *_):
        # Only the typed token drives colour, even when it is the wrong gender.
        if "article" in self.ids or (self.can_combine and "lemma" in self.ids):
            token = self.text().lstrip().split(None,1)
            gender = ARTICLES.get(token[0].lower(), "") if token else ""
            if self.property("typedArticle") != gender:
                self.setProperty("typedArticle",gender)
                self.style().unpolish(self)
                self.style().polish(self)
                self.update()
        current = self.active_key() if self.hasFocus() else None
        for k, caption in self.captions.items():
            _mark(caption, (self.perfect_pair and current is not None) or k == current or (self.pair and current=="case"))
        if self.mirror is not None:
            raw = _parts(self.unit,self.keys,self.text())[2]
            self.mirror.setText("复数　"+span(raw[:22],BASE["plural"],self.host.dark) if raw else "空格分隔　·　- 不变　·　. 变音")
        if self.chips:
            bits = self.text().split()
            code = shorthand(bits[-1]) if bits and self.active_key()=="plural" else ""
            for value, chip in self.chips.items():
                _mark(chip, code == value)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.refresh()
        if self.host.page == "answer":
            self.host.scroll.ensureWidgetVisible(self, 0, 54)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        for caption in self.captions.values():
            _mark(caption, False)

    def focusNextPrevChild(self, forward):
        # Keep Tab off action buttons and the quick-key row, even at wraparound.
        edits = list(self.host.inputs.values())
        if self.host.page == "answer" and self in edits:
            n = (edits.index(self) + (1 if forward else -1)) % len(edits)
            reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
            edits[n].setFocus(reason)
            return True
        return super().focusNextPrevChild(forward)

    def inputMethodEvent(self, event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def letter(self, char):
        if self.isReadOnly():
            return
        self.setFocus()
        self.insert(char)

    def suffix(self, code):
        if self.isReadOnly():
            return
        self.setFocus()
        result = with_suffix(self.unit, self.keys, self.text(), code)
        if result != self.text():
            self.selectAll()
            self.insert(result)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.host.assist("已粘贴，本题不计独立正确")
        mod = event.modifiers()
        plain = mod in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        text = event.text()
        if not self.isReadOnly() and not self.composing:
            if (plain and self.can_combine and self.letters and "plural" in self.unit["fields"]
                    and not self.unit.get("plural_only") and text in NUMBERS):
                if not event.isAutoRepeat():
                    self.suffix(NUMBERS[text])
                event.accept()
                return
            if plain and self.letters and text in LETTERS:
                self.letter(LETTERS[text])
                event.accept()
                return
            if (self.letters and text in (".", "。", ":") and not self.hasSelectedText()
                    and mod in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier)):
                pos = self.cursorPosition()
                previous = self.text()[pos-1:pos]
                if previous in COMPOSE:
                    self.backspace()
                    self.insert(COMPOSE[previous])
                    event.accept()
                    return
        super().keyPressEvent(event)

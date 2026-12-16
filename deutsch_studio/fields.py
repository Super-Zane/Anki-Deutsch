"""Read-only adapter and deterministic grading for the existing Anki fields."""

from difflib import SequenceMatcher
from html import unescape
from html.parser import HTMLParser
import json
import re
import unicodedata


LABELS = {
    "lemma": "完整原形",
    "meaning": "中文含义",
    "article": "冠词",
    "plural": "复数（含冠词）",
    "prep": "固定介词",
    "case": "支配格",
    "direct_case": "直接宾语的格",
    "prep_case": "固定介词和支配格",
    "preterite": "过去式",
    "participle": "第二分词",
    "aux": "完成时助动词",
    "perfect": "助动词和第二分词",
    "separable": "是否可分",
    "reflexive": "是否反身",
    "reflexive_case": "反身代词的格",
    "present_ich": "现在时 ich",
    "present_du": "现在时 du",
    "present_er": "现在时 er/sie/es",
    "present_wir": "现在时 wir",
    "present_ihr": "现在时 ihr",
    "present_sie": "现在时 sie/Sie",
    "genitive": "属格",
    "dative": "与格",
    "accusative": "宾格",
    "declension_class": "名词变格类型",
    "comparative": "比较级",
    "superlative": "最高级",
    "antonym": "反义词",
    "construction": "固定结构",
    "cloze": "填空",
    "dictation": "听写",
}


def _space(value):
    return " ".join(unicodedata.normalize("NFC", value).split())


class _Text(HTMLParser):
    """Use text nodes only, while retaining the template's bilingual example blocks."""

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.examples = []
        self.depth = 0
        self.target = None
        self.pair = {}
        self.capture = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "li" and self.pair:
            self.examples.append(self.pair)
            self.pair = {}
        if tag in {"br", "div", "li", "p", "section"}:
            self.text.append(" ")
        if tag in {"area", "br", "hr", "img", "input", "link", "meta", "source", "wbr"}:
            return
        self.depth += 1
        classes = dict(attrs).get("class", "").split()
        for role in ("ex-de", "ex-cn", "sense-example-de", "sense-example-cn"):
            if role in classes:
                self.target = (self.depth, role[-2:])
                self.capture = []
                break

    def handle_endtag(self, tag):
        if self.target and self.target[0] == self.depth:
            self.pair[self.target[1]] = _space("".join(self.capture))
            self.target = None
        if tag in {"li", "section"} and self.pair:
            self.examples.append(self.pair)
            self.pair = {}
        if tag not in {"area", "br", "hr", "img", "input", "link", "meta", "source", "wbr"}:
            self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        self.text.append(data)
        if self.target:
            self.capture.append(data)


def _plain(value):
    if not isinstance(value, str):
        return ""
    if "<" in value and ">" in value:
        return _space("".join(_Text(value).text))
    return _space(unescape(value))


def _json(value):
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _records(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _options(*values):
    return list(dict.fromkeys(clean for value in values if (clean := _plain(value))))


def _answers(field):
    accepted = field.get("accepted")
    return _options(field.get("answer"), *(accepted if isinstance(accepted, list) else []))


def _split(value):
    return re.split(r"\s+/\s+|[；;]", _plain(value))


def _chinese(value):
    # Glosses may include German forms, e.g. 取决于（von + D）. Keep the Chinese prompt.
    text = re.sub(r"（[^（）]*[A-Za-z][^（）]*）|\([^()]*[A-Za-z][^()]*\)", "", _plain(value))
    text = "".join(char for char in text if "LATIN" not in unicodedata.name(char, ""))
    text = re.sub(r"[+/_]+", " ", text)
    text = re.sub(r"[（(]\s*[）)]", "", text)
    text = re.sub(r"^(?:用法\s*\d+\s*[·：:]?\s*|[①-⑳]\s*)", "", text)
    return _space(text).strip("，、；： ·—-/")


def _media(value):
    for name in re.findall(r"\[sound:([^\]]+)\]", unescape(value)):
        if (
            len(name.encode("utf-8")) <= 255
            and name == name.strip()
            and not re.search(r"[/\\:%?#\x00-\x1f\x7f]", name)
            and not name.startswith(".")
            and re.search(r"\.(?:wav|mp3|ogg|opus|m4a|aac|flac|webm)$", name, re.I)
        ):
            return name
    return ""


ARTICLES = {"der": "der", "die": "die", "das": "das", "m": "der", "f": "die", "n": "das"}
ARTICLE_RE = re.compile(r"^(der|die|das)\s+(.+)$")
CASE_ALIASES = {
    "A": ("a", "akk", "akkusativ", "宾格", "四格", "第四格"),
    "D": ("d", "dat", "dativ", "与格", "三格", "第三格"),
    "G": ("g", "gen", "genitiv", "属格", "二格", "第二格"),
    "N": ("n", "nom", "nominativ", "主格", "一格", "第一格"),
    "P": ("p", "plural", "复数"),
    "kein Kasus": ("kein kasus", "kein", "0", "无", "无格", "不支配格", "无直接格支配", "不及物"),
}
AUX_ALIASES = {"h": "haben", "hat": "haben", "haben": "haben", "s": "sein", "ist": "sein", "sein": "sein"}
REFLEXIVE_ALIASES = {
    "sich": ("j", "ja", "sich", "y", "yes", "是", "反身"),
    "nicht": ("n", "nein", "nicht", "no", "否", "无", "非反身", "-"),
}
SEPARABLE_ALIASES = {
    "trennbar": ("j", "ja", "trennbar", "是", "可分"),
    "untrennbar": ("n", "nein", "untrennbar", "nicht trennbar", "否", "不可分"),
}
DECLENSION_ALIASES = {
    "stark": ("s", "st", "stark", "starke deklination", "强", "强变化"),
    "schwach": ("w", "sch", "schwach", "schwache deklination", "弱", "弱变化"),
    "gemischt": ("g", "gemischt", "gemisch", "gemischte deklination", "混", "混合", "混合变化"),
}
NO_PLURAL = re.compile(r"^(?:kein plural|k\.?\s*pl\.?|无复数)$", re.I)
# These exact quiz records put the umlaut on the wrong half of "au". Limit
# corrections to source data. Never normalize the learner's own spelling.
_B1_AU_PLURALS = {
    "Bauch": "Bäuche", "Baum": "Bäume", "Einkauf": "Einkäufe", "Gasthaus": "Gasthäuser",
    "Haus": "Häuser", "Kaffeehaus": "Kaffeehäuser", "Krankenhaus": "Krankenhäuser",
    "Lebenslauf": "Lebensläufe", "Rathaus": "Rathäuser", "Raum": "Räume",
    "Stiegenhaus": "Stiegenhäuser", "Tagesablauf": "Tagesabläufe", "Traum": "Träume",
    "Treppenhaus": "Treppenhäuser", "Umtausch": "Umtäusche",
}
_B1_SOURCE_PLURALS = {
    ("B1:Zeitpunkt","die e"): "die Zeitpunkte",
    ("B1:Musiker","die Musiker die Musikerin, nen"): "die Musiker",
    ("B1:Nachbar","die Nachbarn die Nachbarin, nen"): "die Nachbarn",
    ("B1:Steward","die Stewards die Stewardess, -en"): "die Stewards",
}


def _aliases(value, choices):
    return next((key for key, names in choices.items() if value.lower() in names), value)


def _case(value):
    value = value.strip().strip("+").strip()
    parts = [_aliases(part.strip().rstrip("."), CASE_ALIASES) for part in value.split("+")]
    if set(parts) == {"A", "D"} and len(parts) == 2:
        return "D+A"
    return "+".join(parts)


def _perfect_parts(value):
    # Existing references annotate an associated construction in parentheses.
    value = re.sub(r"\s+\([^()]+\)$", "", value)
    match = re.fullmatch(r"(haben|sein)(?:\s*/\s*(haben|sein))?\s+(.+)", value)
    if not match:
        return []
    aux, alternate, participle = match.groups()
    return [(candidate, participle) for candidate in _options(aux, alternate)]


_CASE_WORDS = "|".join(sorted(
    (re.escape(name) for names in CASE_ALIASES.values() for name in names if " " not in name),
    key=lambda name: (-len(name), name),
))
_PREP_PAIR = re.compile(rf"(?<![\w+])([^\W\d_]+)(?:\s*\+\s*|\s+)({_CASE_WORDS})\b", re.I)


def _prep_pairs(value):
    return [
        (match[1], _case(match[2]))
        for match in _PREP_PAIR.finditer(value)
        if _case(match[2]) in {"A", "D", "G", "N", "P"}
    ]


def _kind(value):
    for label, kind in (
        ("名词", "noun"), ("动词", "verb"), ("形容词", "adj"), ("副词", "adv"),
        ("介词", "prep"), ("连词", "conj"), ("代词", "pronoun"),
        ("词干", "stem"), ("前缀", "prefix"), ("数词", "numeral"),
    ):
        if value.startswith(label):
            return kind
    if value.lower() in ("noun", "verb", "adj", "adv", "prep", "conj"):
        return value.lower()
    return "phrase"


def _example_pair(sense, prompt, fallback):
    example = _plain(sense.get("example")) or _plain(prompt.get("example"))
    translation = _plain(sense.get("exampleCn")) or _plain(prompt.get("exampleCn"))
    # Some legacy usagePrompts store the sentence under de. A bare headword is not an example.
    de = _plain(prompt.get("de"))
    if not example and re.search(r"\s.*[.!?]$", de):
        example = de
    if not example:
        return fallback.get("de", ""), fallback.get("cn", "") or translation
    if not translation and example == fallback.get("de"):
        translation = fallback.get("cn", "")
    return example, translation


def _scope_for_fixed(field, ordinal, senses, constructions, key):
    raw = _plain(field.get("answer"))
    if key == "B1:versinken" and raw == "in + D":
        return True
    if key in {"B1:abhängen", "B1:umziehen", "B1:wenden"}:
        return ordinal == (2 if key == "B1:wenden" else 1)
    explicit = re.search(r"用法\s*(\d+)", _plain(field.get("label")) + " " + _plain(field.get("prompt")))
    if explicit:
        return ordinal == int(explicit[1])
    pairs = set(_prep_pairs(raw))
    linked = {
        construction.get("sense")
        for construction in constructions
        if pairs.intersection(_prep_pairs(_plain(construction.get("pattern"))))
        and construction.get("sense")
    }
    if linked:
        return ordinal in linked
    if key == "B1:halten":
        # The legacy prompts mix up "für etwas halten" and "von etwas halten".
        # Only the former is explicitly part of this note's three senses.
        return ordinal == 3 and pairs == {("für", "A")}
    prompt = _chinese(field.get("prompt")).removeprefix("搭配含义").strip("：: ")
    if prompt:
        pattern = re.escape(prompt).replace("……", r".{0,8}")
        matching = [
            number for number, sense in enumerate(senses, 1)
            if (gloss := _chinese(sense.get("canonicalAnswer"))) and (
                gloss in prompt or re.search(pattern, gloss)
            )
        ]
        if matching:
            return ordinal in matching
    # The pattern index alone does not establish a sense link.
    return len(senses) == 1 or not prompt


def _field_lookup(source, ordinal):
    found = {}
    priorities = {}
    for field in source:
        key = str(field.get("key", ""))
        match = re.fullmatch(r"(.+)_use_(\d+)|(singular|plural|usage_form|participle_2_aux)_(\d+)|variant_(\d+)_(.+)", key)
        priority = 0
        if match:
            base, use, numbered, number, variant, case = match.groups()
            if int(use or number or variant) != ordinal:
                continue
            key = base or numbered or case
            priority = 1
        if priority >= priorities.get(key, -1):
            found[key] = field
            priorities[key] = priority
    return found


def _matching_entry(entries, sense_id):
    for entry in entries:
        if entry.get("senseId") == sense_id:
            return entry
    return entries[0] if len(entries) == 1 else {}


# These sense-specific forms also run in the custom B1 Anki template. The rows
# contain a gloss, paired example, preterite, perfect, direct case, and optional reflexivity.
TEMPLATE_USES = {
    'abhängen': [
        ('取决于', '', '', 'hing ab', 'haben abgehangen', ''),
        ('取下、摘下', '', '', 'hängte ab', 'haben abgehängt', 'A'),
        ('甩掉、抛下', '', '', 'hängte ab', 'haben abgehängt', 'A'),
        ('闲逛、放松（口语）', 'Nach der Schule hängen wir oft zusammen im Park ab.', '放学后我们经常一起在公园里闲逛。',
         'hing ab', 'haben abgehangen', ''),
    ],
    'fahren': [
        ('行驶、乘车去', '', '', 'fuhr', 'sein gefahren', ''),
        ('驾驶某辆车', '', '', 'fuhr', 'haben gefahren', 'A'),
    ],
    'ausziehen': [
        ('脱下衣物', '', '', 'zog aus', 'haben ausgezogen', 'A'),
        ('自己脱衣服', '', '', 'zog sich aus', 'haben sich ausgezogen', '', True),
        ('搬出', '', '', 'zog aus', 'sein ausgezogen', ''),
    ],
    'umziehen': [
        ('搬家', '', '', 'zog um', 'sein umgezogen', ''),
        ('给别人换衣服', '', '', 'zog um', 'haben umgezogen', 'A'),
        ('自己换衣服', '', '', 'zog sich um', 'haben sich umgezogen', '', True),
    ],
    'ziehen': [
        ('拉、拽', '', '', 'zog', 'haben gezogen', 'A'),
        ('搬家、迁移', '', '', 'zog', 'sein gezogen', ''),
        ('有穿堂风', '', '', 'zog', 'haben gezogen', ''),
    ],
    'irren': [
        ('四处游荡', '', '', 'irrte', 'sein geirrt', ''),
        ('弄错、判断失误', '', '', 'irrte sich', 'haben sich geirrt', '', True),
    ],
    'verlaufen': [
        ('事情进展、道路延伸', '', '', 'verlief', 'sein verlaufen', ''),
        ('迷路', '', '', 'verlief sich', 'haben sich verlaufen', '', True),
    ],
    'erschrecken': [
        ('吃惊、受惊', 'Das Kind erschrickt bei jedem lauten Geräusch.', '孩子一听到很响的声音就受惊。',
         'erschrak', 'sein erschrocken', ''),
        ('吓到某人', 'Der Lärm erschreckt das Kind.', '噪声吓到了孩子。',
         'erschreckte', 'haben erschreckt', 'A'),
    ],
    'bewegen': [
        ('移动、感动', 'Die Geschichte bewegt mich sehr.', '这个故事让我很感动。',
         'bewegte', 'haben bewegt', 'A'),
        ('促使某人做某事', 'Was bewegt dich dazu, den Beruf zu wechseln?', '是什么促使你转行？',
         'bewog', 'haben bewogen', 'A'),
    ],
    'wachsen': [
        ('生长、增长', 'Im Frühling wächst das Gras schnell.', '春天草长得很快。',
         'wuchs', 'sein gewachsen', ''),
        ('给某物上蜡', 'Vor der Fahrt wachst er seine Ski.', '出发前他给滑雪板打蜡。',
         'wachste', 'haben gewachst', 'A'),
    ],
    'wiegen': [
        ('重、有……重', 'Das Paket wiegt drei Kilo.', '这个包裹重三公斤。',
         'wog', 'haben gewogen', ''),
        ('称重', 'Sie wiegt das Paket.', '她给包裹称重。',
         'wog', 'haben gewogen', 'A'),
        ('轻摇、摇晃', 'Der Vater wiegt das Baby in den Schlaf.', '父亲轻摇宝宝哄它入睡。',
         'wiegte', 'haben gewiegt', 'A'),
    ],
    'eilen': [
        ('赶往某处', 'Wir eilen zum Bahnhof.', '我们赶往火车站。',
         'eilte', 'sein geeilt', ''),
        ('事情紧急', 'Es eilt nicht.', '这件事不急。',
         'eilte', 'haben geeilt', ''),
    ],
    'scheiden': [
        ('离开、离任', 'Sie scheidet aus dem Amt.', '她离任了。',
         'schied', 'sein geschieden', ''),
        ('判决离婚、解除婚姻', 'Das Gericht scheidet die Ehe.', '法院判决离婚。',
         'schied', 'haben geschieden', 'A'),
    ],
    'tauchen': [
        ('潜入水中', 'Sie taucht bis zum Grund.', '她潜到水底。',
         'tauchte', 'sein getaucht', ''),
        ('把某物浸入水里', 'Er taucht die Hände ins Wasser.', '他把双手浸入水中。',
         'tauchte', 'haben getaucht', 'A'),
    ],
    'treten': [
        ('迈步、走入', 'Er tritt ins Zimmer.', '他迈步走进房间。',
         'trat', 'sein getreten', ''),
        ('踢某物', 'Sie tritt den Ball.', '她踢球。',
         'trat', 'haben getreten', 'A'),
    ],
    'trocknen': [
        ('变干、晾干', 'Die Wäsche trocknet in der Sonne.', '衣服在太阳下晾干。',
         'trocknete', 'sein getrocknet', ''),
        ('弄干、擦干', 'Ich trockne meine Haare.', '我弄干头发。',
         'trocknete', 'haben getrocknet', 'A'),
    ],
    'brechen': [
        ('折断、断裂', 'Der Ast bricht im Sturm.', '树枝在暴风雨中断了。',
         'brach', 'sein gebrochen', ''),
        ('折断某物、打破', 'Er bricht sein Versprechen.', '他违背诺言。',
         'brach', 'haben gebrochen', 'A'),
        ('呕吐', 'Das Kind muss brechen.', '孩子想吐。',
         'brach', 'haben gebrochen', ''),
    ],
    'starten': [
        ('起飞、出发', 'Das Flugzeug startet gleich.', '飞机马上起飞。',
         'startete', 'sein gestartet', ''),
        ('启动、发起', 'Sie startet den Motor.', '她启动了发动机。',
         'startete', 'haben gestartet', 'A'),
    ],
    'landen': [
        ('降落、抵达', 'Die Maschine landet in Berlin.', '飞机在柏林降落。',
         'landete', 'sein gelandet', ''),
        ('使飞机着陆', 'Die Pilotin landet die Maschine sicher.', '飞行员让飞机安全着陆。',
         'landete', 'haben gelandet', 'A'),
    ],
    'abbiegen': [
        ('转弯', 'An der Ampel biegen wir links ab.', '我们在红绿灯处左转。',
         'bog ab', 'sein abgebogen', ''),
        ('折弯某物', 'Er biegt das Ende des Drahtes ab.', '他把铁丝末端折弯。',
         'bog ab', 'haben abgebogen', 'A'),
    ],
    'eintreten': [
        ('进入、加入', 'Sie tritt in den Verein ein.', '她加入了协会。',
         'trat ein', 'sein eingetreten', ''),
        ('踢开某物', 'Die Feuerwehr tritt die Tür ein.', '消防员踢开门。',
         'trat ein', 'haben eingetreten', 'A'),
    ],
    'einbrechen': [
        ('闯入、入室盗窃', 'Jemand bricht in das Haus ein.', '有人闯进房子。',
         'brach ein', 'sein eingebrochen', ''),
        ('撞破、破开', 'Sie brechen die Tür ein.', '他们破门而入。',
         'brach ein', 'haben eingebrochen', 'A'),
    ],
    'stecken': [
        ('插着、卡在', 'Der Schlüssel steckt im Schloss.', '钥匙插在锁里。',
         'steckte|stak', 'haben gesteckt', ''),
        ('插入、放进', 'Er steckt den Schlüssel ins Schloss.', '他把钥匙插进锁里。',
         'steckte', 'haben gesteckt', 'A'),
    ],
    'wenden': [
        ('翻面、翻转', 'Sie wendet den Pfannkuchen.', '她把煎饼翻面。',
         'wendete', 'haben gewendet', 'A'),
        ('向某人求助', 'Er wendet sich an die Polizei.', '他向警方求助。',
         'wandte sich|wendete sich', 'haben sich gewandt|haben sich gewendet', '', True),
    ],
    'stoßen': [
        ('推、撞某人或某物', '', '', 'stieß', 'haben gestoßen', 'A'),
        ('自己撞到某物', '', '', 'stieß sich', 'haben sich gestoßen', '', True),
        ('偶然遇到、发现', 'Bei der Suche stoßen wir auf ein Problem.', '寻找时我们遇到了一个问题。',
         'stieß', 'sein gestoßen', ''),
    ],
    'reiten': [
        ('骑马前往某处', 'Wir reiten zum See.', '我们骑马去湖边。',
         'ritt', 'sein geritten', ''),
        ('骑某一匹马', 'Sie reitet heute das junge Pferd.', '她今天骑那匹小马。',
         'ritt', 'haben geritten', 'A'),
    ],
    'in Pension gehen/sein (D': [
        ('退休这一动作', 'Sie geht im Juni in Pension.', '她六月退休。',
         'ging in Pension', 'sein in Pension gegangen', ''),
        ('已退休的状态', 'Sie ist seit Juni in Pension.', '她从六月起就退休了。',
         'war in Pension', 'sein in Pension gewesen', ''),
    ],
    'in Rente gehen/sein': [
        ('退休这一动作', 'Sie geht im Juni in Rente.', '她六月退休。',
         'ging in Rente', 'sein in Rente gegangen', ''),
        ('已退休的状态', 'Sie ist seit Juni in Rente.', '她从六月起就退休了。',
         'war in Rente', 'sein in Rente gewesen', ''),
    ],
    'pensioniert werden/sein (D': [
        ('办理退休、被安排退休', 'Er wird im Mai pensioniert.', '他五月退休。',
         'wurde pensioniert', 'sein pensioniert worden', ''),
        ('已退休', 'Er ist seit Mai pensioniert.', '他从五月起就退休了。',
         'war pensioniert', 'sein pensioniert gewesen', ''),
    ],
}


def _template_uses(note_key, senses, source):
    # Explicit per-sense morphology is newer than the old common fields.
    if not note_key.startswith("B1:"):
        return senses, source
    word = note_key.removeprefix("B1:")
    rows = TEMPLATE_USES.get(word)
    if not rows or any(str(item.get("key", "")).startswith("past_use_") for item in source):
        return senses, source
    related = {
        "erschrecken": (("erschrickst", "erschrickt"), ("erschreckst", "erschreckt")),
        "wachsen": (("wächst", "wächst"), ("wachst", "wachst")),
    }.get(word)
    updated = []
    add_reflexive = any(len(row) > 6 and row[6] for row in rows)
    source = [
        item for item in source
        if not re.match(r"^(?:past|participle_2_aux|verb_case|sense_meaning)(?:_|$)", str(item.get("key", "")))
        and not (add_reflexive and str(item.get("key", "")).startswith("verb_reflexive"))
    ]
    for ordinal, row in enumerate(rows, 1):
        meaning, de, cn, past, perfect, direct_case, *reflexive = row
        sense = dict(senses[ordinal - 1]) if ordinal <= len(senses) else {}
        synonyms = sense.get("acceptedSynonyms", [])
        previous = sense.get("canonicalAnswer")
        if word == "abhängen" and ordinal == 3:
            synonyms = []
        if not previous or not any(term in previous for term in re.split(r"[、；]", meaning)):
            # Avoid carrying a different sense's synonym into a newly split question.
            synonyms = []
        if word == "abhängen" and ordinal == 4:
            synonyms = ["待在一起", "放松"]
        sense.update(
            id=f"sense_{ordinal}", canonicalAnswer=meaning,
            acceptedSynonyms=synonyms, label=f"用法 {ordinal}",
        )
        if de:
            sense.update(example=de, exampleCn=cn)
        updated.append(sense)
        direct_case = direct_case or "kein Kasus"
        forms = [
            ("past", past, "required_usage"),
            ("participle_2_aux", perfect, "required_usage"),
            ("verb_case", direct_case, "optional_default" if direct_case == "kein Kasus" else "required"),
        ]
        if related:
            forms.extend((
                ("present_du", related[ordinal - 1][0], "required_usage"),
                ("present_er", related[ordinal - 1][1], "required_usage"),
            ))
        if add_reflexive:
            is_reflexive = any(reflexive)
            forms.append(("verb_reflexive", "sich" if is_reflexive else "nicht",
                          "required" if is_reflexive else "optional_default"))
            if is_reflexive:
                forms.append(("verb_reflexive_case", "A", "required"))
        for key, form, policy in forms:
            accepted = form.split("|")
            if any(reflexive) and key in {"past", "participle_2_aux"}:
                accepted += [form.replace(" sich", "") for form in accepted]
            source.append({
                "key": f"{key}_use_{ordinal}", "answer": accepted[0],
                "accepted": accepted, "blankPolicy": policy,
            })
    return updated, source


def _meaning_options(sense, field, prompt, fallback):
    synonyms = sense.get("acceptedSynonyms")
    options = _options(
        sense.get("canonicalAnswer"), *_answers(field),
        *(synonyms if isinstance(synonyms, list) else []),
        prompt.get("cn") if not sense.get("canonicalAnswer") else "",
    ) or _options(fallback)
    chinese = [_chinese(option) for option in options]
    if not chinese:
        return []
    gloss = chinese[0]
    alternatives = [_options(*re.split(r"[；;、]", item)) for item in chinese]
    return _options(gloss, *chinese, *(item for group in alternatives for item in group))


def _regular(field):
    return str(field.get("blankPolicy", "")).startswith("optional_") or field.get("isRegularForm") is True


def _known(value):
    return bool(re.search(r"[^\W\d_]", value)) and value.lower() not in {"kein singular", "nur plural", "fehlend"}


def _article_and_lemma(note, entry, lookup, kind, raw):
    if kind != "noun":
        inflected = lookup.get("verb_infinitive", lookup.get("usage_form", lookup.get("word_form", {})))
        lemma = _answers(inflected) or _options(entry.get("lemma"), raw)
        return (lemma[0] if lemma else "", [], lemma)
    singular = _answers(lookup.get("singular", {}))
    both = re.fullmatch(r"der/die (\S+)", raw)
    if not singular and both and both[1] == _plain(entry.get("lemma")):
        # Nominalized adjectives share the same definite singular form.
        return raw, ["der", "die"], [both[1]]
    choices = [word for item in singular if _known(item) for word in _split(item)] or _split(raw)
    articles = []
    names = []
    for word in choices:
        match = ARTICLE_RE.match(word)
        if match:
            articles.append(match[1])
        names.append(match[2] if match else word)
    if not articles:
        gender = _plain(entry.get("gender")) or _plain(note.get("Gender"))
        articles = [ARTICLES[item] for item in re.split(r"\s*/\s*", gender) if item in ARTICLES]
    words = _options(*names)
    word = choices[0] if choices else ""
    if word and articles and not ARTICLE_RE.match(word):
        word = f"{articles[0]} {word}"
    return word, _options(*articles), words


def _split_features(note, lookup, kind, raw, note_key, ordinal, add):
    for name in (
        "genitive", "dative", "accusative", "declension_class", "present_ich", "present_du",
        "present_er", "present_wir", "present_ihr", "present_sie", "comparative", "superlative", "antonym",
    ):
        source = lookup.get(name, {})
        # Keep grammar tables available in Anki. Grading their bare headings from
        # an isolated word is useful only when the expected form is recorded.
        options = [
            form for option in _answers(source) for form in _split(option) if _known(form)
        ]
        add(name, options, _regular(source) or (name in {"genitive", "dative", "accusative"} and not source.get("blankPolicy")))
    for name in ("comparative", "superlative", "antonym"):
        if name not in lookup:
            add(name, _split(note.get(name.capitalize(), "")))
    plural = lookup.get("plural", {})
    plural_options = _answers(plural)
    if not plural_options:
        # A type's empty Plural field is unknown. An explicit no-plural marker is gradeable.
        raw_plural = note.get("Plural") or ""
        if "→" not in raw_plural:
            plural_options = _split(raw_plural)
        elif kind == "noun" and raw.startswith("der/die "):
            paired = [_plain(part.partition("→")[2]) for part in _split(raw_plural)]
            if len(set(paired)) == 1 and paired[0].startswith("die "):
                plural_options = paired[:1]
    plural_options = [
        form for item in plural_options for form in _split(item) if _known(form)
    ]
    if kind == "noun" and note_key.startswith("B1:"):
        plural_options = [_B1_SOURCE_PLURALS.get((note_key, p), p) for p in plural_options]
        corrected = _B1_AU_PLURALS.get(note_key[3:])
        if corrected:
            bad = "die " + corrected.replace("äu", "aü")
            plural_options = ["die " + corrected if p == bad else p for p in plural_options]
    if kind == "noun":
        if raw == "das Wiederhören" and plural_options == ["die -"]:
            plural_options = ["kein Plural"]
        if raw == "der/die Deutsche" and not plural_options and _plain(note.get("Word")) == "der/die Deutsche, -n":
            plural_options = ["die Deutschen"]
        if raw == "der Tee" and "die Tees" in plural_options:
            plural_options = [p for p in plural_options if p != "die Tees (品种时)"]
        if raw == "die Mittel" and "die Mittel" in plural_options:
            plural_options = [p for p in plural_options if p != "die Mittel (nur Plural)"]
        if note_key == "B1:Hend(e)l" and plural_options == ["die Hend(e)l"]:
            plural_options = ["die Hendl", "die Hendel"]
    if any(NO_PLURAL.fullmatch(option) for option in plural_options):
        plural_options = _options("kein Plural", *plural_options)
        add("plural", plural_options, True)
    else:
        # The old card accepts k/x for the everyday mass sense of Wasser.
        # Keep its attested count plurals and still require an explicit answer.
        if kind == "noun" and raw == "das Wasser" and "die Wässer" in plural_options:
            plural_options.append("kein Plural")
        add("plural", plural_options)

    reflexive = lookup.get("verb_reflexive", {})
    reflexive_forms = _answers(reflexive)
    add("reflexive", reflexive_forms, _regular(reflexive))
    reflexive_case = lookup.get("verb_reflexive_case", {})
    add("reflexive_case", _answers(reflexive_case), _regular(reflexive_case))
    if kind != "verb":
        return

    verb_class = _plain(note.get("VerbClass"))
    if re.search(r"(?<!不)可分", verb_class) and "不可分" not in verb_class:
        add("separable", ["trennbar"])
    elif "不可分" in verb_class:
        add("separable", ["untrennbar"])
    else:
        display = _plain(note.get("DisplayWord")) or raw
        if re.fullmatch(r"(?:sich )?[^\W\d_]+(?:/[^\W\d_]+)+", display):
            parts = [form.replace("/", "") for form in _answers(lookup.get("verb_infinitive", {}))]
            if display.removeprefix("sich ").replace("/", "") in parts:
                add("separable", ["trennbar"])

    past = lookup.get("past", {})
    past_options = [form for option in (_answers(past) or _split(note.get("Past"))) for form in _split(option)]
    combined = lookup.get("participle_2_aux", {})
    pairs = list(dict.fromkeys(pair for option in _answers(combined) for pair in _perfect_parts(option)))
    if not combined:
        aux = [value for value in _split(note.get("Auxiliary")) if value in {"haben", "sein"}]
        participles = [value for value in _split(note.get("Participle")) if _known(value)]
        pairs = [(auxiliary, participle) for auxiliary in aux for participle in participles]
        add("participle", participles)
        add("aux", aux)

    if note_key=="1787559372530:können:能够；会" and pairs==[("haben","können")]:
        # The standalone participle differs from the Ersatzinfinitiv.
        pairs=[("haben","gekonnt")]
    if note_key == "B1:senden" and ordinal == 2:
        past_options.append("sandte")
        pairs.append(("haben", "gesandt"))
    if note_key in {"B1:stehen", "B1:sitzen", "B1:liegen"}:
        participle = {"B1:stehen": "gestanden", "B1:sitzen": "gesessen", "B1:liegen": "gelegen"}[note_key]
        if ("haben", participle) in pairs:
            pairs.append(("sein", participle))
    if note_key == "B1:abhauen":
        pairs.extend((aux, "abgehaut") for aux, value in pairs.copy() if value == "abgehauen")
    if note_key == "B1:anwenden":
        past_options = ["wandte an", "wendete an"]
        pairs = [("haben", "angewandt"), ("haben", "angewendet")]

    add("preterite", past_options, _regular(past))
    optional = _regular(combined) or combined.get("blankPolicy") == "required_auxiliary"
    auxiliaries = _options(*(aux for aux, _ in pairs))
    participles = _options(*(participle for _, participle in pairs))
    independent = len(auxiliaries) * len(participles) == len(set(pairs))
    if independent:
        add("participle", participles, optional)
        add("aux", auxiliaries)
    add("perfect", [f"{aux} {participle}" for aux, participle in pairs], optional and independent)


def _constructions(source, lookup, senses, ordinal, sense_id, note, note_key, add):
    entries = _records(source.get("constructions"))
    linked = [entry for entry in entries if entry.get("senseId") == sense_id or entry.get("sense") == ordinal]
    fixed = [
        field for key, field in lookup.items()
        if re.fullmatch(r"fixed_pattern_\d+_preposition", key)
        and _scope_for_fixed(field, ordinal, senses, entries, note_key)
    ]
    pairs = list(dict.fromkeys(
        pair for item in fixed for option in _answers(item) for pair in _prep_pairs(option)
    ))
    if not pairs and len(senses) == 1 and not entries:
        for value in _split(note.get("Prepositions")):
            # Only extract explicit preposition + case from the fallback.
            if "+" in value:
                pairs.extend(_prep_pairs(value))
    constructors = [
        field for key, field in lookup.items()
        if key.startswith("construction_") and (
            not entries and len(senses) == 1 or any(entry.get("id") == key for entry in linked)
        )
    ]
    construction_options = _options(
        *(option for field in constructors for option in _answers(field)),
        *(entry.get("pattern") for entry in linked),
    )
    add("construction", construction_options, True)
    # A fixed pattern and its linked construction describe the same grammar target.
    linked_pairs = _prep_pairs(" / ".join(_plain(entry.get("pattern")) for entry in linked))
    if linked_pairs:
        pairs = linked_pairs
    if note_key == "B1:versinken" and ("in", "D") in pairs:
        pairs.append(("in", "A"))
    preps = _options(*(prep for prep, _ in pairs))
    cases = _options(*(case for _, case in pairs))
    case = lookup.get("preposition_case", {})
    direct = lookup.get("verb_case", {})
    if note_key == "B1:bleiben" and _case(_plain(direct.get("answer"))) == "N":
        # A nominal predicate is not a direct object.
        direct = {"answer": "kein Kasus", "blankPolicy": "optional_default"}
    if note_key == "B1:halten" and ordinal == 2:
        # "Der Zug hält" is intransitive. The note's shared A belongs to other senses.
        direct = {"answer": "kein Kasus", "blankPolicy": "optional_default"}
    if preps and len(preps) * len(cases) == len(set(pairs)):
        add("prep", preps)
        add("case", cases)
    elif pairs:
        add("prep_case", [f"{prep} + {case}" for prep, case in pairs])
    case_options = _answers(case)
    if not case_options and not direct and not pairs:
        case_options = _split(note.get("CaseGov"))
    case_options = [
        form for option in case_options for form in _split(option)
        if _case(form) in CASE_ALIASES or _case(form) == "D+A"
    ]
    add("case", case_options, _regular(case))
    direct_options = [_case(form) for option in _answers(direct) for form in _split(option)]
    if pairs or case_options:
        add("direct_case", direct_options, _regular(direct))
    else:
        add("case", direct_options, _regular(direct))


def _adapt_sense(note, grammar, lookup, source_senses, info, note_key, ordinal, prompt_source, fallback):
    sense_id = _plain(info.get("id")) or f"sense_{ordinal}"
    lexical_entries = _records(grammar.get("lexicalEntries"))
    entry = _matching_entry(lexical_entries, sense_id)
    raw = _plain(entry.get("display")) or _plain(note.get("Word") or note.get("Front"))
    pos_label = _plain(entry.get("partOfSpeech") or note.get("Type") or note.get("Kind"))
    kind = _kind(pos_label)
    if kind == "phrase" and lookup.get("singular"):
        kind = "noun"
    if kind == "phrase" and lookup.get("verb_infinitive"):
        kind = "verb"
    if note_key in {"B1:in Pension gehen/sein (D", "B1:in Rente gehen/sein", "B1:pensioniert werden/sein (D"}:
        phrase = _plain(entry.get("lemma"))
        if phrase and ordinal == 2:
            phrase = re.sub(r"\b(?:gehen|werden)$", "sein", phrase)
        if phrase:
            lookup["verb_infinitive"] = {"answer": phrase}
        for key in ("present_ich", "present_du", "present_er"):
            forms = _split(lookup.get(key, {}).get("answer"))
            if len(forms) == 2:
                lookup[key] = {**lookup[key], "answer": forms[ordinal - 1], "accepted": []}
    if raw.startswith("sich freuen") and note_key in {"B1:freuen", "A2:freuen"}:
        # The source reflexivity examples have different indexing from the two
        # semantic senses (expectation and reaction). Both senses are reflexive.
        lookup["verb_reflexive"] = {"answer": "sich"}
        lookup["verb_reflexive_case"] = {"answer": "A"}
        lookup["verb_case"] = {"answer": "kein Kasus", "blankPolicy": "optional_default"}

    word, articles, lemmas = _article_and_lemma(note, entry, lookup, kind, raw)
    if note_key == "B1:Hend(e)l" and lemmas == ["Hend(e)l"]:
        lemmas = ["Hendl", "Hendel"]
    if kind == "noun" and lemmas == ["(Schlag-)Obers"] and word == "das (Schlag-)Obers":
        lemmas = ["Schlagobers", "Obers"]
    meanings = _meaning_options(
        info, lookup.get(f"sense_meaning_{ordinal}", lookup.get("audio_meaning", {})),
        prompt_source, note.get("MeaningCN") or note.get("Back"),
    )
    if not word or not lemmas or not meanings:
        return None
    fields = {}
    optional = []

    def add(key, options, may_skip=False):
        clean = [option for option in _options(*options) if option not in {"—", "-", "–"} or key == "reflexive"]
        if not clean:
            return
        # Swiss standard spelling uses ss for ß. Offer only a whole-answer variant
        # of an attested form, with the German spelling remaining first.
        if key in {"lemma", "plural", "genitive", "dative", "accusative", "present_ich", "present_du",
                   "present_er", "preterite", "participle", "perfect", "comparative", "superlative"}:
            clean = _options(*clean, *(option.replace("ß", "ss") for option in clean if "ß" in option))
        fields[key] = _options(*fields.get(key, []), *clean)
        if may_skip and key not in optional:
            optional.append(key)

    add("lemma", lemmas)
    add("article", articles)
    add("meaning", meanings)
    _split_features(note, lookup, kind, raw, note_key, ordinal, add)
    _constructions(grammar, lookup, source_senses, ordinal, sense_id, note, note_key, add)

    example, translation = _example_pair(info, prompt_source, fallback)
    hint = _chinese(info.get("contextLabel") or note.get("HintCN"))
    plural_only = (kind == "noun" and word in fields.get("plural", []) and (
        _plain(lookup.get("singular", {}).get("answer")).lower() in {"kein singular", "—", "nur plural"}
        or word == "die Mittel" and "仅复数" in meanings[0]))
    return {
        "sense": sense_id, "word": word, "pos_label": pos_label, "prompt": meanings[0], "kind": kind, "fields": fields,
        **({"plural_only": True} if plural_only else {}),
        "example": example, "translation": translation, "hint": hint, "optional": optional,
        "audio": _media(note.get("Pronunciation") or note.get("Audio") or ""),
    }


# Only supplement a reviewed, explicitly stored pair missing from all original
# senses. Stable IDs keep progress independent from the order of the prompts.
_PATTERN_HINTS = {
    "anfangen mit D":"开始做某事", "anmelden bei D":"向某机构报名",
    "anmelden für A":"报名参加某项活动", "ausgeben für A":"为某物花钱",
    "bewerben bei D":"向某家公司申请", "erinnern an A":"回想起某事",
    "kümmern um A":"照顾某人、处理某事", "raten zu D":"建议某人做某事",
    "rechnen mit D":"预计、预料到某事", "schreiben an A":"写信给某人",
    "streiten mit D":"与某人争吵", "streiten über A":"为某个话题争吵",
    "tanzen mit D":"和某人跳舞", "treffen mit D":"与某人相约见面",
    "unterhalten über A":"谈论某个话题", "vergleichen mit D":"与另一事物比较",
    "ausgehen von D":"以某事为出发点、假定", "bemühen um A":"努力争取某物",
    "einigen auf A":"就某个方案达成一致", "einstellen auf A":"为某事做好心理准备",
    "eintragen in A":"填入某份名单", "fürchten vor D":"对某事感到害怕",
    "halten von D":"对某人或某事有何看法", "informieren über A":"了解某个话题",
    "spielen mit D":"与某人一起玩", "tauschen gegen A":"用某物换取另一物",
    "trennen von D":"与某人分手、分离", "zwingen zu D":"迫使某人做某事",
}

def _supplement_patterns(items,source):
    if not items or items[0]["kind"]!="verb":return
    first=items[0]
    lemma=first["fields"].get("lemma",[""])[0].removeprefix("sich ").replace("/","")
    pairs={pair for field in source if re.fullmatch(r"fixed_pattern_\d+_preposition",field.get("key",""))
           for pair in _prep_pairs(_plain(field.get("answer")))}
    for item in items:
        f=item["fields"]
        pairs.difference_update((p,c) for p in f.get("prep",[]) for c in f.get("case",[]))
        for value in f.get("prep_case",[]):pairs.difference_update(_prep_pairs(value))
    for prep,case in sorted(pairs):
        hint=_PATTERN_HINTS.get(f"{lemma} {prep} {case}")
        if not hint:continue
        items.append(dict(first,sense=f"pattern_{prep}_{case}",prompt="搭配 · "+hint,
                          fields={"lemma":first["fields"]["lemma"],"prep":[prep],"case":[case]},
                          optional=[],hint="",example="",translation=""))

def adapt(fields: dict[str, str]) -> list[dict]:
    """Build independently trainable senses without altering their source note."""
    grammar = _json(fields.get("GrammarQuizData"))
    quiz = _json(fields.get("QuizData"))
    note_key = _plain(quiz.get("key"))
    source = _records(grammar.get("fields"))
    senses = _records(grammar.get("senses"))
    alternate_prompts = next((
        items for key in ("sensePrompts", "homographPrompts", "usagePrompts")
        if (items := _records(grammar.get(key)))
    ), [])
    if not senses:
        senses = [{"canonicalAnswer": item.get("cn")} for item in alternate_prompts] or [{}]
    senses, source = _template_uses(note_key, senses, source)
    examples = _Text(fields.get("ExampleBilingual") or fields.get("SenseDetails") or "").examples
    items = []
    for ordinal, sense in enumerate(senses, 1):
        prompt = alternate_prompts[ordinal - 1] if ordinal <= len(alternate_prompts) else {}
        # A plain bilingual list can safely backfill only a single sense or an
        # explicit one-to-one list. A learner may have fewer examples than senses.
        fallback = (
            examples[ordinal - 1]
            if examples and (len(senses) == 1 or len(examples) == len(senses)) else {}
        )
        item = _adapt_sense(
            fields, grammar, _field_lookup(source, ordinal), senses, sense, note_key,
            ordinal, prompt, fallback,
        )
        if item:
            if len(senses)==1 and len(examples)>1:
                item["example_translations"]={pair["de"]:pair["cn"] for pair in examples[:8] if pair.get("de") and pair.get("cn")}
                item["audio_examples"]=[pair["de"] for pair in examples if pair.get("de")][:8]
            items.append(item)
    _supplement_patterns(items,source)
    if len(items)>1:
        from .colours import annotate
        annotate(items,grammar.get("usageGroups"))
    owners = {}
    for item in items:
        item["shared"] = {}
        for key, options in item["fields"].items():
            # Sharing is scoped to one note and matching tense forms or the same
            # fixed-preposition target. Direct and prepositional cases stay separate.
            if key not in {"preterite", "participle", "aux", "perfect", "prep", "case", "prep_case"}:
                continue
            prep = item["fields"].get("prep", []) if key == "case" else []
            if key == "case" and not prep:
                continue
            signature = (key, frozenset(options), frozenset(prep), key in item["optional"])
            owner = owners.setdefault(signature, item["sense"])
            if owner != item["sense"]:
                item["shared"][key] = owner
    return items


def _normal(key, value):
    value = _space(value)
    if key in {"text","order","transfer","usage"}:
        value=value.replace("...","…")
    if key in {"case", "direct_case", "reflexive_case"}:
        return _case(value)
    if key == "aux":
        return AUX_ALIASES.get(value.lower(), value)
    if key == "perfect":
        aux, sep, participle = value.partition(" ")
        if sep and aux.lower() in AUX_ALIASES:
            value = f"{AUX_ALIASES[aux.lower()]} {participle}"
    if key == "reflexive":
        return _aliases(value, REFLEXIVE_ALIASES)
    if key == "separable":
        return _aliases(value, SEPARABLE_ALIASES)
    if key == "declension_class":
        return _aliases(value, DECLENSION_ALIASES)
    if key == "plural" and NO_PLURAL.fullmatch(value):
        return "kein Plural"
    if key in {"meaning", "recognize"}:
        return re.sub(r"[。！？.!?]+$", "", value).strip()
    if key == "prep_case":
        pairs = _prep_pairs(value)
        if len(pairs) == 1:
            prep, case = pairs[0]
            if re.fullmatch(r"[^\W\d_]+(?:\s*\+\s*|\s+)[^\W\d_]+\.?", value):
                return f"{prep} + {case}"
    return value


FIELD_ERRORS = {
    "article": "article", "plural": "plural", "prep": "preposition", "prep_case": "preposition_case",
    "case": "case", "direct_case": "case", "reflexive_case": "case", "aux": "auxiliary",
    "participle": "participle", "preterite": "conjugation", "perfect": "perfect",
    "separable": "separability", "reflexive": "reflexivity", "declension_class": "declension",
    "genitive": "declension", "dative": "declension", "accusative": "declension",
    "meaning": "meaning", "construction": "construction",
}


def _wrong_answer(key, actual, answer):
    if key == "perfect":
        aux, _, participle = actual.partition(" ")
        expected_aux, _, expected_participle = answer.partition(" ")
        if aux != expected_aux and participle == expected_participle:
            return "auxiliary"
        if aux == expected_aux and participle != expected_participle:
            return "participle"
    if key == "prep_case":
        actual_prep, _, actual_case = actual.partition(" + ")
        expected_prep, _, expected_case = answer.partition(" + ")
        if actual_prep == expected_prep and actual_case != expected_case:
            return "case"
        if actual_case and actual_case == expected_case and actual_prep != expected_prep:
            return "preposition"
    if key not in {"meaning", "recognize"} and actual.lower() == answer.lower():
        return "capitalization"
    if key in {"lemma", "plural", "cloze", "dictation", "listen"}:
        def without_diaeresis(value):
            return unicodedata.normalize("NFC", unicodedata.normalize("NFD", value).replace("\u0308", ""))
        if without_diaeresis(actual) == without_diaeresis(answer):
            return "umlaut"
        if actual.replace("ß", "ss") == answer.replace("ß", "ss"):
            return "eszett"
    if actual.split() != answer.split() and sorted(actual.split()) == sorted(answer.split()):
        return "word_order"
    return FIELD_ERRORS.get(key, "conjugation" if key.startswith("present_") else "spelling")


def _regional(key, expected, match):
    if "ß" in match:
        return ""
    if "ß" in expected and match == expected.replace("ß", "ss"):
        return "瑞士标准德语"
    if (key, expected, match) in {
        ("preterite", "sendete", "sandte"),
        ("participle", "gesendet", "gesandt"),
        ("perfect", "haben gesendet", "haben gesandt"),
    }:
        return "瑞士"
    if key == "perfect" and expected in {"haben gelegen", "haben gestanden", "haben gesessen"}:
        if match == expected.replace("haben", "sein", 1):
            return "德国南部、奥地利、瑞士"
    if key in {"participle", "perfect"} and expected.endswith("abgehauen") and match.endswith("abgehaut"):
        return "德国巴伐利亚、奥地利"
    return ""


def grade(key: str, given: str, options: list[str]) -> dict:
    """Compare a single, deterministic exercise answer to its allowed target forms."""
    source = _options(*options)
    expected = source[0] if source else ""
    actual = _normal(key, given)
    candidates = [(option, _normal(key, option)) for option in source]
    match = next((option for option, canonical in candidates if actual == canonical), "")
    skipped = not actual and key == "plural" and _normal(key, expected) == "kein Plural"
    if match or skipped:
        result = {"correct": True, "expected": expected, "error": "", "matched": match, "diff": [], "skipped": skipped}
        if match and (region := _regional(key, expected, match)):
            result["region"] = region
        return result
    if not source or not actual:
        return {
            "correct": False, "expected": expected,
            "error": "missing" if source else "unavailable", "matched": "", "diff": [], "skipped": False,
        }
    closest = max(candidates, key=lambda pair: SequenceMatcher(None, actual, pair[1], autojunk=False).ratio())
    expected, answer = closest
    diff = [
        {"kind": tag, "given": actual[i:j], "expected": answer[k:l], "start": i, "end": j}
        for tag, i, j, k, l in SequenceMatcher(None, actual, answer, autojunk=False).get_opcodes()
        if tag != "equal"
    ]
    return {
        "correct": False, "expected": expected, "error": _wrong_answer(key, actual, answer),
        "matched": "", "diff": diff, "skipped": False,
    }

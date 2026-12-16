"""Anki project §05. Group cues on the front, lexical colours on the back."""
from html import escape
from difflib import SequenceMatcher
import re

BASE={"der":"#F6B94C","die":"#4C91D3","das":"#34836F","plural":"#9876D0",
      "verb":"#3BB887","adj":"#E84393","reflexive":"#6D28D9"}
GROUPS=(("#0D3E68","#0D6858","#681C0D","#683E0D","#680D33","#42680D"),
        ("#CDE4F9","#CDF9F1","#F9D4CD","#F9E4CD","#F9CDDF","#E7F9CD"))
FRONT=({"verb":"#3BB887","adj":"#E84393","noun":"#202124"},
       {"verb":"#A5E4C8","adj":"#E84393","noun":"#F3F4F6"})

def theme_ink(tone,dark):
    return {BASE["verb"]:"#A5E4C8", BASE["das"]:"#3BB887"}.get(tone,tone) if dark else tone

def plural_html(u,value,dark=False):
    lemma=(u["fields"].get("lemma") or [""])[0]
    match=re.fullmatch(r"((?:die|den|der) +)?([A-ZÄÖÜ][^ ]*)",value)
    if not match or not lemma or u.get("plural_only") or not lexical(u):
        return span(value,BASE["plural"],dark)
    prefix,word=match.groups()
    text=escape(prefix or "")
    for tag,_,_,a,b in SequenceMatcher(None,lemma,word,autojunk=False).get_opcodes():
        if a!=b:
            text+=escape(word[a:b]) if tag=="equal" else span(word[a:b],BASE["plural"],dark)
    return f'<span style="color:{theme_ink(lexical(u),dark)};font-weight:700">{text}</span>'

def annotate(items, tags):
    seen={}
    for i,u in enumerate(items,1):
        f=u["fields"]
        key=("id",i)
        if isinstance(tags,dict) and str(i) in tags:
            key=("tag",str(tags[str(i)]))
        elif u["kind"]=="verb" and f.get("preterite") and f.get("participle"):
            key=("forms",f["preterite"][0],f["participle"][0])
        u["colour_group"]=seen.setdefault(key,len(seen))
        u["usage_number"]=i
    genders={tuple(u["fields"].get("article",[])) for u in items if u["kind"]=="noun"}
    if len(genders)>1:
        for u in items:
            if u["kind"]=="noun":u["mixed_gender"]=True

def lexical(u,k=""):
    kind=u.get("kind")
    if k=="plural" or u.get("plural_only"):return BASE["plural"]
    if k=="reflexive":return BASE[k]
    if kind=="noun":
        articles=u["fields"].get("article",[])
        return BASE.get(articles[0]) if len(articles)==1 else None
    return BASE.get(kind)

def group(u,dark,back=False):
    if back:
        colour=lexical(u)
        if not colour:return GROUPS[dark][0]
        if not dark or not u.get("mixed_gender"):return theme_ink(colour,dark)
        return "#"+"".join(f"{round(int(colour[i:i+2],16)*.4+153):02X}" for i in (1,3,5))
    return GROUPS[dark][u.get("colour_group",0)%6]

def span(value,colour,dark=False):
    safe=escape(str(value))
    if not colour:return safe
    return f'<span style="color:{theme_ink(colour,dark)};font-weight:700">{safe}</span>'

def question(u,prompt,n,multi,dark):
    kind=u.get("kind")
    tone=FRONT[dark].get(kind)
    if not multi and not (kind in ("verb","adj") and u.get("usage_number")):return span(prompt,tone)
    title=span(f'用法 {u.get("usage_number",n)}　{prompt}',group(u,dark))
    if kind in ("verb","adj"):title+="　"+span(prompt,tone)
    return title

def headword(u,dark):
    articles=u["fields"].get("article",[])
    if len(articles)>1 and u.get("kind")=="noun" and not u.get("plural_only"):
        return " / ".join(span(a+" "+u["fields"]["lemma"][0],BASE.get(a),dark) for a in articles)
    return span(u["word"],lexical(u),dark)


def example_html(sentence,unit,dark=False):
    """Match whole German forms only. Never modify speech or source text."""
    import re
    fields=unit.get("fields",{})
    forms={}
    split=[]
    kind=unit.get("kind")
    for key,options in fields.items():
        if key not in {"lemma","plural","genitive","dative","accusative","comparative","superlative","preterite","participle"} and not key.startswith("present_"):
            continue
        for raw in options:
            word=raw.strip()
            if kind=="noun":
                word=re.sub(r"^(?:der|die|das|dem|den|des) ","",word)
                if word=="kein Plural":continue
            if kind=="verb":
                word=re.sub(r"^(?:ich|du|er|sie|es|wir|ihr|sich) ","",word).replace("/","")
                bits=word.split()
                if len(bits)>1 and any(x.removeprefix("sich ").replace("/","").startswith(bits[-1]) for x in fields.get("lemma",[])):
                    split.append((bits[0],bits[-1]))
                    forms[bits[-1]+bits[0]]=lexical(unit)
                    continue
            if not word:continue
            forms.setdefault(word,lexical(unit,"plural" if key=="plural" else ""))
            if kind=="adj" and key in ("lemma","comparative") and word.isalpha():
                for ending in ("e","en","em","er","es"):
                    forms[word.removesuffix("e")+ending]=BASE["adj"]
    hits={}
    def mark(m,tone):
        hits.setdefault(m.span(),tone)
    for word,tone in forms.items():
        for match in re.finditer(r"(?<![\w-])"+re.escape(word)+r"(?![\w-])",sentence,re.I):
            mark(match,tone)
    for root,prefix in split:
        for match in re.finditer(r"\b"+re.escape(root)+r"\b",sentence,re.I):
            end=re.search(r"\b"+re.escape(prefix)+r"\b(?=\s*(?:[.,;:!?]|$))",sentence[match.end():],re.I)
            if end and not re.search(r"[.,;:!?]",sentence[match.end():match.end()+end.start()]):
                mark(match,BASE["verb"])
                hits[(match.end()+end.start(),match.end()+end.end())]=BASE["verb"]
    out=[]
    cursor=0
    for (a,b),tone in sorted(hits.items(),key=lambda pair:(pair[0][0],-pair[0][1])):
        if a<cursor:continue
        if tone==BASE["plural"] and kind=="noun":
            out.extend([escape(sentence[cursor:a]),plural_html(unit,sentence[a:b],dark)])
            cursor=b
            continue
        tone=theme_ink(tone or "#087264",dark)
        rgb=[int(tone[i:i+2],16) for i in (1,3,5)]
        bg="#"+"".join(f"{round(x*.12+224):02x}" for x in rgb)
        if dark:
            bg="#"+"".join(f"{round(x*.24+33):02x}" for x in rgb)

        out.extend([escape(sentence[cursor:a]),f'<span style="color:{tone};background-color:{bg};font-weight:700">{escape(sentence[a:b])}</span>'])
        cursor=b
    return "".join(out)+escape(sentence[cursor:])

def grammar_tags(unit):
    import re
    kind=unit.get("kind")
    f=unit.get("fields",{})
    word=unit.get("word","").lower()
    names={"noun":"名词","verb":"动词","adj":"形容词","adv":"副词","prep":"介词","conj":"连接词",
           "pronoun":"代词","numeral":"数词","stem":"词干","prefix":"前缀","phrase":"短语"}
    raw=unit.get("pos_label","") or names.get(kind,"")
    tags=[names.get(x.strip(),x.strip()).replace("连词","连接词") for x in re.split(r"[/／；与]",raw) if x.strip()]
    if kind=="verb":
        sep={"trennbar":"可分动词","untrennbar":"不可分动词"}.get(next(iter(f.get("separable",[])),None))
        tags=[sep] if sep else ["动词"]
        if "sich" in f.get("reflexive",[]) or (not f.get("reflexive") and word.startswith("sich ")):
            case=next(iter(f.get("reflexive_case",[])),"")
            tags.append("反身动词"+{"A":" · sich + Akk.","D":" · sich + Dat."}.get(case,""))
        if word in ("dürfen","können","mögen","müssen","sollen","wollen"):tags.append("情态动词")
        if "助动词" in raw:tags.append("助动词")
    if kind=="noun" and unit.get("plural_only"):tags.append("仅复数")
    if word in {"dass","ob","weil","wenn","obwohl","bevor","nachdem","sobald","solange","sodass","falls","indem","als ob"} or (word=="als" and "当" in unit.get("prompt","")):
        tags.append("从句引导词")
    if word in {"damit","seitdem","während","bis","seit","da","wie"} and "连接词" in tags:
        tags.append("可引导从句")
    if word in {"und","oder","aber","denn","sondern"} and "连接词" in tags:
        tags[tags.index("连接词")]="并列连接词"
    if word=="denn" and "语气词" in unit.get("prompt",""):tags.append("小品词")
    if word=="schließlich":tags=["副词"]
    return tuple(dict.fromkeys(tags))

def present_html(u,value,dark=False):
    lemma=(u["fields"].get("lemma") or [""])[0].removeprefix("sich ")
    root,_,prefix=value.partition(" ")
    if prefix and lemma.startswith(prefix):lemma=lemma[len(prefix):]
    stem=lemma.removesuffix("en")
    match=re.match(r"([^aeiouäöü]*)(au|[aeiouäöü])",stem)
    if match:
        start=match.start(2)
        for vowel in {"a":["ä"],"au":["äu"],"e":["ie","i"],"o":["ö"]}.get(match[2],[]):
            if root.startswith(match[1]+vowel):
                return span(root[:start],BASE["verb"],dark)+span(vowel,"#FF9696")+span(value[start+len(vowel):],BASE["verb"],dark)
    return span(value,BASE["verb"],dark)

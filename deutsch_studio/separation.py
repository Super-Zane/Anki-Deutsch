"""Vocabulary-only rendering for the two existing templates; never edit a note type."""
import importlib
import sys

from .anki_adapter import MODELS
from .fields import _B1_AU_PLURALS, _B1_SOURCE_PLURALS, _json

# This style lives in the current question only. The selectors stay inside
# the existing A2/B1 root and leave Anki's controls and other decks alone.
FOCUS_STYLE = """
<style id="ds-noun-focus">
#a2-shell :is(input:not([type=hidden]), textarea, [contenteditable=true]):focus {
  outline: 3px solid #09766a !important;
  outline-offset: 2px !important;
  box-shadow: 0 0 0 5px rgba(9,118,106,.10) !important;
  scroll-margin-block: 48px;
}
#a2-shell .grammar-fill-item:focus-within > :is(.b1-field-title,span:first-child) {
  color: #00695e !important;
  text-decoration: underline !important;
  text-underline-offset: 4px;
}
:is(.nightMode,.night_mode) #a2-shell :is(input,textarea,[contenteditable=true]):focus {
  outline-color: #80e4ce !important;
}
:is(.nightMode,.night_mode) #a2-shell .grammar-fill-item:focus-within > :is(.b1-field-title,span:first-child) {
  color: #80e4ce !important;
}
</style>
"""


def reference_forms(text, note):
    """Only replace exact original reference fragments, never typed answers."""
    if "Plural" not in note or "QuizData" not in note:
        return text
    key = _json(note["QuizData"]).get("key")
    if not isinstance(key,str) or not key.startswith("B1:"):
        return text
    plural = note["Plural"]
    corrected = _B1_AU_PLURALS.get(key[3:])
    if corrected:
        old, new = corrected.replace("äu","aü"), corrected
    elif (key,plural) in _B1_SOURCE_PLURALS:
        old, new = plural, _B1_SOURCE_PLURALS[key,plural]
    else:
        return text
    if old not in plural:
        return text
    for name in ("GrammarQuizData","DeclensionTable"):
        raw = note[name] if name in note else ""
        if raw and old in raw:
            text = text.replace(raw,raw.replace(old,new),1)
    row = '<th>复数</th><td class="speak-field">'+plural+'</td>'
    return text.replace(row,row.replace(old,new),1)

def separate(text,answer=False):
    if answer:
        return (text.replace("var practice=state.b1Practice;", """var practice=state.b1Practice;
      if(practice && Array.isArray(practice.exercises)){
        practice.exercises=practice.exercises.filter(function(x){
          return x.kind!=='production' && x.kind!=='translation' && x.grading!=='semantic';
        });
        if(!practice.exercises.length)practice=null;
      }""",1)
              .replace(" · ÖSD B1 搭配与复合句表达"," · 固定搭配")
              .replace("造句单独纠错，不影响单词评分。","")
              .replace("继续保持；下次可尝试展开 B1 复合句造句强化输出。","继续保持。"))
    # Preserve the optional curated gap drills, the real lexical form inputs
    # and their order. Remove only the generated sentence UI and its callback.
    left=text.find("  var box=document.createElement('details');\n  box.className='b1-practice'")
    body=text.find("    exContainer.textContent='';",left)
    tail=text.find("  // Receive AI-prefetched",body)
    end=text.find("  root.appendChild(box);",tail)
    if 0<=left<body<tail<end and "x.grading!=='semantic'" in text[:left]:
        text=text[:left]+"""  var box=document.createElement('details');
  box.className='b1-practice b1-practice-curated';
  box.open=true;
  var title=document.createElement('summary');
  title.textContent='固定搭配';
  box.appendChild(title);
  var exContainer=document.createElement('div');
  exContainer.className='b1-exercise-list';
  box.appendChild(exContainer);
  function renderPracticeList(){
"""+text[body:tail]+"""  window.__b1ApplyGeneratedPool=null;
  if(state.b1Practice.exercises.length) root.appendChild(box);
"""+text[end+len("  root.appendChild(box);"):]
    elif "__b1ApplyGeneratedPool" in text:
        # Unknown future template. Avoid touching lexical form inputs.
        text=text.replace("window.__b1ApplyGeneratedPool=function(payload){",
                          "window.__b1ApplyGeneratedPool=function(payload){return;")
        text+="<style>.b1-practice{display:none!important}</style>"
    return (text.replace("retrySentence=activeB1.includes('@sentence');","retrySentence=false;")
            .replace("try{pycmd('b1ai:pool:'+state.key);}catch(e){}","")
            .replace("下方造句选做。","").replace("，造句选做。","。")
            .replace("上次造句或翻译有误，可展开下方练习再试一次。",""))

class Separation:
    """Reversible runtime adapter. No config writes to the existing coach.
    Leave audit, translations, pronunciation, spelling and rating hooks alone.
    """
    def __init__(self,main):
        self.main=main
        self.saved=[]
        self.enabled=False

    def _replace(self,obj,key,fn):
        old=getattr(obj,key,None)
        if not callable(old):return
        self.saved.append((obj,key,old,fn))
        setattr(obj,key,fn)

    def attach(self):
        if self.enabled:return
        self.enabled=True
        coach=sys.modules.get("b1_ai_coach")
        if not coach:return
        # The legacy plug-in resolves these symbols dynamically from its own
        # module. Suppress both cached and newly generated sentence exercises.
        self._replace(coach,"ready_pool",lambda *a,**kw:[])
        self._replace(coach,"_prefetch_one_card",lambda *a,**kw:None)
        try:
            tasks=importlib.import_module(coach.__name__+".daily_tasks")
        except ImportError:
            return
        self._replace(tasks,"prepare",lambda *a,**kw:None)

    def detach(self):
        self.enabled=False
        for obj,key,old,fn in reversed(self.saved):
            if getattr(obj,key,None) is fn:
                setattr(obj,key,old)
        self.saved.clear()

    def render(self,text,card,kind):
        if not self.enabled or kind not in ("reviewQuestion","reviewAnswer"):return text
        try:
            note=card.note()
            deck=MODELS.get(note.note_type()["name"])
            if deck:
                text=separate(text,kind=="reviewAnswer")
                if deck=="B1":
                    text=reference_forms(text,note)
                if kind=="reviewQuestion" and 'id="a2-shell"' in text and 'id="ds-noun-focus"' not in text:
                    text+=FOCUS_STYLE
                return text
        except (KeyError,RuntimeError,AttributeError):
            pass
        return text

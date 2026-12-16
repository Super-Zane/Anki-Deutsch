"""Qt-only practice surface. The native card templates remain untouched."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime,date
from difflib import SequenceMatcher
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from PyQt6.QtCore import Qt,QTimer
from PyQt6.QtGui import QKeySequence,QShortcut
from PyQt6.QtWidgets import (QApplication,QComboBox,QDialog,QFrame,QGridLayout,
    QHBoxLayout,QLabel,QLineEdit,QProgressBar,QPushButton,QScrollArea,QSpinBox,
    QVBoxLayout,QWidget,QMessageBox,QSizePolicy,QPlainTextEdit,QInputDialog)
from aqt.operations import QueryOp,CollectionOp

from .anki_adapter import catalog,dashboard,native_question,commit_native,B1,A2
from .audio import Audio
from .entry import Entry
from . import colours as ink
from .noun_input import components
from .bridge import config,judge,make_request
from .time_ui import ClockUI,show_report
from .engine import Sprint,LABEL,STAGES,stage,identity,clean_prompt,day_at
from .knowledge import DECK
from .provider import Provider
from .settings_ui import SettingsDialog
from .state import uid,dump

PHASE={"new":"新卡","review":"复习","rest":"休息","complete":"完成","pending":"待开始","unknown":"待连接"}
MODES=[("考前冲刺","sprint"),("自适应混合","mixed"),("完整拼写","spell"),("听写","listen"),
       ("错题强化","weak"),("德译中","meaning"),("语境填空","usage"),
       ("语序重组","order"),("固定搭配","prep"),("语法与句型","grammar"),("口语句型","speaking")]
ERROR={"missing":"未填","capitalization":"大小写","umlaut":"变音符号","spelling":"拼写",
       "article":"冠词","case":"格","plural":"复数","aux":"助动词","auxiliary":"助动词",
       "preposition":"介词","conjugation":"变位","word_order":"语序","meaning":"词义",
       "participle":"分词","eszett":"ß","prep":"介词","verb_form":"动词形式"}

def pretty_error(e):
    return ERROR.get(e,LABEL.get(e,e))

def label(text,role="body",rich=False):
    w=QLabel()
    w.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    w.setObjectName(role)
    w.setText(str(text))
    return w

def button(text,fn,role="action",tab=True):
    b=QPushButton(text)
    b.setObjectName(role)
    b.setAutoDefault(False)
    b.setDefault(False)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if not tab:b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.clicked.connect(lambda checked=False:fn())
    return b

def row(*widgets):
    group=QHBoxLayout()
    group.setSpacing(10)
    for w in widgets:
        if w is None:group.addStretch()
        else:
            if isinstance(w,QLabel) and len(w.text())<46:
                w.setWordWrap(False)
            group.addWidget(w)
    return group

def panel():
    f=QFrame()
    f.setObjectName("panel")
    v=QVBoxLayout(f)
    v.setContentsMargins(22,19,22,20)
    v.setSpacing(12)
    return f,v

def diff(given,expected):
    left=[];right=[]
    for op,i,j,k,l in SequenceMatcher(None,given,expected,autojunk=False).get_opcodes():
        a,b=escape(given[i:j]),escape(expected[k:l])
        if op=="equal":left.append(a);right.append(b)
        else:
            left.append('<span style="background-color:#ffddd7;color:#8b211a"><b>'+ a+'</b></span>')
            right.append('<span style="background-color:#c4f3df;color:#14533e"><b>'+ b+'</b></span>')
    return "你的答案　"+("".join(left) if given else "未填")+"　→　正确答案　"+"".join(right)

class Studio(QDialog):
    def __init__(self,owner):
        super().__init__(owner.main)
        self.owner=owner
        self.main=owner.main
        self.db=owner.db
        self.cfg=config(self.db)
        self.setWindowTitle("Deutsch Studio · 德语冲刺")
        # On macOS a window-modal dialog becomes an attached sheet.
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint |
                            Qt.WindowType.WindowCloseButtonHint | Qt.WindowType.WindowMaximizeButtonHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.zoom_percent=100
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(834,740)
        self.setMinimumSize(620,500)
        self.setObjectName("Studio")
        self.page=""
        self.generation=0
        self.info={}
        self.engine=Sprint(self.db,self.cfg)
        self.audio=Audio(self,Path(owner.profile)/"collection.media")
        self.advance=QTimer(self)
        self.advance.setSingleShot(True)
        self.advance.timeout.connect(self.next)
        self.save_timer=QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self.persist)
        self.locked=False
        self.alive=True
        self.native=False
        self.q=None
        self.inputs={}
        self.stats={}
        self.shortcuts=[]
        self.word_clock=ClockUI(self,owner)
        self.theme()
        root=QVBoxLayout(self)
        root.setContentsMargins(24,20,24,17)
        root.setSpacing(12)
        self.logo=button("DEUTSCH  /  STUDIO",self.pause,"brand",False)
        self.header=row(self.logo,None,button("诊断",self.diagnostics,"link",False),button("设置",self.settings,"link",False))
        self.maximize_button=button("最大化",self.toggle_maximized,"link",False)
        self.maximize_button.setToolTip("最大化或还原　⌘+ 放大　⌘− 缩小　⌘0 还原")
        self.header.addWidget(self.maximize_button)
        root.addLayout(self.header)
        self.scroll=QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        root.addWidget(self.scroll,1)
        self.footer=label("","muted")
        root.addWidget(self.footer)
        for key in ("Ctrl+=","Ctrl++","Ctrl+Shift+="):
            self.bind(key,lambda:self.zoom(10))
        self.bind("Ctrl+-",lambda:self.zoom(-10))
        self.bind("Ctrl+0",lambda:self.zoom(0))
        self.bind("Ctrl+Z",self.undo)
        self.bind("Ctrl+H",self.hint)
        self.bind("Ctrl+J",self.skip)
        self.bind("Ctrl+1",self.play)
        for digit in range(2,10):
            self.bind(f"Ctrl+{digit}",lambda n=digit:self.play(True,n-2))
        for key in ("Ctrl+`","Ctrl+·"):
            self.bind(key,self.cycle_sentence)
        self.bind("F1",self.hint)
        self.bind("F3",self.skip)
        self.bind("F4",self.undo)
        self.bind("F5",self.pause)
        self.home()

    def theme(self):
        palette=self.main.palette()
        dark=palette.window().color().lightness()<125
        bg=palette.window().color().name()
        paper=palette.base().color().name()
        text=palette.text().color().name()
        accent=palette.highlight().color().name()
        on_accent=palette.highlightedText().color().name()
        def blend(a,b,weight):
            return "#"+"".join(f"{round(int(a[i:i+2],16)*weight+int(b[i:i+2],16)*(1-weight)):02x}" for i in (1,3,5))
        if not dark:
            bg,paper,text,accent,on_accent="#f6f7fb","#ffffff","#17375e","#235da9","#ffffff"
        example,summary,summary_text,mistake=(
            ("#202f44","#392f21","#ffda95","#422727") if dark else
            ("#eef5ff","#fff7e8","#82500b","#fff3f1"))
        muted=blend(text,paper,.72)
        border=blend(text,paper,.24) if dark else "#e5e7eb"
        hover=blend(accent,paper,.14)
        tint=blend(accent,paper,.09)
        focus=blend(accent,text,.66)
        good,bad=("#75dbc2","#ffac9e") if dark else ("#087264","#ae392d")
        self.good,self.bad=good,bad
        self.dark=dark
        css=f"""
        QDialog#Studio, QScrollArea, QScrollArea > QWidget > QWidget {{ background:{bg}; }}
        QLabel, QCheckBox, QGroupBox {{color:{text};font-size:14px;background:transparent;}}
        QLabel#muted {{color:{muted};font-size:13px;}}
        QLabel#title {{font-size:26px;font-weight:700;color:{text};}}
        QLabel#headline {{font-size:20px;font-weight:650;color:{text};}}
        QLabel#eyebrow {{font-size:13px;color:{focus};font-weight:650;}}
        QLabel#good {{color:{good};font-size:18px;font-weight:650;}}
        QLabel#bad {{color:{bad};font-size:18px;font-weight:650;}}
        QFrame#panel {{background:{paper};border:1px solid {border};border-radius:18px;}}
        QFrame#examples {{background:{example};border:1px solid {blend(accent,paper,.27)};border-radius:16px;}}
        QLabel#forms {{background:{tint};color:{text};font-size:14px;padding:7px 10px;border-radius:8px;}}
        QLabel#correction {{background:{mistake};border-left:3px solid {bad};padding:5px 9px;border-radius:5px;font-size:15px;}}
        QLabel#topic {{color:{focus};font-size:13px;font-weight:650;padding:4px 9px;border-radius:9px;background:{tint};}}
        QPushButton {{color:{text};font-weight:550;font-size:14px;border:1px solid {border};background:{paper};padding:10px 15px;border-radius:11px;}}
        QPushButton:hover {{background:{hover};}}
        QPushButton:disabled {{color:{muted};}}
        QPushButton:focus {{border:2px solid {focus};padding:9px 14px;}}
        QPushButton#primary {{background:{accent};color:{on_accent};border:1px solid {accent};font-weight:650;padding:12px 18px;}}
        QPushButton#primary:hover {{background:{blend(accent,on_accent,.88)};}}
        QPushButton#danger {{color:{bad};}}
        QPushButton#link,QPushButton#brand {{border:none;background:transparent;padding:5px 8px;color:{muted};}}
        QPushButton#brand {{font-size:14px;letter-spacing:1.5px;color:{text};font-weight:750;}}
        QLineEdit, QComboBox, QSpinBox,QPlainTextEdit {{color:{text};font-size:16px;padding:8px 10px;border:1px solid {border};border-radius:9px;background:{paper};}}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{border:2px solid {focus};padding:7px 9px;}}
        QPlainTextEdit:focus {{border:2px solid {focus};padding:7px 9px;background:{tint};}}
        QLineEdit#answerLine, QLineEdit#nounLine {{background:{bg};border:2px solid transparent;border-radius:17px;padding:8px 14px;}}
        QLineEdit#nounLine {{font-size:20px;font-weight:550;padding:11px 17px;border-radius:22px;}}
        QLineEdit#answerLine:focus, QLineEdit#nounLine:focus {{border-color:{focus};background:{tint};}}
        QLabel#fieldLabel {{font-weight:600;color:{muted};padding:5px 10px;border:none;border-radius:11px;}}
        QLabel#fieldLabel[current="true"] {{color:{focus};background:{tint};}}
        QLabel#grammarTag {{background:{tint};color:{focus};font-size:13px;font-weight:600;padding:4px 8px;border-radius:6px;}}
        QLabel#sentence {{font-size:18px;font-weight:500;}}
        QFrame#rule {{background:{border};border:none;}}
        QPushButton#sentenceKey {{background:{bg};color:{focus};border:1px solid {border};padding:3px 7px;border-radius:6px;font-size:13px;}}
        QPushButton#sentenceKey:hover {{background:{hover};}}
        QLabel#divider {{color:{muted};font-size:17px;}}
        QLabel#keyHelp {{color:{muted};font-size:13px;}}
        QPushButton#quickKey {{color:{text};font-size:13px;font-weight:550;padding:6px 8px;border-radius:13px;border:1px solid transparent;background:{bg};}}
        QPushButton#quickKey:hover, QPushButton#quickKey[current="true"] {{color:{focus};border:1px solid {focus};background:{tint};}}
        QProgressBar {{border:0;border-radius:4px;background:{border};max-height:8px;min-height:8px;}}
        QProgressBar::chunk {{border-radius:4px;background:{good};}}
        """
        for article in ("der","die","das"):
            tone=ink.theme_ink(ink.BASE[article],dark)
            for name in ("nounLine","answerLine"):
                field=f'QLineEdit#{name}[typedArticle="{article}"]'
                css+=f"""
                {field} {{color:{tone};background:{blend(tone,paper,.10)};selection-background-color:{ink.BASE[article]};selection-color:white;}}
                {field}:focus {{color:{tone};background:{blend(tone,paper,.14)};border-color:{tone};}}
                """
        self.setStyleSheet(re.sub(r"font-size:(\d+)px",
            lambda m:f"font-size:{round(int(m[1])*self.zoom_percent/100)}px",css))

    def zoom(self,step):
        self.zoom_percent=max(80,min(160,self.zoom_percent+step)) if step else 100
        self.theme()
        self.update_header()
        current=self.focusWidget()
        if current and self.scroll.isAncestorOf(current):
            self.scroll.ensureWidgetVisible(current,0,20)

    def toggle_maximized(self):
        if self.isMaximized():self.showNormal()
        else:self.showMaximized()
        self.update_header()

    def changeEvent(self,event):
        super().changeEvent(event)
        self.update_header()

    def update_header(self):
        if not hasattr(self,"maximize_button"):return
        self.logo.setText("D / S" if self.width()<700*self.zoom_percent/100 else "DEUTSCH  /  STUDIO")
        self.maximize_button.setText("还原" if self.isMaximized() else "最大化")

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.update_header()

    def bind(self,key,fn):
        s=QShortcut(QKeySequence(key),self)
        s.setAutoRepeat(False)
        s.activated.connect(fn)
        self.shortcuts.append(s)

    def reset_page(self,page):
        if page!="feedback":
            self.word_clock.clear()
        self.advance.stop()
        self.save_timer.stop()
        self.audio.stop()
        self.generation+=1
        self.page=page
        self.inputs={}
        self.footer.clear()
        self.locked=False
        old=self.scroll.takeWidget()
        if old:
            old.hide()
            old.deleteLater()
        w=QWidget()
        self.body=QVBoxLayout(w)
        self.body.setContentsMargins(3,3,6,4)
        self.body.setSpacing(13)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(w)
        self.scroll.verticalScrollBar().setValue(0)
        self.setFocus()
        return self.body

    def status(self,message):
        if self.alive:self.footer.setText(str(message)[:300])

    def query(self,op,done,network=False,write=False,fail=None):
        generation=self.generation
        def valid():
            return self.alive and self.owner.active and self.generation==generation
        def success(r):
            if valid():done(r)
        def failure(exc):
            if not valid():return
            if fail:fail(exc)
            else:self.problem(exc)
        if write:
            job=CollectionOp(self.main,op).success(success)
        else:
            job=QueryOp(parent=self.main,op=op,success=success)
            if network:job=job.without_collection()
        job.failure(failure).run_in_background()

    def problem(self,exc):
        b=self.reset_page("problem")
        b.addWidget(label("已保留学习进度","headline"))
        message=str(exc) if isinstance(exc,ValueError) else type(exc).__name__+" · 请在诊断中检查连接或稍后再试"
        b.addWidget(label(message))
        b.addLayout(row(button("回到首页",self.home,"primary"),button("原生复习",self.original),None))

    def home(self):
        self.cfg=config(self.db)
        self.engine=Sprint(self.db,self.cfg)
        self.native=False
        self.q=None
        b=self.reset_page("home")
        if self.cfg["disabled"]:
            b.addWidget(label("Deutsch Studio 已停用","title"))
            b.addWidget(label("自动学习和网络同步均已暂停。Anki 原生功能可正常使用。"))
            b.addLayout(row(button("恢复插件",self.enable,"primary"),button("关闭",self.close),None))
            return
        b.addWidget(label("正在读取今日学习进度…","muted"))
        cfg=self.cfg
        self.query(lambda col:dashboard(col,cfg),self.show_home)

    def show_home(self,info):
        self.info=info
        b=self.reset_page("home")
        d=info["deadline"]
        self.cfg["rollover"]=d["rollover"]
        self.engine.cfg=self.cfg
        today=datetime.now(ZoneInfo(self.cfg["zone"])).date()
        days=(date.fromisoformat(d["exam"])-today).days
        self.stats=s=self.db.summary(self.engine.day)
        weak=sum(stage(v,self.engine.day) in ("check","weak") for k,v in self.engine.hist.items() if "/transfer/" not in k)
        plan=f'{d["done"]} / {d["target"]} 张' if d["connected"] else "目标暂不可用"
        countdown=f"距 B1 考试还有 {days} 天" if days>0 else ("今天是 B1 考试日" if not days else "B1 考试日已过")
        b.addLayout(row(label(countdown,"title"),None,label(d["exam"]+"　·　"+self.cfg["zone"],"muted")))
        block,v=panel()
        v.addLayout(row(label("DECKLINE　/　"+PHASE[d["phase"]]+"计划","eyebrow"),None,label("学习日 "+d.get("day",self.engine.day),"muted")))
        v.addLayout(row(label(plan,"headline"),None,label(f'还需 {d["remaining"]} 张' if d["connected"] else d["message"])))
        bar=QProgressBar()
        bar.setTextVisible(False)
        bar.setRange(0,max(d["target"] or 0,1))
        bar.setValue(min(d["done"] or 0,bar.maximum()))
        v.addWidget(bar)
        v.addWidget(label(f'B1 到期 {info["due"]} 张　·　今天首次学习 {info["starts"]} 词　·　旧卡复习 {info["old"]} 张　·　待学 {info["pending"]} 词',"muted"))
        v.addLayout(row(button("开始今日正式学习",lambda:self.begin_native(True),"primary"),
                        button("当前牌组自动学习",lambda:self.begin_native(True,selected=True)),
                        button("原生长期记忆",self.original),None))
        b.addWidget(block)
        b.addLayout(row(label("独立冲刺","headline"),None,label(f'薄弱与待抽查 {weak} 项　·　今日额外练习 {s["attempts"]} 次',"muted")))
        a=self.engine.session
        from .drill import load
        day=self.engine.day
        active=a.get("mode")=="daily"
        daily=a if active else (self.db.get("daily_saved") or {}).get("session",{})
        if active:
            old=(self.db.get("before_daily") or {}).get("session",{})
            if self.engine._unfinished(old):
                b.addWidget(button("继续之前的练习",lambda:self.resume_slot("before_daily")))
        if daily.get("daily_day")==day:
            if daily.get("queue"):
                b.addWidget(button(f'继续今日薄弱抽考　{len(daily["queue"])} 题待练',self.resume if active else lambda:self.resume_slot("daily_saved"),"primary"))
            else:b.addWidget(label("今日薄弱抽考已结束","muted"))
        elif load(self.db.folder,day):
            b.addWidget(button("今日薄弱抽考　·　昨日错栏 × B1 样题",lambda:self.start("daily","全部"),"primary"))
        if a.get("queue") and self.engine.current() and not active:
            title="继续耗时词抽考" if a["mode"]=="timed" else "继续上次学习"
            b.addWidget(button(f'{title}　{len(a["passed"])} / {a["total"]}',self.resume,"primary"))
        parked=self.db.get("parked")
        if parked:
            previous=parked["session"]
            title="继续耗时词抽考" if previous["mode"]=="timed" else "继续之前的冲刺"
            b.addWidget(button(f'{title}　{len(previous["passed"])} / {previous["total"]}',self.resume_other))
        grid=QGridLayout()
        grid.setSpacing(10)
        for j,(name,task,scope) in enumerate([("考前冲刺","sprint","B1"),("错题强化","weak","全部"),("拼写专项","spell","B1"),
                                             ("听写专项","listen","B1"),("语法与句型","grammar","Notion"),("口语练习","speaking","Notion"),
                                             ("同步知识","sprint","Notion"),("综合混合","mixed","全部"),("自定义测试","custom","全部")]):
            grid.addWidget(button(name,self.custom if task=="custom" else lambda m=task,d=scope:self.start(m,d),
                                  "primary" if j==0 else "action"),j//3,j%3)
        b.addLayout(grid)
        b.addLayout(row(button("输出练习　·　AI 造句",self.output,"primary"),
                        button("背词用时与抽考",self.time_report),None,label("造句和背词分别记录","muted")))
        q=self.cfg["count"]
        b.addWidget(label(f'每组 {q} 项，预计 {max(1,round(s["avg_ms"]*q/60000))} 分钟　·　今日新卡 {info["added"]} 张（含语法与句型 {info["grammar"]} 张）　·　冲刺不计入 Deckline',"muted"))
        b.addLayout(row(button("同步与诊断",self.diagnostics,"link"),None,label(self.db.get("last_sync","本地可用 · 尚未连接 Notion REST"),"muted")))
        self.status("Enter 提交　 Tab 切换　 F1 提示　 ⌘1 发音　 F3 跳过　 F4 撤销　 Esc 暂停")

    def output(self):
        from .output_ui import show_output
        show_output(self)

    def time_report(self):
        show_report(self)

    def original(self):
        if self.locked:return
        self.persist()
        self.accept()
        self.main.moveToState("overview")

    def custom(self):
        b=self.reset_page("custom")
        b.addWidget(label("自定义测试","title"))
        block,v=panel()
        mode=QComboBox()
        for n,k in MODES:mode.addItem(n,k)
        scope=QComboBox();scope.addItems(["B1","A2","Notion","全部"])
        module=QComboBox();module.addItems(["全部","语法","口语","写作","阅读","听力","词汇","同义替换"])
        deck=QComboBox();deck.addItem("全部牌组","")
        for d in self.main.col.decks.all_names_and_ids():
            deck.addItem(d.name,d.name)
        tag=QLineEdit();tag.setPlaceholderText("完整标签，可留空")
        word=QLineEdit();word.setPlaceholderText("按德语词头或中文筛选")
        count=QSpinBox();count.setRange(1,500);count.setValue(self.cfg["count"])
        mins=QSpinBox();mins.setRange(0,240);mins.setSpecialValueText("不限时");mins.setValue(self.cfg["minutes"])
        grid=QGridLayout()
        for i,(n,w) in enumerate([("训练",mode),("范围",scope),("牌组",deck),("模块",module),("标签",tag),("关键词",word),("题量",count),("分钟",mins)]):
            grid.addWidget(label(n),i,0)
            grid.addWidget(w,i,1)
        v.addLayout(grid)
        b.addWidget(block)
        def begin():
            mod=module.currentText()
            self.start(mode.currentData(),scope.currentText(),count.value(),mins.value(),tag.text().strip(),
                       "" if mod=="全部" else mod,deck.currentData(),word.text().strip())
        b.addLayout(row(button("开始训练",begin,"primary"),button("返回",self.home),None))
        self.status("专项题只从有相应字段的卡片中抽取。听写需要播放成功。")

    def start(self,mode,scope,count=None,mins=None,tag="",module="",deck="",query="",*,timed=None):
        if self.locked:return
        self.native=False
        if mode in ("grammar","speaking","order") and scope=="B1" and not deck:
            scope="Notion"
        if mode=="speaking":module="口语"
        b=self.reset_page("loading")
        b.addWidget(label("正在整理训练顺序…","headline"))
        self.locked=True
        engine=self.engine
        deadline=self.info.get("deadline",{})
        seconds=(self.cfg["minutes"] if mins is None else mins)*60
        def job(col):
            pool=catalog(col,self.db,scope,tag,module,deck,query)
            if mode=="daily":
                from .drill import start
                return start(engine,pool,deadline)
            if timed is not None:
                from .reports import targets
                rep,selected=timed
                pool=[u for u in pool if u["fields"].get("lemma")]
                order=targets(self.db,rep["day"],rep,pool,selected)
                return engine.start(pool,"timed",len(order),seconds,deadline,targets=order)
            if mode in ("weak","mixed") and not module and scope!="Notion":
                pool=[u for u in pool if u["fields"].get("lemma")]
            if mode=="grammar":pool=[u for u in pool if u["module"] in ("语法","写作","口语")]
            if mode=="prep":pool=[u for u in pool if any(k in u["fields"] for k in ("prep","prep_case","construction"))]
            return engine.start(pool,mode,count,seconds,deadline)
        self.query(job,self.show_question)

    def resume(self):
        self.native=False
        self.show_question(self.engine.current())

    def resume_slot(self,slot):
        self.native=False
        self.show_question(self.engine.resume_slot(slot))

    def resume_other(self):
        self.native=False
        try:self.show_question(self.engine.restore_other())
        except ValueError as exc:self.problem(exc)

    def begin_native(self,first=False,selected=False):
        if self.locked:return
        self.native=True
        if first:
            self.real_count=0
            self.real_new=0
            self.real_time=0
            self.real_seen=set()
            self.use_deadline=not selected
            d=self.info["deadline"]
            if not selected and self.info.get("current","").split("::")[0]!=B1:
                target=self.main.col.decks.id_for_name(B1+"::Deckline - Today's Target")
                if not target:target=self.main.col.decks.id_for_name(B1)
                if not target:
                    self.problem(ValueError("请先选择德语牌组"))
                    return
                self.main.col.decks.select(target)
            self.main.moveToState("overview")
        b=self.reset_page("loading")
        b.addWidget(label("正在检查原生队首…","muted"))
        self.locked=True
        def got(q):
            self.locked=False
            if self.use_deadline and q["queue"]==0:
                d=q["today"]
                if not d.get("connected"):
                    self.summary("未能读取新卡目标。可以在首页选择当前牌组自动学习。")
                    return
                if d.get("phase")!="new" or d["remaining"]<=0:
                    self.summary("今天没有剩余的新卡任务。可以继续错题强化。")
                    return
            self.show_question(q)
        def fallback(exc):
            if self.real_count:
                self.summary(str(exc) if isinstance(exc,ValueError) else "原生队首暂不可用")
            else:self.problem(exc)
        def next_task(col):
            from .anki_adapter import deadline
            q=native_question(col,self.db)
            if self.use_deadline and q["queue"]==0:q["today"]=deadline(col,self.cfg)
            return q
        self.query(next_task,got,fail=fallback)

    def show_question(self,q):
        if not q:
            self.summary()
            return
        self.q=q
        self.sentence_index=0
        self.sentences=[]
        units=q["units"] if self.native else [q["unit"]]
        for unit in units:
            for sentence in [unit.get("example"),*unit.get("audio_examples",[])]:
                if sentence and sentence not in self.sentences and len(self.sentences)<8:
                    self.sentences.append(sentence)
        self.heard=False
        self.assisted=False
        self.was_pasted=False
        self.elapsed=0
        self.blank_confirmed=False
        b=self.reset_page("answer")
        if self.native:
            a=None
            title=f"正式学习　/　已复习 {self.real_count} 张"
            right="原生 FSRS · 整卡自动评级"
            groups=[(u,[(str(i),k) for i,s,k in q["keys"] if s==u["sense"]]) for u in q["units"]]
            draft={}
            self.current_unit=q["units"][0]
        else:
            a=self.engine.session
            self.assisted=a.get("assisted",False)
            self.elapsed=a.get("elapsed",0)
            draft=a.get("draft",{})
            title=f'独立冲刺　/　通过 {len(a["passed"])} / {a["total"]}'
            if q.get("spacer"):
                title+="　·　穿插回忆"
            right=f'错题待练 {len(a["pending"])}　·　已答 {a["attempts"]} 次'
            if a["seconds"]:right+=f'　·　剩余 {max(0,round(a["seconds"]-a["ms"]/1000))} 秒'
            groups=[(q["unit"],[(k,k) for k in q["keys"]])]
            self.current_unit=q["unit"]
        b.addLayout(row(label(title,"eyebrow"),None,label(right,"muted")))
        if a is not None:
            bar=QProgressBar();bar.setTextVisible(False);bar.setRange(0,a["total"]);bar.setValue(len(a["passed"]))
            b.addWidget(bar)
        block,v=panel()
        v.setContentsMargins(18,15,18,15)
        v.setSpacing(10)
        self.instruction=label("","muted")
        first=True
        self.keymap={}
        order=sorted(enumerate(groups,1),key=lambda pair:pair[1][0].get("colour_group",0))
        for n,(u,keys) in order:
            prompt=clean_prompt(u["prompt"],u["fields"].get("lemma",[])) if self.native else q["prompt"]
            title=(f"{n}　" if len(groups)>1 else "")+prompt
            if first:
                module=u["module"]
                if "lemma" in u["fields"] and module=="听力":module="词汇"
                elif module=="听力":module="听力材料 · 文字练习"
                v.addWidget(label(u["deck"]+"　·　"+module+"　/　"+self.task_label(q),"topic"))
            heading=ink.question(u,prompt,n,len(groups)>1,self.dark)
            v.addWidget(label(heading,"title" if len(title)<34 and len(groups)==1 else "headline",True))
            if not keys:
                v.addWidget(label("词形同前，无需重复填写","muted"))
                continue
            if u.get("translation") and not self.native and q["task"]=="usage":
                v.addWidget(label(u["translation"],"muted"))
            self.keymap.update(keys)
            field_ids={k:idx for idx,k in keys}
            compact=components(u,field_ids)
            if compact:
                edit=Entry(self,u,{k:field_ids[k] for k in compact},draft)
                self.inputs[edit.idx]=edit
                edit.add_compact(v)
            pair=u.get("kind") != "prep" and {"prep","case"}<=field_ids.keys()
            perfect={"aux","participle"}<=field_ids.keys()
            remaining=[(idx,k) for idx,k in keys if k not in compact and not (pair and k=="case")
                       and not (perfect and k=="aux")]
            if remaining:
                grid=QGridLayout();grid.setHorizontalSpacing(18);grid.setVerticalSpacing(8)
                cols=2 if len(remaining)>=7 and self.width()>=770 else 1
                for i,(idx,k) in enumerate(remaining):
                    ids={k:idx}
                    if perfect and k=="participle":ids["aux"]=field_ids["aux"]
                    if pair and k=="prep":ids["case"]=field_ids["case"]
                    edit=Entry(self,u,ids,draft)
                    self.inputs[idx]=edit
                    x,y=(i%cols)*2,i//cols
                    grid.addWidget(edit.captions[k],y,x)
                    grid.addWidget(edit,y,x+1)
                    grid.setColumnStretch(x+1,1)
                v.addLayout(grid)
            first=False
        v.addWidget(self.instruction)
        b.addWidget(block)
        controls=row(button("提交　↵",self.submit,"primary",False),
                     button("发音　⌘1",self.play,"action",False),
                     button("提示　F1",self.hint,"link",False),None)
        if not self.native:
            controls.addWidget(button("跳过　F3",self.skip,"link",False))
            controls.addWidget(button("撤销　F4",self.undo,"link",False))
        controls.addWidget(button("暂停",self.pause,"link",False))
        b.addLayout(controls)
        if len(self.inputs)==1 and next(iter(self.inputs.values())).group:
            self.status("Enter 提交　·　F1 提示　·　Esc 暂停")
        else:
            self.status("Enter 提交全部字段　·　Tab 或 Shift+Tab 切换　·　Esc 暂停")
        if self.assisted:self.instruction.setText("提示或已看过的答案，不计独立正确。")
        elif q.get("spacer"):
            self.instruction.setText("先回忆另一项内容，稍后再试错题。本题不增加本轮目标。")
        self.began=time.monotonic()
        self.focus_first()
        token=q["id"] if self.native else q["token"]
        from .timing import whole_card
        counted=whole_card(q["units"]) if self.native else self.current_unit
        badge=self.word_clock.begin(counted,token,"fsrs" if self.native else q["task"],self.cfg)
        if badge:
            self.header.insertWidget(2,badge)
            self.word_clock.tick()
        if not self.native and q["task"]=="listen":
            self.instruction.setText("按 ⌘1 播放德语发音。播放成功后方可提交。")
        self.instruction.setVisible(bool(self.instruction.text()))

    def task_label(self,q):
        if self.native:return "完整回忆"
        if q["task"]=="daily":return "薄弱抽考 · 昨日错栏"
        if q["task"]=="timed":return "耗时词抽考"
        return dict((k,n) for n,k in MODES).get(q["task"],"主动回忆")

    def focus_first(self):
        if self.inputs:
            w=next(iter(self.inputs.values()))
            w.setFocus(Qt.FocusReason.OtherFocusReason)
            def focus():
                if self.alive and self.page=="answer" and w in self.inputs.values():
                    w.setFocus(Qt.FocusReason.OtherFocusReason)
                    self.scroll.ensureWidgetVisible(w,0,15)
            QTimer.singleShot(0,focus)

    def elapsed_ms(self):
        if self.word_clock.meter:
            self.word_clock.tick()
            return self.word_clock.meter.elapsed
        return self.elapsed+int((time.monotonic()-self.began)*1000)

    def values(self):
        return {idx:value for entry in self.inputs.values() for idx,value in entry.answers().items()}

    def draft_values(self):
        return dict(entry.draft_item() for entry in self.inputs.values())

    def queue_draft(self,*_):
        self.save_timer.start(350)

    def persist(self):
        if self.page=="output_answer" and not self.locked:
            from .output_ui import persist
            persist(self)
            return
        if self.page=="answer" and not self.native and self.q and not self.locked:
            self.engine.draft(self.q["token"],self.draft_values(),self.assisted,self.elapsed_ms())

    def assist(self,msg):
        if self.page!="answer":return
        if self.word_clock.meter:self.word_clock.meter.hint()
        self.assisted=True
        if self.q and self.current_unit.get("cid"):
            self.db.set("reveal:"+str(self.current_unit["cid"]),time.time()+90)
        self.instruction.setText(msg+("。本次不提交原生评级。" if self.native else ""))
        self.instruction.show()
        self.persist()

    def hint(self):
        if self.page!="answer" or self.locked:return
        u=self.current_unit
        text=u.get("hint","")
        if not text:
            target=u["fields"][next(iter(self.keymap.values()))][0]
            text="首字符 "+target[:1]+"　·　"+str(len(target))+" 个字符"
        self.assist("已用提示　"+text[:260])

    def cycle_sentence(self):
        if self.page not in ("answer","feedback") or self.locked:return
        if not self.sentences:
            self.play()
            return
        self.play(True,self.sentence_index,natural=True)

    def play(self,example=False,index=0,*,natural=False):
        if self.page not in ("answer","feedback") or self.locked:return
        unit=self.current_unit
        if example:
            if index>=len(self.sentences):
                self.status(f"本卡有 {len(self.sentences)} 个例句，没有第 {index+1} 句")
                return
            unit={**unit,"example":self.sentences[index]}
            self.sentence_index=(index+1)%len(self.sentences)
        g=self.generation
        listening=self.page=="answer" and not self.native and self.q["task"]=="listen" and not example
        if self.page=="answer" and not listening:
            self.assist("播放发音作为提示，不计独立成功")
        self.advance.stop()
        self.status("正在播放…" if not listening else "正在播放听写音频…")
        def done(ok,msg):
            if self.alive and g==self.generation:
                self.heard |= ok and listening
                self.status(msg or ("听写音频已播放，可以提交" if listening else "播放结束"))
        self.audio.play(unit,done,slow=False if natural else self.cfg["slow_audio"],example=example)

    def skip(self):
        if self.page!="answer" or self.native or self.locked:return
        self.word_clock.stop("flipped")
        self.engine.submit(self.q["token"],{},self.elapsed_ms(),skip=True)
        self.owner.time_changed()
        self.resume()

    def undo(self):
        if self.native or self.locked or self.page not in ("answer","feedback","summary"):return
        try:
            self.show_question(self.engine.undo())
            self.owner.time_changed()
        except ValueError as e:
            self.status(str(e))

    def submit(self):
        if self.page!="answer" or self.locked:return
        answers=self.values()
        if self.native and not any(v.strip() for v in answers.values()) and not self.assisted and not self.blank_confirmed:
            self.blank_confirmed=True
            self.status("尚未输入任何答案。确实没记住时，再按一次 Enter 记录 Again。")
            return
        if not self.native and self.q["task"]=="listen" and not self.heard:
            self.status("请先按 ⌘1 播放音频。没有播放的作答不会计入听写。")
            return
        m=self.word_clock.stop("flipped")
        self.ms=self.elapsed_ms()
        self.persist()
        self.save_timer.stop()
        self.locked=True
        self.audio.stop()
        for entry in self.inputs.values():
            entry.setReadOnly(True)
        q=self.q
        if self.native:
            if self.assisted:
                if m:m.finish({"assisted":True,"valid":False,"graded":{}})
                self.feedback({"assisted":True,"valid":False,"graded":{}},message="已用提示或粘贴，未提交原生评级。",stop=True)
                return
            def submitted(res):
                self.real_count+=1
                self.real_seen.add(q["cid"])
                self.real_time+=self.ms
                self.real_new+=int(q["queue"]==0)
                self.feedback(dict(graded=res.graded,passed=res.rating==3,valid=True,assisted=False),
                              message="已记录 "+("Good" if res.rating==3 else "Again"))
            measured=self.ms
            self.query(lambda col:commit_native(col,self.db,q,answers,active_ms=measured),submitted,write=True)
            return
        raw_draft=self.draft_values()
        req=make_request(q,answers,self.cfg["variants"])
        def complete(res=None):
            self.locked=False
            try:
                result=self.engine.submit(q["token"],answers,self.ms,assisted=self.assisted,heard=self.heard,ai=res,raw_draft=raw_draft,
                                         pending=req if req and (not res or res.get("retryable") or res.get("status")=="disabled") else None)
                self.feedback(result,message=(res or {}).get("message",""))
            except ValueError as e:self.problem(e)
        if req and self.cfg["ai"]["enabled"]:
            self.status("AI 正在核对语义和指定目标。可按 Esc 暂停，不会提交原生评级。")
            self.query(lambda _:judge(self.db,self.owner.profile,req),complete,network=True,
                       fail=lambda _:complete(dict(status="pending",retryable=True,message="网络暂不可用，已保留作答")))
        else:
            complete()

    def feedback(self,result,message="",stop=False):
        self.owner.time_changed()
        b=self.reset_page("feedback")
        self.stop_after=stop
        grades=result["graded"]
        wrong=[k for k,r in grades.items() if r["correct"] is False]
        pending=any(r["correct"] is None for r in grades.values())
        ok=not wrong and not pending and not result["assisted"] and grades
        title="独立答对" if ok else "待复核" if pending else "需要再练" if wrong else "提示后练习"
        if ok and result.get("spacer"):title="穿插练习答对了"
        elif ok and not result.get("passed") and not self.native:title="答对了，稍后再巩固"
        b.addLayout(row(label(title,"good" if ok else "bad"),None,label(message,"muted")))
        block,v=panel()
        u=self.current_unit
        units=self.q["units"] if self.native else [u]
        common=[tag for tag in ink.grammar_tags(u) if all(tag in ink.grammar_tags(it) for it in units)]
        def tagged(text,role,item=None):
            tags=common if item is None else [t for t in ink.grammar_tags(item) if t not in common]
            head=label(text,role,True)
            if role=="eyebrow":
                tone=ink.group(item or u,self.dark,True)
                background="#192C40" if self.dark or tone in (ink.BASE["der"],ink.BASE["verb"]) else "#F2F5FA"
                head.setStyleSheet(f"QLabel {{background:{background}; border-left:4px solid {tone}; border-radius:7px; padding:6px 10px; font-size:15px;}}")
            if not tags:
                v.addWidget(head)
                return
            line=QHBoxLayout()
            line.setSpacing(7)
            line.addWidget(head,1)
            for tag in tags:
                badge=label(tag,"grammarTag")
                tone=ink.group(item or u,self.dark,back=True)
                badge.setStyleSheet(f"QLabel#grammarTag {{color:{tone};background-color:rgba({int(tone[1:3],16)},{int(tone[3:5],16)},{int(tone[5:],16)},24);}}")
                if tone in (ink.BASE["der"],ink.BASE["verb"]):
                    badge.setStyleSheet(f"QLabel#grammarTag {{color:{tone};background-color:#192C40;}}")
                badge.setWordWrap(False)
                line.addWidget(badge,0,Qt.AlignmentFlag.AlignVCenter)
            v.addLayout(line)
        tagged(ink.headword(u,self.dark),"title" if len(u["word"])<38 else "headline")
        by_id={}
        if self.native and len(self.q["units"])>1:
            by_sense={x["sense"]:(n,x) for n,x in enumerate(self.q["units"],1)}
            by_id={str(i):by_sense[s] for i,s,k in self.q["keys"]}
        else:
            if u.get("usage_number"):
                tagged(ink.span(f'用法 {u["usage_number"]}　{u["prompt"]}',ink.group(u,self.dark,True)),"eyebrow",u)
            else:
                v.addWidget(label(ink.span(u["prompt"],ink.group(u,self.dark,True)),"muted",True))
        def separator(layout):
            line=QFrame()
            line.setObjectName("rule")
            line.setFixedHeight(1)
            layout.addWidget(line)
        v.setSpacing(9)
        if grades:
            separator(v)
            v.addWidget(label("答题反馈","eyebrow"))
        previous=None
        for idx,r in sorted(grades.items(),key=lambda pair:by_id.get(pair[0],(None,u))[1].get("colour_group",0)):
            k=self.keymap.get(idx,idx)
            n,owner=by_id.get(idx,(None,u))
            if n!=previous:
                tagged(ink.span(f'用法 {n}　{owner["prompt"]}',ink.group(owner,self.dark,True)),"eyebrow",owner)
                previous=n
            name="复数拼写" if k=="lemma" and owner.get("plural_only") else LABEL.get(k,k)
            if r.get("skipped"):
                v.addWidget(label(f'{name}　{r["expected"]}　·　本次未填，不计掌握',"muted"))
            elif r["correct"] is None:
                text=f'{name}　{r["given"]}　·　参考 {r["expected"]}（不计正误）'
                v.addWidget(label(text))
            elif r["correct"]:
                tone=ink.lexical(owner,k) if k in ("lemma","article","plural","genitive","dative","accusative","reflexive","participle","preterite","perfect","aux","comparative","superlative","listen","meaning","recognize") or k.startswith("present_") else None
                raw_value=r["given"] or r["expected"]
                value=ink.plural_html(owner,raw_value,self.dark) if k=="plural" else ink.present_html(owner,raw_value,self.dark) if k.startswith("present_") and owner.get("kind")=="verb" else ink.span(raw_value,tone,self.dark)
                v.addWidget(label(ink.span("✓",self.good)+"　"+escape(name)+"　 "+value+("　·　"+escape(r["region"]) if r.get("region") else ""),rich=True))
                if k=="plural" and r["given"]=="kein Plural" and owner["word"]=="das Wasser":
                    v.addWidget(label("日常说水可用 k。原卡另收 die Wasser、die Wässer。","muted"))
            else:
                reason=pretty_error(r["error"])
                detail="" if reason in name else escape(reason)+"　"
                v.addWidget(label(f'<b>{escape(name)}</b>　{detail}'+diff(r["given"],r.get("correction") or r["expected"]),"correction",rich=True))
            if r.get("explanation"):v.addWidget(label(r["explanation"]))
        if by_id:
            asked={s for _,s,_ in self.q["keys"]}
            for s,(number,item) in by_sense.items():
                if s not in asked:
                    tagged(ink.span(f'用法 {number}　{item["prompt"]}　·　词形同前',ink.group(item,self.dark,True)),"eyebrow",item)
        references=set()
        for item in (self.q["units"] if self.native else [u]):
            if item.get("kind")!="verb":continue
            f=item["fields"]
            parts=[]
            parts.extend(person+" "+ink.present_html(item,f["present_"+person][0].removeprefix(person+" "),self.dark)
                         for person in ("ich","du","er") if f.get("present_"+person))
            line="　·　".join(parts)
            if line and line not in references:
                references.add(line)
                v.addWidget(label("基础变位　"+line,"forms",rich=True))
        if self.sentences:
            b.addWidget(block)
            block,v=panel()
            block.setObjectName("examples")
            v.setSpacing(7)
            v.setContentsMargins(22,14,22,15)
            v.addLayout(row(label("例句","eyebrow"),None,label("⌘· 轮读","muted")))
            units=self.q["units"] if self.native else [u]
            for index,sentence in enumerate(self.sentences):
                if index:separator(v)
                item=next((it for it in units if it.get("example")==sentence),u)
                cn=item.get("example_translations",{}).get(sentence)
                if sentence==item.get("example"):cn=item.get("translation") or cn
                line=QHBoxLayout()
                key=button(f"⌘{index+2}",lambda i=index:self.play(True,i),"sentenceKey",False)
                key.setToolTip(f"朗读第 {index+1} 句")
                line.addWidget(key,0,Qt.AlignmentFlag.AlignTop)
                words=QVBoxLayout()
                words.setSpacing(3)
                words.addWidget(label(ink.example_html(sentence,item,self.dark),"sentence",True))
                if cn:words.addWidget(label(cn,"muted"))
                line.addLayout(words,1)
                v.addLayout(line)
        if u.get("hint"):v.addWidget(label(u["hint"],"muted"))
        if result.get("break"):
            v.addWidget(label("本题已延后。先对照词形和例句，下一轮再独立检验。","bad"))
        b.addWidget(block)
        actions=row(button("继续　↵",self.next,"primary"),button("发音 ⌘1",self.play,"link",False))
        if self.sentences:actions.addWidget(button("轮读 ⌘·",self.cycle_sentence,"link",False))
        if not self.native:
            actions.addWidget(button("撤销本题",self.undo,"link",False))
            choices={k:r["given"] for k,r in grades.items() if r.get("correct") is not True
                     and k!="transfer" and r.get("given","").strip() and len(r["given"])<=300}
            if choices:
                actions.addWidget(button("认可变体",lambda:self.accept_variant(choices),"link",False))
        actions.addStretch()
        actions.addWidget(button("暂停",self.pause,"link",False))
        b.addLayout(actions)
        auto=self.cfg.get("auto_advance") is True
        self.status(("Enter 继续　·　空格暂停自动前进" if auto else "背面已停留　·　按 Enter 或点击继续")+("　·　F4 撤销后更正" if not self.native else "　·　正式评级可在 Anki 编辑菜单撤销"))
        duration=self.cfg["feedback_ms"] if ok else self.cfg["wrong_ms"]
        if auto and duration>0 and not pending and not stop and not result.get("break"):
            self.advance.start(duration)

    def accept_variant(self,choices):
        if self.native or self.page!="feedback":return
        self.advance.stop()
        names={LABEL.get(k,k)+"　"+v:k for k,v in choices.items()}
        selected,ok=QInputDialog.getItem(self,"认可本题的答案变体",
                "选择你确认正确的写法。仅适用于本题的冲刺练习。\n将撤销本次判分，再次练习不算独立成功。",list(names),0,False)
        if not ok:return
        k=names[selected]
        key=identity(self.current_unit,k)
        try:
            restored=self.engine.undo()
        except ValueError as e:
            self.status(str(e))
            return
        cfg=config(self.db)
        variants=cfg["variants"].setdefault(key,[])
        if choices[k] not in variants:
            variants.append(choices[k])
        self.db.set("settings",cfg)
        self.cfg=self.engine.cfg=cfg
        self.show_question(restored)
        self.owner.time_changed()
        self.status("已加入本机冲刺变体，原卡与原生评级未改动。可在诊断中管理。")

    def remove_variant(self):
        cfg=config(self.db)
        names={f"{i+1}　{LABEL.get(key.split('/')[-2],key.split('/')[-2])}　{value}":(key,value)
               for i,(key,values) in enumerate(cfg["variants"].items()) for value in values}
        if not names:return
        selected,ok=QInputDialog.getItem(self,"管理答案变体","选择要移除的本地写法",list(names),0,False)
        if not ok:return
        key,val=names[selected]
        cfg["variants"][key].remove(val)
        if not cfg["variants"][key]:del cfg["variants"][key]
        self.db.set("settings",cfg)
        self.cfg=self.engine.cfg=cfg
        self.diagnostics()

    def next(self):
        if self.page!="feedback":return
        self.advance.stop()
        if self.native:
            if self.stop_after:
                self.summary("本题已保留在原生队列")
            else:self.begin_native()
        else:self.resume()

    def summary(self,note=""):
        b=self.reset_page("summary")
        a=self.engine.session
        s=self.db.summary(self.engine.day)
        if self.native:
            title=f"已完成 {self.real_count} 次原生作答，涉及 {len(self.real_seen)} 张卡"
            sub=f"其中新卡 {self.real_new} 张　·　用时 {round(self.real_time/60000,1)} 分钟"
        else:
            title=f'本轮通过 {len(a["passed"])} / {a["total"]} 个知识点'
            sub=f'额外练习 {a["attempts"]} 次（含穿插 {a.get("spacers",0)} 次）　·　跳过 {len(a["skipped"])} 项　·　待复核或延后 {len(a["deferred"])+len(a["queue"])} 项　·　用时 {round(a["ms"]/60000,1)} 分钟'
            if a["queue"] and not note:
                note="已经达到时间上限。" if a["seconds"] and a["ms"]>=a["seconds"]*1000 else "穿插题量不足，错题已保留。先练其他知识点，再回来独立回忆。"
        b.addWidget(label(title,"title"))
        b.addWidget(label(sub,"muted"))
        if note:b.addWidget(label(note))
        f,v=panel()
        v.addWidget(label("今天的学习证据","eyebrow"))
        v.addWidget(label(f'首次冲刺 {s["words"]} 个词　·　首次通过非词汇练习 {s["topics"]} 项　·　额外练习 {s["attempts"]} 次'))
        v.addWidget(label(f'有效字段 {s["fields"]} 次　·　跨日成功 {s["cross"][0]} / {s["cross"][1]}'))
        if s["errors"]:
            v.addWidget(label("常见错误　"+"　".join(f'{pretty_error(k)} × {val}' for k,val in sorted(s["errors"].items(),key=lambda x:-x[1])[:5])))
        if not self.native:
            pending=[self.engine.pool[key]["word"]+" · "+"、".join(LABEL.get(k,k) for k in fields) for key,fields in a["pending"].items()]
            if pending:v.addWidget(label("需要继续练习\n"+"\n".join(pending[:8])))
        live=label("正在核对 Deckline 进度…","muted")
        v.addWidget(live)
        b.addWidget(f)
        b.addLayout(row(button("回到首页",self.home,"primary"),button("错题强化",self.retry_weak),
                        button("背词用时与抽考",self.time_report),None))
        self.status(self.db.get("last_sync","本地练习已保存"))
        def done(info):
            d=info["deadline"]
            live.setText(f'Deckline {d["done"]} / {d["target"]} 张　·　原生首次 {info["starts"]} 词　·　旧卡 {info["old"]} 张' if d["connected"] else d["message"])
        self.query(lambda col:dashboard(col,self.cfg),done)

    def retry_weak(self):
        self.native=False
        self.start("weak","全部")

    def settings(self):
        if self.locked:return
        self.persist()
        self.word_clock.tick(False)
        self.advance.stop()
        dlg=SettingsDialog(self,self.db,self.owner.profile,self.info.get("deadline",{}))
        if dlg.exec():
            self.cfg=config(self.db)
            self.owner.last_request=0
            self.owner.enable_features(not self.cfg["disabled"])
            self.home()
            self.owner.tick()
        else:self.word_clock.tick()

    def diagnostics(self):
        if self.locked:return
        self.persist()
        b=self.reset_page("diagnostics")
        b.addWidget(label("连接与学习记录","title"))
        cfg=config(self.db)
        counts=self.db.metrics()
        d=self.info.get("deadline",{})
        ai=cfg["ai"]
        usage=Provider(self.db.folder,ai,"").usage()
        f,v=panel()
        v.addWidget(label("ANKI　/　FSRS 已启用" if self.info.get("fsrs") else "ANKI　/　FSRS 未确认","eyebrow"))
        if d.get("connected"):
            v.addWidget(label(f'{d["message"]}　{d["day"]}　·　{d["done"]} / {d["target"]} 张　·　与今日目标相差 {d["delta"]:+d} 张'))
            v.addWidget(label(f'整体进度 {d["progress"]}%　·　新卡剩余 {d["remaining_new"]}　·　阶段分界 {d["cutoff"]}　·　学习日从 {d["rollover"]:02d}:00 起算',"muted"))
            v.addWidget(label(f'周休 {d["skip_days"] or "无"}　·　指定休息日 {d["skip_dates"] or "无"}　·　考试日请在 Deckline 中调整',"muted"))
        v.addWidget(label(("Notion 定期读取已开启" if cfg["sync"] else "Notion 定期读取已暂停")+"　·　"+("已开启证据回传" if cfg["push"] else "未回传证据")))
        v.addWidget(label(f'本地关联 {counts["mapped"]} 项　·　待回传 {counts.get("notion/ready",0)}　·　需核查 {counts["issues"]+counts.get("notion/review",0)}　·　未确认原生评级 {counts["unclear"]}',"muted"))
        if counts.get("mirror/ready") or counts.get("mirror/review"):
            v.addWidget(label(f'FSRS 日期待核对 {counts.get("mirror/ready",0)} 项　·　需核查 {counts.get("mirror/review",0)} 项',"muted"))
        v.addWidget(label(self.db.get("last_sync","尚未连接持续同步"),"muted"))
        v.addWidget(label(("AI 已启用　"+ai["model"]) if ai["enabled"] else "AI 已关闭 · 规则题仍可学习"))
        if usage.get("daily"):
            day,month=usage["daily"],usage["monthly"]
            cost="费用未估算" if month["estimated_cost_usd"] is None else f'估计 {month["estimated_cost_usd"]:.4f} 美元'
            v.addWidget(label(f'今日 {day["calls"]}/{day["limit"]}　·　本月 {month["calls"]}/{month["limit"]}　·　输入 {month["input_tokens"]} / 输出 {month["output_tokens"]} tokens　·　{cost}',"muted"))
        v.addWidget(label(f'AI 等待 {counts.get("ai/ready",0)}　·　离线补评 {counts.get("ai/feedback",0)}　·　需核查 {counts.get("ai/review",0)}',"muted"))
        b.addWidget(f)
        b.addLayout(row(button("立即同步",self.sync_now,"primary"),button("复核记录",self.records),
                        button("设置",self.settings),None,button("紧急停用",self.disable,"danger")))
        if self.db.get("preview"):
            b.addLayout(row(button("查看差异",lambda:self.records(True)),button("应用已预览内容",self.apply_preview),None))
        if cfg["variants"]:
            b.addLayout(row(button("管理本地答案变体",self.remove_variant,"link"),None))
        b.addWidget(label(str(self.db.folder),"muted"))
        if self.owner.time_error:b.addWidget(label("计时或日报需要复核 · "+self.owner.time_error,"bad"))
        b.addLayout(row(button("返回首页",self.home),None))
        self.status("网络仅在桌面 Anki 运行、相应连接已启用时自动工作。")

    def records(self,preview=False):
        b=self.reset_page("records")
        b.addWidget(label("同步差异预览" if preview else "学习核查记录","title"))
        box=QPlainTextEdit()
        box.setReadOnly(True)
        box.setMinimumHeight(360)
        b.addWidget(box)
        if preview:
            from .knowledge import apply
            rows=self.db.get("preview",{}).get("rows",[])
            def show(plan):
                names=dict(add="新增",link="关联",update="更新",review="核查",same="不变",duplicate="同题",recover="恢复")
                box.setPlainText("\n".join(f'{names.get(p["action"])} · {p["row"]["prompt"]}　{p["reason"]}' for p in plan))
            self.query(lambda col:apply(col,self.db,rows)[0],show)
        else:
            lines=[]
            with self.db.transaction(write=False) as c:
                for r in c.execute("select * from issues limit 100"):
                    lines.append("知识核查　"+r["reason"]+"　"+json.loads(r["body"]).get("prompt","")[:140])
                for r in c.execute("select * from outbox where status!='sent' order by due desc limit 60"):
                    body=json.loads(r["body"])
                    if r["lane"]=="ai":
                        lines.append("AI　"+body["request"]["prompt"]+"　"+body["request"]["answer"]+"　"+r["status"]+" "+r["error"])
                        result=body.get("result")
                        if result:lines.append(result["explanation"]+"　"+result["correction"])
                    elif r["lane"]=="mirror":
                        lines.append("FSRS 日期　"+body["fsrs_next"]+"　"+r["status"]+" "+r["error"])
                    else:
                        lines.append("Notion　"+body.get("observation","")+"　"+r["status"]+" "+r["error"])
                for r in c.execute("select day,result from attempts where undone=0 order by seq desc limit 30"):
                    a=json.loads(r["result"])
                    for k,test in a["graded"].items():
                        if test.get("correct") is not True:
                            lines.append(f'{r["day"]} · {LABEL.get(k,k)}　{a.get("prompt","")}　{test["given"]} → {test["expected"]}　{pretty_error(test["error"])}')
            box.setPlainText("\n\n".join(lines) or "没有待核查记录")
        b.addLayout(row(button("返回诊断",self.diagnostics),None))

    def apply_preview(self):
        if self.owner.busy:return
        self.status("正在写入已核查的内容…")
        self.owner.apply_pending()

    def sync_now(self):
        self.status("正在后台检查连接…")
        self.owner.tick(True)

    def disable(self):
        cfg=config(self.db)
        cfg.update(disabled=True,sync=False,push=False,auto_import=False)
        cfg["ai"]["enabled"]=False
        self.db.set("settings",cfg)
        self.owner.enable_features(False)
        self.home()

    def enable(self):
        cfg=config(self.db)
        cfg["disabled"]=False
        self.db.set("settings",cfg)
        self.owner.enable_features(True)
        self.home()

    def pause(self):
        if self.locked and (self.native or self.page=="loading"):return
        if self.page=="home":
            self.close()
            return
        self.persist()
        self.home()

    def keyPressEvent(self,e):
        # Some add-ons temporarily suppress window shortcuts. Keep keys local to our
        # dialog if Qt routes the original unhandled keypress here instead.
        if e.modifiers()==Qt.KeyboardModifier.NoModifier:
            command={Qt.Key.Key_F1:self.hint,Qt.Key.Key_F3:self.skip,
                     Qt.Key.Key_F4:self.undo,Qt.Key.Key_F5:self.pause}.get(e.key())
            if command:
                e.accept()
                if not e.isAutoRepeat():
                    command()
                return
        if e.key()==Qt.Key.Key_Escape:
            if self.isMaximized():self.toggle_maximized()
            else:self.pause()
            return
        if self.page=="feedback":
            if e.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and not e.isAutoRepeat():
                self.next();return
            if e.key()==Qt.Key.Key_Space:
                self.advance.stop()
                self.status("已暂停自动前进，按 Enter 继续")
                return
        super().keyPressEvent(e)

    def done(self,result):
        if self.locked and self.native and self.page=="answer" and self.owner.active:
            return
        if self.alive:
            self.persist()
            self.word_clock.clear()
            self.alive=False
            self.audio.stop()
            self.advance.stop()
            self.save_timer.stop()
        super().done(result)

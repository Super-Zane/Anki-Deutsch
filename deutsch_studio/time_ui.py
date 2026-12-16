"""Desktop projections of the focus clock. Native reviewer hooks never grade cards."""
import json
import sys
import time

from PyQt6.QtCore import QEvent,Qt,QTimer,QObject,QUrl
from PyQt6.QtGui import QDesktopServices,QColor
from PyQt6.QtWidgets import (QApplication,QAbstractItemView,QComboBox,QHeaderView,
                             QLabel,QTableWidget,QTableWidgetItem)
from aqt.operations import QueryOp

from .bridge import config
from .engine import day_at
from .state import uid
from .timing import Meter,lexical,display,color,finalize
from . import reports

_PALETTE={
    "normal":("#0a564f","#def5ed","#b1e1d2"),
    "yellow":("#724600","#ffe08a","#ecbd36"),
    "red":("#962720","#ffd7d1","#ef9b94"),
}

def foreground(window):
    return bool(window.isVisible() and not window.isMinimized() and
                QApplication.applicationState()==Qt.ApplicationState.ApplicationActive and
                QApplication.activeWindow() is window)

def paint_timer(label,ms,*,paused=False):
    tone=color(ms)
    caption=("暂停  " if paused else "今日累计  ")+display(ms)
    if label.text()!=caption:label.setText(caption)
    if label.property("tone")!=tone:
        fg,bg,line=_PALETTE[tone]
        label.setProperty("tone",tone)
        label.setStyleSheet("QLabel {color:"+fg+";background-color:"+bg+
                            ";border:1px solid "+line+";border-radius:11px;"
                            "padding:5px 12px;font-size:15px;font-weight:650;}")
    label.setAccessibleName(caption+dict(normal="",yellow="，超过九十秒",red="，超过一百二十秒")[tone])

def timer_label(parent):
    widget=QLabel(parent)
    widget.setObjectName("wordTimer")
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    widget.setMinimumWidth(148)
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    widget.setToolTip("同词当天累计正面作答时间。翻面或切到后台即停。超过 90 秒变黄，超过 120 秒变红。")
    paint_timer(widget,0)
    return widget


class ClockUI(QObject):
    """The display timer is rate-limited. Only Meter commits elapsed time."""
    def __init__(self,window,owner):
        super().__init__(window)
        self.owner=owner
        self.window=window
        self.meter=None
        self.badge=None
        self.overlay=False
        self.bound=False
        self.timer=QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)
        self.window.installEventFilter(self)
        QApplication.instance().applicationStateChanged.connect(self.changed)

    def changed(self,*a):
        self.tick()

    def eventFilter(self,obj,event):
        if obj is self.window and self.meter:
            if event.type() in (QEvent.Type.WindowDeactivate,QEvent.Type.Hide):
                self.tick(False)
            elif event.type() in (QEvent.Type.WindowActivate,QEvent.Type.Show):
                self.tick()
        return False

    def begin(self,unit,token,mode,cfg,*,overlay=False):
        self.clear()
        if not lexical(unit):return None
        self.overlay=overlay
        parent=self.window.reviewer.web if overlay else self.window
        self.badge=timer_label(parent)
        try:
            self.meter=Meter(self.owner.db,unit,token,mode,cfg,active=foreground(self.window))
        except Exception as exc:
            self.problem(exc)
            return None
        self.timer.start()
        self.tick()
        self.badge.show()
        return self.badge

    def problem(self,exc):
        self.timer.stop()
        self.meter=None
        if self.badge is not None:
            try:
                self.badge.setText("计时暂不可用")
            except RuntimeError:pass
        self.owner.time_error=type(exc).__name__

    def _render(self):
        m=self.meter
        if not m or self.badge is None:return
        paint_timer(self.badge,m.total,paused=not m.active and not m.stopped)
        if self.overlay:
            self.badge.adjustSize()
            self.badge.move(max(3,self.badge.parent().width()-self.badge.width()-22),9)
            self.badge.raise_()

    def tick(self,active=None):
        m=self.meter
        if not m or m.stopped:return
        try:
            if active is None:active=foreground(self.window)
            if not self.overlay and getattr(self.window,"locked",False):active=False
            field="reading"
            if not self.overlay:
                focused=self.window.focusWidget()
                field=next((w.active_key() if hasattr(w,"active_key") else self.window.keymap[k]
                            for k,w in self.window.inputs.items() if w is focused),"reading")
            old=m.day
            m.tick(active,field=field)
            if old!=m.day:self.owner.time_changed()
            self._render()
        except Exception as exc:self.problem(exc)

    def stop(self,state="paused"):
        self.timer.stop()
        m=self.meter
        if m and not m.stopped:
            try:
                m.stop(state)
                self._render()
                self.owner.time_changed()
            except Exception as exc:self.problem(exc)
        return m

    def clear(self):
        self.stop()
        if self.badge is not None:
            try:
                self.badge.hide()
                self.badge.deleteLater()
            except RuntimeError:pass
        self.meter=self.badge=None
        self.overlay=False


class NativeClock(ClockUI):
    def __init__(self,owner):
        super().__init__(owner.main,owner)
        self.before=0

    def question(self,card):
        if not self.owner.same():return
        # In-place card refreshes can call the hook again.
        if self.meter and not self.meter.stopped and self.meter.cid==card.id:
            return
        self.clear()
        cfg=config(self.owner.db)
        if cfg["disabled"]:return
        from .anki_adapter import MODELS,units,links,managed
        from .knowledge import MODEL,as_unit
        n=card.note()
        model=n.note_type()["name"]
        if model not in MODELS and model!=MODEL:return
        with self.owner.db.transaction(write=False) as c:
            has_link=c.execute("SELECT 1 FROM mappings WHERE nid=?",(n.id,)).fetchone()
        mapping=links(self.owner.db).get(n.id) if has_link else None
        if model in MODELS:
            batch=units(dict(n.items()),n.guid,n.id,card.id,MODELS[model],mapping=mapping)
            if not batch:return
            from .timing import whole_card
            unit=whole_card(batch)
        else:
            r=managed(mapping,n.guid)
            if not r or not all(n[k]==v for k,v in r["stored"].items()):return
            unit=as_unit(r,n.guid,n.id,card.id,[],{})
        if not lexical(unit):return
        # The same rollover used by this profile's Deckline and Anki.
        h=sys.modules.get("1517382883.core_mod.helpers")
        try:cfg["rollover"]=h.get_new_day_start_hour() if h else self.window.col.get_config("rollover",4)
        except (AttributeError,RuntimeError,ValueError):pass
        self.before=self.window.col.db.scalar("SELECT max(id) FROM revlog WHERE cid=?",card.id) or 0
        self.begin(unit,uid(),"reviewer",cfg,overlay=True)
        if self.meter and model in MODELS:
            m=self.meter
            m.capture_fields=True
            from .reviewer_js import FRONT_SCRIPT
            def observe(attempt=0):
                if self.meter is not m or m.stopped:return
                def save(front):
                    if isinstance(front,list) and len(front)==2:m.front=front
                    elif attempt<4:QTimer.singleShot(60,lambda:observe(attempt+1))
                self.window.reviewer.web.evalWithCallback(FRONT_SCRIPT,save)
            observe()

    def capture(self,reviewer,card):
        m=self.meter
        if (not m or not getattr(m,"capture_fields",False) or m.cid!=card.id
                or reviewer is not self.window.reviewer or not self.owner.same()):return
        from .reviewer_js import SCRIPT
        from .reviewer_errors import clean,attach
        def receive(rows):
            try:
                if not self.owner.same():return
                m.wrong_fields=clean(rows)
                if m.wrong_fields and getattr(m,"confirmed_log",None):
                    with self.owner.db.transaction() as c:
                        attach(c,m.token,m.confirmed_log,m.wrong_fields)
                    self.owner.time_changed()
            except Exception as exc:self.owner.time_error=type(exc).__name__
        reviewer.web.evalWithCallback(
            f'document.getElementById("ds-reviewed-{m.token}") ? ('+SCRIPT.strip()+"("+json.dumps(getattr(m,"front",None))+")"+') : []',receive)

    def answer(self,card):
        if self.meter and card.id==self.meter.cid:self.stop("flipped")

    def rated(self,reviewer,card,ease):
        if not self.meter or self.meter.cid!=card.id or reviewer is not self.window.reviewer:return
        m=self.stop("flipped")
        logs=self.window.col.db.all("""SELECT id,ease FROM revlog WHERE cid=? AND id>?
                     AND type IN (0,1,2,3) AND ease BETWEEN 1 AND 4""",card.id,self.before)
        if len(logs)==1 and logs[0][1]==ease:
            with self.owner.db.transaction() as c:
                finalize(c,m.token,"rated",{},log_id=logs[0][0],ease=ease)
            m.confirmed_log=logs[0][0]
            if getattr(m,"wrong_fields",None):
                from .reviewer_errors import attach
                with self.owner.db.transaction() as c:
                    attach(c,m.token,m.confirmed_log,m.wrong_fields)
            self.owner.time_changed()
        self.clear()


def run_export(owner):
    """Coalesced filesystem work; no credentials, network or collection access."""
    if not owner.active or owner.export_busy:return
    owner.export_busy=True
    def done(*args):
        owner.export_busy=False
        if owner.active:
            with owner.db.transaction(write=False) as c:
                if c.execute("SELECT 1 FROM time_dirty LIMIT 1").fetchone():
                    owner.export_timer.start(1000)
    def failed(exc):
        owner.export_busy=False
        owner.time_error=type(exc).__name__
        if owner.active:owner.export_timer.start(60000)
    QueryOp(parent=owner.main,op=lambda _:reports.refresh(owner.db),success=done).without_collection().failure(failed).run_in_background()


def show_report(w,day=None,selected=None):
    from .ui import button,label,panel,row
    from .reports import sec,fields,FIELD,STATES,MODES
    available=reports.days(w.db)
    today=day_at(time.time(),w.cfg)
    if today not in available:available.insert(0,today)
    day=day or (available[0] if len(available)==1 or today in reports.days(w.db) else available[1])
    rep=reports.report(w.db,day)
    b=w.reset_page("time_report")
    selector=QComboBox()
    for d in available:selector.addItem(("今天　" if d==today else "")+d,d)
    selector.setCurrentIndex(selector.findData(day))
    selector.currentIndexChanged.connect(lambda _:show_report(w,selector.currentData()))
    b.addLayout(row(label("背词用时","title"),None,selector,button("返回首页",w.home)))
    w.time_data=rep
    if not rep["words"]:
        empty,v=panel()
        v.addWidget(label("这一天还没有背词记录","headline"))
        v.addWidget(label("答第一题时从 00:00 开始。翻面或离开即停，同一个词当天再次出现时继续累计。"))
        v.addWidget(label(f'超过 90 秒变黄，超过 120 秒变红。每天 {w.cfg["rollover"]:02d}:00 重置。',"muted"))
        v.addLayout(row(button("开始背词",lambda:w.start("sprint","B1"),"primary"),None))
        b.addWidget(empty)
        w.status("输出练习单独记录，背词用时只统计词汇卡正面。")
        return
    w.status(f'{rep["zone"]}　·　{rep["rollover"]:02d}:00 换日　·　已自动保存在本机　·　'+
             ("次日按优先级回传符合条件的耗时词" if w.cfg["push"] else "Notion 回传未开启"))
    b.addLayout(row(label(f'{rep["word_count"]} 个词　·　{display(rep["total_ms"])}',"headline"),None,
                    label(f'黄色 {rep["yellow"]}　红色 {rep["red"]}　建议抽考 {rep["candidates"]}',"eyebrow")))
    view=QTableWidget(len(rep["words"]),6)
    w.time_table=view
    view.setHorizontalHeaderLabels(["单词","累计","提交","独立全对","B1 样题","抽考"])
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setShowGrid(False)
    view.setAlternatingRowColors(True)
    view.setMinimumHeight(148)
    view.setMaximumHeight(225)
    view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    view.setStyleSheet("QTableWidget{font-size:14px;border:1px solid #8899aa55;border-radius:8px;}"
                       "QTableWidget::item{padding:5px;}QHeaderView::section{padding:5px;font-size:13px;}")
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(34)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    view.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
    selected_row=0
    for i,item in enumerate(rep["words"]):
        if item["id"]==selected:selected_row=i
        vals=(item["word"],display(item["ms"]),item["attempts"],item["independent"],item["b1"]["label"],item["priority"])
        for j,value in enumerate(vals):
            cell=QTableWidgetItem(str(value))
            cell.setToolTip(str(value))
            if j==1:
                fg,bg,_=_PALETTE[item["color"]]
                cell.setBackground(QColor(bg))
                cell.setForeground(QColor(fg))
            if j>0:cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            view.setItem(i,j,cell)
    b.addWidget(view)
    actions=row(button("抽考耗时词",lambda:w.start("timed","全部",timed=(rep,None)),"primary"),
                button("只练选中词",lambda:w.start("timed","全部",timed=(rep,chosen()["id"]))),None)
    actions.itemAt(0).widget().setEnabled(bool(rep["candidates"]))
    def chosen():
        return rep["words"][max(0,view.currentRow())]
    def reveal():
        def open_folder(_):
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(reports.folder(w.db)))):
                w.status(str(reports.folder(w.db)))
        w.query(lambda _:reports.refresh(w.db,only=day),open_folder,network=True)
    def ai():
        use_ai.setEnabled(False)
        w.status("正在分析优先复习的词，离开此页不影响本地记录…")
        def done(ret):
            if ret.get("status")=="ok":
                show_report(w,day,chosen()["id"])
            else:
                use_ai.setEnabled(True)
                w.status(ret.get("message","AI 暂不可用。已保留本地复盘。"))
        w.query(lambda _:reports.review_ai(w.db,w.owner.profile,rep),done,network=True,fail=lambda _:done({}))
    use_ai=button("AI 复盘",ai)
    use_ai.setToolTip("将最多 10 个重点词的实际错答、正确答案、错误类型和用时发给已配置的 AI。每词最多 8 条错答。")
    actions.addWidget(use_ai)
    actions.addWidget(button("打开日报",reveal))
    b.addLayout(actions)
    detail,v=panel()
    head=label("","headline")
    observations=label("")
    advice=label("")
    rounds=label("","muted")
    model=label("")
    for widget in (head,observations,advice,rounds,model):v.addWidget(widget)
    b.addWidget(detail)
    if rep.get("ai"):
        b.addWidget(label("AI 总结　"+rep["ai"]["summary"],"eyebrow"))
    b.addWidget(label(reports.GUIDE+" 原生自评不计独立全对。","muted"))
    b.addWidget(label("打开日报可查看所有轮次和字段停留。手动 AI 复盘会发送最多 10 个重点词的错答、正确答案和用时。","muted"))
    def show(*_):
        item=chosen()
        head.setText(item["word"]+"　·　"+sec(item["ms"])+"　·　"+item["finding"])
        errors="错误　"+fields(item["errors"]) if item["errors"] else "无已确认的字段错误"
        focus="　".join(FIELD.get(k,k)+" "+sec(ms) for k,ms in sorted(item["focus_ms"].items(),key=lambda x:-x[1])[:4])
        examples=[f'{x["field"]}　{x["given"]} → {x["expected"]}　·　{x["reason"]}'
                  for turn in item["rounds"] for x in turn.get("corrections",[])]
        if examples:
            observations.setTextFormat(Qt.TextFormat.PlainText)
            errors+="\n"+"\n".join(examples[-5:])
        observations.setText(f'{errors}　·　使用辅助 {item["hints"]} 次'+("\n停留　"+focus if focus else ""))
        parts=[]
        for r in item["rounds"][-6:]:
            result=STATES[r["state"]]
            if r["mode"]=="reviewer" and r["ease"]:result=["","Again","Hard","Good","Easy"][r["ease"]]
            elif r["errors"]:result=fields(r["errors"])
            elif r["independent"]:result="独立全对"
            parts.append(f'{MODES.get(r["mode"],r["mode"])} {sec(r["ms"])} · {result}')
        forms=item["b1"].get("by_form") or {}
        rounds.setText(" → ".join(parts)+("\n样题词形　"+"、".join(f"{k} × {sum(n)}" for k,n in forms.items()) if forms else ""))
        compare=reports.comparison_text(item)
        advice.setText(item["reason"]+" "+item["drill"]+("\n"+compare if compare else ""))
        a=next((a for a in rep.get("ai",{}).get("items",[]) if a["id"]==item["id"]),None)
        model.setVisible(bool(a))
        if a:model.setText("AI 推测　"+a["hypothesis"]+"\n提速练习　"+a["exercise"]+"\n下次验证　"+a["check"])
    view.currentCellChanged.connect(show)
    view.setCurrentCell(selected_row,0)
    view.selectRow(selected_row)
    show()

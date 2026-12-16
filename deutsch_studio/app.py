"""Host lifecycle, collection operations and network reconciliation."""
import time
from dataclasses import dataclass
from pathlib import Path

from aqt import gui_hooks, mw
from aqt.qt import QAction, QTimer
from aqt.operations import QueryOp,CollectionOp
from aqt.utils import tooltip
from anki.collection import OpChanges

from .bridge import config,fetch,report
from .anki_adapter import reconcile,prepare_delivery
from .state import State,folder_for,put
from .knowledge import apply
from .separation import Separation
from .time_ui import NativeClock,run_export

runtime=None


@dataclass
class Applied:
    changes:object
    message:str


class Runtime:
    def __init__(self,main,profile):
        self.main=main
        self.profile=str(Path(profile).resolve())
        self.db=State(folder_for(self.profile))
        self.active=True
        self.busy=False
        self.window=None
        self.last_request=0
        self.time_error=""
        self.export_busy=False
        self.export_timer=QTimer(main)
        self.export_timer.setSingleShot(True)
        self.export_timer.timeout.connect(lambda:run_export(self))
        self.separation=Separation(main)
        self.reviewer_clock=NativeClock(self)
        self.timer=QTimer(main)
        self.timer.setInterval(60000)
        self.timer.timeout.connect(self.tick)
        if not config(self.db)["disabled"]:
            self.separation.attach()
            self.timer.start()
            QTimer.singleShot(250,self.recheck)
            QTimer.singleShot(2400,self.tick)

    def recheck(self):
        if not self.same():return
        QueryOp(parent=self.main,op=lambda col:reconcile(col,self.db),
                success=lambda _:self.time_changed()).failure(self.failed).run_in_background()

    def time_changed(self):
        if self.active:self.export_timer.start(550)

    def enable_features(self,enabled):
        if enabled:
            self.separation.attach()
            self.timer.start()
            self.time_changed()
        else:
            self.reviewer_clock.clear()
            self.separation.detach()
            self.timer.stop()

    def same(self):
        return self.active and self.main.col and str(Path(self.main.pm.profileFolder()).resolve())==self.profile

    def stop(self):
        self.active=False
        self.reviewer_clock.clear()
        self.reviewer_clock.deleteLater()
        self.separation.detach()
        self.export_timer.stop()
        self.export_timer.deleteLater()
        self.timer.stop()
        self.timer.deleteLater()
        if self.window:
            self.window.close()
        if not self.export_busy:
            try:
                from .reports import refresh
                refresh(self.db)
            except Exception as exc:
                self.time_error=type(exc).__name__

    def open(self):
        from .ui import Studio
        if not self.same():
            return
        if self.main.state=="review":
            tooltip("请先完成或退出当前原生复习，答题草稿不会被替换。")
            return
        if self.window:
            self.window.raise_()
            self.window.activateWindow()
            return
        self.window=Studio(self)
        self.window.finished.connect(self.closed)
        self.window.show()
        self.tick()

    def closed(self,*args):
        self.window=None

    def tick(self,manual=False):
        if not self.same() or self.busy or self.main.state=="review":
            return
        cfg=config(self.db)
        if cfg["disabled"] or not (manual or cfg["sync"] or cfg["push"] or
                                   (cfg["ai"]["enabled"] and self.db.due("ai",limit=1))):
            return
        if not manual and time.time()-self.last_request<cfg["sync_minutes"]*60:
            return
        self.last_request=time.time()
        self.busy=True
        def job(_):
            return fetch(self.db,self.profile,manual=manual,active=lambda:self.active and not config(self.db)["disabled"])
        def network(_=None):
            if self.active:
                QueryOp(parent=self.main,op=job,success=self.received).without_collection().failure(self.failed).run_in_background()
        if cfg["push"]:
            QueryOp(parent=self.main,op=lambda col:prepare_delivery(col,self.db),success=network).failure(self.failed).run_in_background()
        else:
            network()

    def failed(self,exc):
        self.finish("同步暂停 · "+type(exc).__name__)

    def finish(self,msg):
        self.busy=False
        if not self.same():
            return
        self.db.set("last_sync",time.strftime("%m-%d %H:%M")+"　"+msg)
        if self.window:
            self.window.status(self.db.get("last_sync"))

    def received(self,ret):
        if not self.same() or not ret or config(self.db)["disabled"]:
            self.busy=False
            return
        rows=ret.get("rows",[])
        prior=self.db.get("preview")
        if prior and "rows" in ret:
            old={row["id"]:row for row in prior["rows"]}
            changed={row.get("card_id") for row in rows if row.get("card_id")}
            retained=[r for r in old.values() if not r.get("card_id") or r["card_id"] not in changed]
            fresh={r["id"] for r in rows}
            rows=[r for r in retained if r["id"] not in fresh]+rows
            ret["rows"]=rows
            ret["page_times"]={**prior.get("page_times",{}),**ret.get("page_times",{})}
        if not rows:
            if "rows" in ret:
                self.confirmed(ret)
            self.finish(ret["status"])
            return
        self.db.set("preview",ret)
        if self.main.state=="review" or self.window and self.window.page not in ("home","diagnostics"):
            self.finish("已暂存新知识，练习结束后处理")
            return
        if not config(self.db)["auto_import"]:
            def previewed(plan):
                if not self.same():return
                if all(r["action"]=="same" for r in plan):
                    self.confirmed(ret)
                    self.finish("已核对 · 无内容变化")
                else:
                    self.finish("预览 · "+report(plan)+" · 在诊断页应用")
            QueryOp(parent=self.main,op=lambda col:apply(col,self.db,rows)[0],
                    success=previewed).failure(self.failed).run_in_background()
        else:
            self.apply_pending(auto=True)

    def confirmed(self,ret):
        with self.db.transaction() as c:
            if ret.get("watermark"):
                put(c,"watermark",ret["watermark"])
            if ret.get("page_times"):
                put(c,"page_times",ret["page_times"])
            put(c,"preview",None)
            put(c,"staged_times",None)

    def apply_pending(self,auto=False):
        ret=self.db.get("preview")
        if not ret or not self.same() or self.main.state=="review":
            self.finish("没有待应用预览")
            return
        self.busy=True
        def op(col):
            cfg=config(self.db)
            if not self.active or cfg["disabled"] or auto and not cfg["auto_import"] or str(Path(col.path).resolve().parent)!=self.profile:
                raise ValueError("已取消写入")
            plan,changes=apply(col,self.db,ret["rows"],allow=True)
            return Applied(changes or OpChanges(),report(plan))
        def done(result):
            if not self.same():return
            self.confirmed(ret)
            self.finish("已应用 · "+result.message)
        CollectionOp(self.main,op).success(done).failure(self.failed).run_in_background()


def on_close():
    global runtime
    if runtime:
        runtime.stop()
    runtime=None

def on_open():
    global runtime
    on_close()
    if mw.col:
        try:
            runtime=Runtime(mw,mw.pm.profileFolder())
        except Exception as exc:
            tooltip("Deutsch Studio 已安全暂停 · "+type(exc).__name__)

def launch():
    if not runtime:
        on_open()
    if runtime:
        runtime.open()

def toolbar(links,bar):
    links.append(bar.create_link("deutschStudio","德语冲刺",launch,tip="Deutsch Studio · 冲刺与长期记忆"))

def on_undo(*_):
    if runtime:
        runtime.recheck()

def review_clock(action,*args):
    if runtime and runtime.active:
        try:
            getattr(runtime.reviewer_clock,action)(*args)
        except Exception as exc:
            runtime.reviewer_clock.problem(exc)

def vocabulary_only(text,card,kind):
    if not runtime or not runtime.active:return text
    text=runtime.separation.render(text,card,kind)
    if kind=="reviewAnswer":
        m=runtime.reviewer_clock.meter
        if m and m.cid==card.id and getattr(m,"capture_fields",False):
            text+=f'<span hidden id="ds-reviewed-{m.token}"></span>'
    return text

def capture_rating(decision,reviewer,card):
    if decision[0] and runtime and runtime.active:
        try:runtime.reviewer_clock.capture(reviewer,card)
        except Exception as exc:runtime.time_error=type(exc).__name__
    return decision

def synced():
    if runtime:
        runtime.recheck()
        runtime.last_request=0
        runtime.tick()

def install():
    action=QAction("Deutsch Studio · 德语冲刺",mw)
    action.triggered.connect(launch)
    mw.form.menuTools.addAction(action)
    gui_hooks.profile_did_open.append(on_open)
    gui_hooks.profile_will_close.append(on_close)
    gui_hooks.top_toolbar_did_init_links.append(toolbar)
    gui_hooks.sync_did_finish.append(synced)
    gui_hooks.state_did_undo.append(on_undo)
    gui_hooks.card_will_show.append(vocabulary_only)
    gui_hooks.reviewer_did_show_question.append(lambda c:review_clock("question",c))
    gui_hooks.reviewer_did_show_answer.append(lambda c:review_clock("answer",c))
    gui_hooks.reviewer_will_answer_card.append(capture_rating)
    gui_hooks.reviewer_did_answer_card.append(lambda r,c,e:review_clock("rated",r,c,e))
    gui_hooks.reviewer_will_end.append(lambda:review_clock("clear"))

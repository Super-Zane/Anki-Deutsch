"""Standalone AI writing flow. A paused word exercise remains untouched."""
import json
from copy import deepcopy
from PyQt6.QtCore import Qt,QTimer
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QComboBox,QGridLayout,QLineEdit,QPlainTextEdit,QSpinBox,QMessageBox

from . import output
from .output_tasks import STRUCTURES
from .ui import label,button,row,panel

class Answer(QPlainTextEdit):
    def __init__(self,w,submit):
        super().__init__()
        self.w=w
        self.submit=submit
        self.setAcceptDrops(False)
        self.setTabChangesFocus(True)
        self.setPlaceholderText("在这里写一句完整的德语…")
        self.setAccessibleName("B1 造句作答")
        self.setMinimumHeight(95)
        self.setMaximumHeight(155)

    def keyPressEvent(self,event):
        if event.key() in (Qt.Key.Key_Enter,Qt.Key.Key_Return) and event.modifiers()!=Qt.KeyboardModifier.ShiftModifier:
            if not event.isAutoRepeat():self.submit()
            event.accept()
            return
        if event.key()==Qt.Key.Key_Escape:
            if self.w.isMaximized():self.w.toggle_maximized()
            else:self.w.pause()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self,source):
        if self.isReadOnly():return
        self.w.output_state["assisted"]=True
        self.w.status("已粘贴。本题可批改，不记为独立完成。")
        super().insertFromMimeData(source)

def show_output(w):
    w.native=False
    b=w.reset_page("output_home")
    s=output.stats(w.db,w.engine.day)
    b.addLayout(row(label("输出练习","title"),None,button("练习记录",lambda:history(w)),button("返回首页",w.home)))
    b.addWidget(label(f'今日完成 {s["total"]} 句　·　独立通过 {s["independent"]} 句　·　需要再练 {s["missed"]} 句',"muted"))
    old=w.db.get(output.SESSION) or {}
    if old and old.get("stage")!="done":
        b.addWidget(button(f'继续上次造句　{old["index"]+1} / {len(old["items"])}',lambda:render(w,old),"primary"))
    box,v=panel()
    v.addWidget(label("已学词汇　×　B1 句型","headline"))
    subtitle=label("正在核对原生复习和冲刺记录…","muted")
    v.addWidget(subtitle)
    scope=QComboBox()
    for value,name in (("all","全部已学词"),("B1","已学 B1 词汇"),("A2","已学 A2 词汇"),
                       ("slow","近七天耗时词"),("missed","上次造句未通过的词")):scope.addItem(name,value)
    structure=QComboBox()
    structure.addItem("自动搭配　·　优先复练错题","")
    for k,n in STRUCTURES.items():structure.addItem(n,k)
    query=QLineEdit()
    query.setPlaceholderText("德语词或中文义项，可留空")
    count=QSpinBox()
    count.setRange(1,10);count.setValue(3)
    grid=QGridLayout()
    grid.setVerticalSpacing(9);grid.setHorizontalSpacing(18)
    for i,(name,control) in enumerate((("选词范围",scope),("目标结构",structure),("指定单词",query),("本组题量",count))):
        grid.addWidget(label(name),i,0);grid.addWidget(control,i,1)
    v.addLayout(grid)
    pool=[]
    def start():
        if w.locked or not pool:return
        try:a=output.plan(w.db,pool,count.value(),structure.currentData(),scope.currentData(),query.text())
        except ValueError as e:
            w.status(str(e));return
        if old and old.get("stage")!="done" and QMessageBox.question(w,"开始新的输出练习",
                "这会替换上次未完成的造句计划和草稿。背词进度、已批改的句子都会保留。继续吗？")!=QMessageBox.StandardButton.Yes:
            return
        output.save(w.db,a,replace=True)
        render(w,a)
    begin=button("让 AI 出题",start,"primary")
    enabled=w.cfg["ai"]["enabled"] and w.cfg["ai"]["free_confirmed"]
    begin.setEnabled(False)
    w.output_controls=dict(scope=scope,structure=structure,query=query,count=count,begin=begin)
    query.returnPressed.connect(begin.click)
    v.addLayout(row(begin,None,label("每次出 1 题，按需生成下一题","muted")))
    b.addWidget(box)
    b.addWidget(label("先看中文情境，再用指定词和句型自由表达。AI 分别检查意思、语法和指定要求。"))
    b.addWidget(label("出题时仅发送目标词、义项和句型，提交时发送题目与作答。每题通常使用两次调用。不会改变背词进度、用时或原生排程。","muted"))
    def loaded(words):
        pool.extend(words)
        subtitle.setText(f"可选 {len({i['lex'] for i in pool})} 个已学词，覆盖 {len(pool)} 个义项。已排除只导入或预览过的词。")
        begin.setEnabled(bool(pool) and enabled)
        if not enabled:w.status("请在设置中启用已确认免费的 AI。已有练习记录仍可离线查看。")
        elif not pool:w.status("先完成一次词汇练习，再来进行造句。")
        else:w.status("已学词来自本机复习和已提交的有效冲刺练习。每组自动去重。")
    day=w.engine.day
    w.query(lambda col:output.learned(col,w.db,day),loaded)

def history(w):
    b=w.reset_page("output_history")
    b.addLayout(row(label("最近的输出练习","title"),None,button("返回",w.output)))
    past=output.past(w.db)
    if not past:b.addWidget(label("还没有已确认的输出练习记录。"))
    for event in past:
        q=json.loads(event["question"])
        v=json.loads(event["feedback"])
        box,body=panel()
        text="独立完成" if event["passed"] and not event["assisted"] else "辅助完成" if event["passed"] else "建议再练"
        body.addWidget(label(event["day"]+"　·　"+event["word"]+"　·　"+text,"eyebrow"))
        body.addWidget(label(STRUCTURES.get(event["structure"],"")+"　"+q["prompt"]))
        body.addWidget(label(event["answer"],"headline"))
        body.addWidget(label(v["explanation"]))
        body.addWidget(label("参考表达　"+q["reference"],"muted"))
        b.addWidget(box)
    w.status("显示最近 50 句。撤销、未提交和待复核的记录不会计入。")

def persist(w):
    a=w.output_state
    a["draft"]=w.sentence_edit.toPlainText()
    output.save(w.db,a)

def render(w,a):
    w.output_state=a
    if a["stage"]=="done":
        b=w.reset_page("output_done")
        b.addWidget(label("本组输出练习已结束","title"))
        b.addWidget(label(f'独立通过 {a["passed"]} 句　·　需再练 {a["missed"]} 句　·　跳过 {a["skipped"]} 句',"headline"))
        b.addLayout(row(button("再练一组",w.output,"primary"),button("查看记录",lambda:history(w)),button("回到首页",w.home),None))
        w.status("输出练习已单独保存。下次可以直接选择上次造句未通过的词。")
        return
    item=output.current(a)
    u=item["unit"]
    title=f'输出练习　·　第 {a["index"]+1} / {len(a["items"])} 题'
    subtitle=STRUCTURES[item["structure"]]
    if a["stage"]=="new":
        b=w.reset_page("output_pending")
        b.addWidget(label(title,"eyebrow"))
        b.addWidget(label("正在生成新的 B1 情境…","title"))
        b.addWidget(label(u["word"]+"　·　"+subtitle))
        b.addLayout(row(button("暂停",w.pause),None))
        w.locked=True
        def ready(res):
            w.locked=False
            if res.get("status")!="ok":
                return blocked(w,a,res.get("message","暂时无法出题。已保留计划。"),res.get("status")=="invalid")
            try:render(w,output.set_question(w.db,a,res["exercise"]))
            except ValueError as e:w.problem(e)
        w.query(lambda _:output.generate(w.db,w.owner.profile,a),ready,network=True,
                fail=lambda e:ready(dict(message=str(e) if isinstance(e,ValueError) else "出题暂时不可用，已保留计划。")))
        return
    q=a["question"]
    b=w.reset_page("output_"+a["stage"])
    b.addLayout(row(label(title,"eyebrow"),None,label("B1　/　"+subtitle,"muted")))
    card,v=panel()
    v.addWidget(label(u["word"],"title"))
    v.addWidget(label(u["fields"]["meaning"][0]+"　·　"+subtitle,"eyebrow"))
    v.addWidget(label(q["prompt"],"headline"))
    b.addWidget(card)
    if a["stage"]=="answer":
        def skip():
            if w.locked:return
            w.save_timer.stop()
            render(w,output.advance(w.db,a,skip=True))
        def submit():
            if w.locked or w.page!="output_answer":return
            raw=editor.toPlainText()
            if not raw.strip() or len(raw)>1000:
                w.status("请用 1 到 1000 个字符作答。");return
            w.save_timer.stop()
            persist(w)
            try:output.make_grade(q,raw)
            except ValueError as e:w.status(str(e));return
            w.locked=True
            editor.setReadOnly(True)
            send.setEnabled(False)
            submitted=deepcopy(a)
            w.status("AI 正在分别检查语义、语法和指定要求。按 Esc 可离开，草稿已保存。")
            def judged(res):
                w.locked=False
                if res.get("status")!="ok":
                    editor.setReadOnly(False);send.setEnabled(True);editor.setFocus()
                    w.status(res.get("message","暂未获得确定结果。已保存原句，可以稍后重试。"))
                    return
                try:render(w,output.record(w.db,submitted,res["feedback"],w.cfg))
                except ValueError as e:w.problem(e)
            w.query(lambda _:output.grade(w.db,w.owner.profile,submitted),judged,network=True,fail=lambda _:judged({}))
        editor=Answer(w,submit)
        w.sentence_edit=editor
        editor.setPlainText(a.get("draft",""))
        editor.textChanged.connect(w.queue_draft)
        send=button("提交批改　↵",submit,"primary")
        v.addWidget(editor)
        b.addLayout(row(send,button("跳过",skip),None,button("暂停",w.pause)))
        b.addWidget(label("可以自由组织句子，保留目标词义和指定结构。请避免在例句中填写真实个人信息。","muted"))
        w.status("Enter 提交　·　Shift + Enter 换行　·　Esc 保存草稿并返回首页" if not a["assisted"] else "本题已参考过答案或使用粘贴，不计独立正确。")
        editor.setFocus()
        return
    feedback=a["feedback"]
    ok=feedback["passed"]
    v.addWidget(label(a["draft"]))
    details,body=panel()
    text="独立完成" if ok and not a["assisted"] else "辅助完成" if ok else "建议再练"
    body.addWidget(label(text,"good" if ok else "bad"))
    marks=[]
    for title,k in (("语义","semantic"),("语法","grammar"),("指定词与结构","target")):
        val=feedback[k]
        marks.append(label(("✓ " if val else "× " if val is False else "？")+title,"good" if val else "bad"))
    body.addLayout(row(*marks,None))
    body.addWidget(label(feedback["explanation"]))
    if feedback["correction"]:body.addWidget(label("修改建议　"+feedback["correction"]))
    body.addWidget(label("参考表达　"+q["reference"],"muted"))
    if feedback["alternatives"]:body.addWidget(label("另一种说法　"+feedback["alternatives"][0],"muted"))
    if feedback["next_step"]:body.addWidget(label("下次练习　"+feedback["next_step"],"muted"))
    b.addWidget(details)
    def reverse():
        try:render(w,output.undo(w.db,a))
        except ValueError as e:w.status(str(e))
    go=button("下一题　↵" if a["index"]+1<len(a["items"]) else "查看本组结果　↵",
              lambda:render(w,output.advance(w.db,a)),"primary")
    b.addLayout(row(go,button("撤销并重写",reverse),None,button("暂停",w.pause)))
    go.setAutoDefault(True)
    go.setDefault(True)
    go.setFocus()
    w.status("语义和语法正确时，仍需满足本题的词汇与句型要求。")

def blocked(w,a,message,invalid=False):
    b=w.reset_page("output_blocked")
    b.addWidget(label("练习计划已保留","title"))
    b.addWidget(label(message))
    def retry():
        render(w,output.advance(w.db,a,regenerate=True) if invalid else a)
    b.addLayout(row(button("换道题" if invalid else "重试",retry,"primary"),
                    button("跳过这个词",lambda:render(w,output.advance(w.db,a,skip=True))),
                    button("返回首页",w.home),None))
    w.status("没有判定正误，背词记录保持不变。")

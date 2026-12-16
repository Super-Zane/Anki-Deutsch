"""Practice and sync live in this file, never in Anki's scheduling tables."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def uid():
    return uuid4().hex


def folder_for(profile):
    return Path(__file__).resolve().parent / "user_files" / digest(str(Path(profile).resolve()))[:20]


class State:
    """Short-lived connections let the GUI and network worker own separate transactions."""
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = self.folder / "training.sqlite3"
        with self.transaction() as c:
            version = c.execute("pragma user_version").fetchone()[0]
            if version > 4:
                raise ValueError("本地学习库版本较新，请先升级插件")
            if not version:
                for stmt in (
                    "CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT NOT NULL)",
                    "CREATE TABLE fields(k TEXT PRIMARY KEY, v TEXT NOT NULL)",
                    "CREATE TABLE attempts(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, day TEXT, topic TEXT, word TEXT, mode TEXT, ms INTEGER, result TEXT, prior TEXT, undone INTEGER DEFAULT 0)",
                    "CREATE INDEX daily ON attempts(day,undone)",
                    "CREATE TABLE outbox(id TEXT PRIMARY KEY, lane TEXT, body TEXT, due REAL, tries INTEGER DEFAULT 0, receipt INTEGER DEFAULT 0, error TEXT DEFAULT '', status TEXT DEFAULT 'ready')",
                    "CREATE TABLE mappings(id TEXT PRIMARY KEY, nid INTEGER, guid TEXT, fingerprint TEXT, row TEXT, status TEXT)",
                    "CREATE INDEX by_note ON mappings(nid)",
                    "CREATE TABLE native(id TEXT PRIMARY KEY, cid INTEGER, mark TEXT UNIQUE, status TEXT, at REAL, rating INTEGER)",
                    "CREATE TABLE issues(id TEXT PRIMARY KEY, reason TEXT, body TEXT)",
                    "PRAGMA user_version=1",
                ):
                    c.execute(stmt)
            if version < 2:
                c.execute("ALTER TABLE native ADD COLUMN revlog INTEGER")
                c.execute("ALTER TABLE native ADD COLUMN detail TEXT")
                c.execute("PRAGMA user_version=2")
            if version < 3:
                # Keep per-day time slices apart from graded attempts. A question
                # can span two study days or be abandoned before it is graded.
                c.execute("""CREATE TABLE word_time(
                    day TEXT, token TEXT, lex TEXT NOT NULL, word TEXT NOT NULL, mode TEXT,
                    ms INTEGER NOT NULL CHECK(ms>=0), started REAL, updated REAL,
                    state TEXT, focus TEXT, detail TEXT, target TEXT, zone TEXT, rollover INTEGER,
                    cid INTEGER, log_id INTEGER, ease INTEGER, topic TEXT, PRIMARY KEY(day,token))""")
                c.execute("CREATE INDEX time_word ON word_time(day,lex)")
                c.execute("CREATE INDEX time_token ON word_time(token)")
                c.execute("CREATE INDEX time_receipt ON word_time(log_id) WHERE log_id IS NOT NULL")
                c.execute("CREATE TABLE time_dirty(day TEXT PRIMARY KEY, rev TEXT NOT NULL)")
                c.execute("PRAGMA user_version=3")
            if version < 4:
                c.execute("""CREATE TABLE output_attempts(
                      id TEXT PRIMARY KEY, day TEXT, at REAL, topic TEXT, lex TEXT, word TEXT,
                      structure TEXT, passed INTEGER, assisted INTEGER, question TEXT, answer TEXT,
                      feedback TEXT, undone INTEGER DEFAULT 0)""")
                c.execute("CREATE INDEX output_by_day ON output_attempts(day,undone)")
                c.execute("CREATE INDEX output_by_topic ON output_attempts(topic,structure,at)")
                c.execute("PRAGMA user_version=4")
        os.chmod(self.file, 0o600)

    @contextmanager
    def transaction(self, *, write=True):
        c = sqlite3.connect(self.file, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            with c:
                if write:
                    c.execute("BEGIN IMMEDIATE")
                yield c
        finally:
            c.close()

    def get(self, k, default=None):
        with self.transaction(write=False) as c:
            return read(c, k, default)

    def set(self, k, value):
        with self.transaction() as c:
            put(c, k, value)

    def fields(self):
        with self.transaction(write=False) as c:
            return {k:json.loads(v) for k,v in c.execute("SELECT k,v FROM fields")}

    def summary(self, day):
        with self.transaction(write=False) as c:
            rows = c.execute("SELECT * FROM attempts WHERE day=? AND undone=0 ORDER BY seq", (day,)).fetchall()
            old = set(x[0] for x in c.execute("SELECT DISTINCT word FROM attempts WHERE day<? AND undone=0 AND word!=''",(day,)))
            old_topics = set(x[0] for x in c.execute("SELECT DISTINCT topic FROM attempts WHERE day<? AND undone=0 AND word='' AND json_extract(result,'$.passed')=1",(day,)))
            active = c.execute("SELECT ms FROM attempts WHERE undone=0 AND ms>0 ORDER BY seq DESC LIMIT 200").fetchall()
        words, topics, passed, errors = set(), set(), set(), {}
        attempts = cross = cross_ok = transfer = transfer_ok = 0
        for row in rows:
            r = json.loads(row["result"])
            if row["mode"] != "recognize" and r.get("valid"):
                if row["word"]:
                    words.add(row["word"])
                elif r.get("passed"):
                    topics.add(row["topic"])
                if r.get("passed"):
                    passed.add(row["topic"])
            for f in r["graded"].values():
                e = f.get("error")
                if f.get("correct") is not None:
                    attempts += 1
                if f.get("correct") is False:
                    errors[e] = errors.get(e,0)+1
                if f.get("cross"):
                    cross += 1
                    cross_ok += int(f["independent"])
                if f.get("transfer"):
                    transfer += 1
                    transfer_ok += int(f["independent"])
        ms = sum(r["ms"] for r in rows)
        return dict(attempts=len(rows), words=len(words-old), unique=len(words),
                    topics=len(topics-old_topics), passed=len(passed), ms=ms,
                    errors=errors, fields=attempts, cross=[cross_ok,cross], transfer=[transfer_ok,transfer],
                    avg_ms=round(sum(min(180000,x[0]) for x in active)/len(active)) if active else 25000,
                    estimated=not active)

    def enqueue(self, lane, event, delay=0):
        with self.transaction() as c:
            enqueue(c, lane, event, delay)

    def due(self, lane, limit=12, now=None):
        with self.transaction(write=False) as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM outbox WHERE status='ready' AND lane=? AND due<=? ORDER BY due LIMIT ?",
                (lane, time.time() if now is None else now, limit))]

    def receipt(self, eid, expected=None):
        with self.transaction() as c:
            if expected is not None and not c.execute(
                    "SELECT 1 FROM outbox WHERE id=? AND body=? AND lane='notion' AND due<=?",
                    (eid,expected,time.time())).fetchone():
                raise ValueError("日报已更新，取消旧版发送")
            if c.execute("UPDATE outbox SET receipt=1 WHERE id=? AND status='ready'", (eid,)).rowcount != 1:
                raise ValueError("事件已撤销或已处理")

    def ack(self, eid, status="sent"):
        with self.transaction() as c:
            c.execute("UPDATE outbox SET status=?,error='' WHERE id=? AND status='ready'",(status,eid))

    def retry(self, eid, code, *, later=0, permanent=False, clear=False):
        with self.transaction() as c:
            row = c.execute("SELECT tries FROM outbox WHERE id=?", (eid,)).fetchone()
            if row:
                wait = max(later, min(21600, 30 * (2**min(row[0],10))))
                c.execute("UPDATE outbox SET tries=tries+1,due=?,error=?,status=?,receipt=CASE WHEN ? THEN 0 ELSE receipt END WHERE id=? AND status='ready'",
                          (time.time()+wait,code[:70],"review" if permanent else "ready",clear,eid))

    def metrics(self):
        with self.transaction(write=False) as c:
            out = {r[0]+"/"+r[1]:r[2] for r in c.execute("SELECT lane,status,count(*) FROM outbox GROUP BY lane,status")}
            out["issues"] = c.execute("SELECT count(*) FROM issues").fetchone()[0]
            out["mapped"] = c.execute("SELECT count(*) FROM mappings").fetchone()[0]
            out["unclear"] = c.execute("SELECT count(*) FROM native WHERE status='reserved'").fetchone()[0]
            return out


def read(c, key, default=None):
    row = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(c, key, value):
    c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)",(key,dump(value)))


def enqueue(c, lane, event, delay=0):
    c.execute("INSERT OR IGNORE INTO outbox(id,lane,body,due) VALUES(?,?,?,?)",
              (event["id"],lane,dump(event),time.time()+delay))

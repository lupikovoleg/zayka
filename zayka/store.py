"""База: очередь команд, исходящие, разрешения, напоминания."""
import json
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(
  id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT UNIQUE, text TEXT,
  status TEXT DEFAULT 'new', message_id INTEGER, created REAL, started REAL);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, text TEXT, buttons TEXT, html INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS perms(nonce TEXT PRIMARY KEY, turn TEXT, key TEXT, state TEXT DEFAULT 'open', alive REAL);
CREATE TABLE IF NOT EXISTS voices(ext_id TEXT PRIMARY KEY, file_id TEXT, source TEXT, message_id INTEGER,
  state TEXT DEFAULT 'pending', first_seen REAL);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, due REAL, text TEXT);
"""
# inbox.status: files (вложения ещё скачиваются) -> new -> running -> done | failed; running после перезапуска -> unsure
# (сам не повторяется). Ход жив, пока есть строка running с его turn.
COLUMNS = {"lane": "TEXT DEFAULT 'main'", "turn": "TEXT", "title": "TEXT", "dir": "TEXT", "result": "TEXT",
           "tokens": "INTEGER DEFAULT 0", "progress": "REAL", "told": "TEXT", "reply": "TEXT",
           "module": "TEXT",     # чьё это тихое задание (lane='job')
           # mixed: в ход попало пересланное; seen: команды Зайки отдали ему почту, чаты, записи или прошлые диалоги
           "mixed": "INTEGER DEFAULT 0", "seen": "INTEGER DEFAULT 0"}


def connect(extra=""):
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    con = sqlite3.connect(config.home() / "zayka.db", timeout=30)
    con.executescript(SCHEMA + extra)
    if missing(con):
        con.execute("BEGIN IMMEDIATE")      # рядом базу может обновлять другой процесс, поэтому смотрим ещё раз
        with con:
            for name in missing(con):
                con.execute(f"ALTER TABLE inbox ADD COLUMN {name} {COLUMNS[name]}")
    return con


def missing(con):
    have = {row[1] for row in con.execute("PRAGMA table_info(inbox)")}
    return [name for name in COLUMNS if name not in have]


def alive(con, turn):
    return bool(turn and con.execute("SELECT 1 FROM inbox WHERE turn=? AND status='running'", (turn,)).fetchone())


def mark_seen(con, turn):
    """В ход попал чужой текст. В основном разговоре он остаётся до /new, поэтому и отметка держится до /new."""
    con.execute("UPDATE inbox SET seen=1 WHERE turn=?", (turn,))
    if con.execute("SELECT 1 FROM inbox WHERE turn=? AND lane='main'", (turn,)).fetchone():
        put(con, "seen_in", [get(con, "epoch")])


def seen(con, turn):
    row = con.execute("SELECT seen, lane FROM inbox WHERE turn=?", (turn,)).fetchone()
    return bool(row and (row[0] or row[1] == "main" and get(con, "seen_in") == [get(con, "epoch")]))


def get(con, k, default=None):
    row = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(con, k, v):
    con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))


def enqueue(con, source, ext_id, text, message_id=None):
    cur = con.execute("INSERT OR IGNORE INTO inbox(source,ext_id,text,message_id,created) VALUES(?,?,?,?,?)",
                      (source, ext_id, text, message_id, time.time()))
    return cur.lastrowid if cur.rowcount else None


def background(con, module, ext_id, text):
    """Тихое задание модуля. Источник scout даёт ему только чтение, чей бы модуль ни просил."""
    iid = enqueue(con, "scout", ext_id, text)
    if iid:
        con.execute("UPDATE inbox SET lane='job', module=? WHERE id=?", (module, iid))
    return iid


def notify(con, text, buttons=None, html=False):
    """Сообщение владельцу. Лежит в базе, пока не уйдёт. buttons: [[подпись, callback_data], ...]"""
    con.execute("INSERT INTO outbox(text,buttons,html) VALUES(?,?,?)",
                (text, json.dumps(buttons, ensure_ascii=False) if buttons else None, int(html)))

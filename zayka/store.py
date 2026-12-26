"""База: очередь команд, исходящие, разрешения, напоминания."""
import json
import secrets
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
CREATE TABLE IF NOT EXISTS grants(nonce TEXT PRIMARY KEY, turn TEXT, kind TEXT, folder TEXT, risk TEXT, body TEXT,
  state TEXT DEFAULT 'offered', made REAL, at REAL);
CREATE TABLE IF NOT EXISTS passed(at REAL, turn TEXT, what TEXT);
CREATE TABLE IF NOT EXISTS corrections(id INTEGER PRIMARY KEY, iid INTEGER, text TEXT, at REAL, given INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS voices(ext_id TEXT PRIMARY KEY, file_id TEXT, source TEXT, message_id INTEGER,
  state TEXT DEFAULT 'pending', first_seen REAL);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, due REAL, text TEXT);
CREATE TABLE IF NOT EXISTS routines(id INTEGER PRIMARY KEY, rule TEXT, words TEXT, text TEXT, state TEXT DEFAULT 'on',
  next REAL, last REAL, fails INTEGER DEFAULT 0, made REAL);
CREATE TABLE IF NOT EXISTS spend(day TEXT, what TEXT, brain TEXT, link TEXT, model TEXT, runs INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
  input INTEGER DEFAULT 0, cache_write INTEGER DEFAULT 0, cache_read INTEGER DEFAULT 0, output INTEGER DEFAULT 0, usd REAL,
  PRIMARY KEY(day,what,brain,link,model));
"""
# inbox.status: files (вложения ещё скачиваются) -> new -> running -> done | failed; running после перезапуска -> unsure
# (сам не повторяется). Ход жив, пока есть строка running с его turn.
COLUMNS = {"lane": "TEXT DEFAULT 'main'", "turn": "TEXT", "title": "TEXT", "dir": "TEXT", "result": "TEXT",
           "tokens": "INTEGER DEFAULT 0", "progress": "REAL", "told": "TEXT", "reply": "TEXT",
           "module": "TEXT",     # чьё это тихое задание (lane='job')
           # mixed: в ход попало пересланное; seen: команды Зайки отдали ему почту, чаты, записи или прошлые диалоги
           "mixed": "INTEGER DEFAULT 0", "seen": "INTEGER DEFAULT 0"}


# name: название от владельца; gone: когда удалил, вернуть можно KEEP дней; why: почему не вышло в последний раз
ROUTINES = {"name": "TEXT DEFAULT ''", "gone": "REAL", "why": "TEXT DEFAULT ''"}


def connect(extra=""):
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    con = sqlite3.connect(config.home() / "zayka.db", timeout=30)
    con.executescript(SCHEMA + extra)
    if missing(con):
        con.execute("BEGIN IMMEDIATE")      # рядом базу может обновлять другой процесс, поэтому смотрим ещё раз
        with con:
            for table, name, kind in missing(con):
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    return con


def missing(con):
    return [(table, name, kind) for table, columns in (("inbox", COLUMNS), ("routines", ROUTINES))
            for have in [{row[1] for row in con.execute(f"PRAGMA table_info({table})")}] for name, kind in columns.items() if name not in have]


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


def mark_web(con, turn):
    """В ход попало что-то из интернета, загрузок или подключённого сервиса. Отметка слабее seen: важна только режиму без вопросов, лишних кнопок и
    проверок адресов не добавляет. В основном разговоре держится до /new."""
    row = turn and con.execute("SELECT lane FROM inbox WHERE turn=?", (turn,)).fetchone()
    if row and not web(con, turn):
        put(con, "web_in", [get(con, "epoch")]) if row[0] == "main" else put(con, "web_turns", [*get(con, "web_turns", []), turn][-50:])


def web(con, turn):
    row = con.execute("SELECT lane FROM inbox WHERE turn=?", (turn,)).fetchone()
    return bool(row and (row[0] == "main" and get(con, "web_in") == [get(con, "epoch")] or turn in get(con, "web_turns", [])))


def get(con, k, default=None):
    row = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(con, k, v):
    con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))


def enqueue(con, source, ext_id, text, message_id=None):
    cur = con.execute("INSERT OR IGNORE INTO inbox(source,ext_id,text,message_id,created) VALUES(?,?,?,?,?)",
                      (source, ext_id, text, message_id, time.time()))
    return cur.lastrowid if cur.rowcount else None


# ---------- поправки на ходу ----------
# iid: просьба, к которой поправка. given: мозг её получил. Не успел: она станет следующей просьбой, ничего не пропадает.

def correct(con, text):
    """Поправка к основной работе. False: та уже закончилась, поэтому это обычная следующая просьба."""
    con.execute("BEGIN IMMEDIATE")
    with con:
        row = con.execute("SELECT id FROM inbox WHERE status='running' AND lane='main'").fetchone()
        if row:
            con.execute("INSERT INTO corrections(iid,text,at) VALUES(?,?,?)", (row[0], text, time.time()))
        else:
            enqueue(con, "telegram", f"next:{secrets.token_hex(8)}", text)
    return bool(row)


def corrections(con, turn):
    """[(номер, текст)] ещё не полученного этим ходом. Второй раз не отдаёт."""
    find = "SELECT id,text FROM corrections WHERE NOT given AND iid=(SELECT id FROM inbox WHERE turn=? AND status='running') ORDER BY id"
    if not turn or not con.execute(find, (turn,)).fetchone():      # обычно пусто, и писать в базу незачем
        return []
    con.execute("BEGIN IMMEDIATE")
    with con:
        got = con.execute(find, (turn,)).fetchall()
        con.executemany("UPDATE corrections SET given=1 WHERE id=?", [(i,) for i, _ in got])
    return got


def return_corrections(con, got):
    with con:
        con.executemany("UPDATE corrections SET given=0 WHERE id=?", [(i,) for i, _ in got])


def owner_mark(con):
    """Метка, по которой мозг узнаёт слова владельца посреди работы. Чужой текст её не знает."""
    if not get(con, "owner_mark"):
        with con:
            con.execute("INSERT OR IGNORE INTO kv VALUES('owner_mark',?)", (json.dumps(secrets.token_hex(6)),))
    return get(con, "owner_mark")


def background(con, module, ext_id, text):
    """Тихое задание модуля. Источник scout даёт ему только чтение, чей бы модуль ни просил."""
    iid = enqueue(con, "scout", ext_id, text)
    if iid:
        con.execute("UPDATE inbox SET lane='job', module=? WHERE id=?", (module, iid))
    return iid


def notify(con, text, buttons=None, html=False, about=None):
    """Сообщение владельцу. Лежит в базе, пока не уйдёт. buttons: [[подпись, callback_data], ...]. about: см. api.Context."""
    oid = con.execute("INSERT INTO outbox(text,buttons,html) VALUES(?,?,?)",
                (text, json.dumps(buttons, ensure_ascii=False) if buttons else None, int(html))).lastrowid
    if about is not None:
        put(con, f"about:{oid}", about)


# ---------- сообщения, внутри которых слова посторонних ----------
CARDS, CARD_AGE, CARD_FRESH, BLIND = 200, 7 * 86_400, 3600, 120


def card(con, mid, about):
    """Сообщение ушло. mid None: ушло ли и под каким номером, неизвестно, поэтому помним время."""
    now = time.time()
    put(con, "cards", [*(c for c in get(con, "cards", []) if now - c["at"] < CARD_AGE), {"mid": mid, "about": about, "at": now, "told": False}][-CARDS:])


def card_of(con, mid, date=0):
    """Подсказка о сообщении, если внутри него чужие слова, иначе None."""
    cards = get(con, "cards", [])
    return next((c["about"] for c in cards if mid and c["mid"] == mid), None) or next(
        ("" for c in cards if c["mid"] is None and abs((date or 0) - c["at"]) < BLIND), None)


def card_hint(con):
    """Владелец мог написать о недавнем сообщении просто следом, не ответом. О каждом напоминаем мозгу один раз."""
    cards, now = get(con, "cards", []), time.time()
    new = [c for c in cards if not c["told"] and now - c["at"] < CARD_FRESH and c["about"]]
    if new:
        for c in new:
            c["told"] = True
        put(con, "cards", cards)
    return [(c["at"], c["about"]) for c in new[-3:]]

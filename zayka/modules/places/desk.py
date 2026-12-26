"""Группы, где сидит Зайка: кто позвал, что ответить, что спросить у хозяина и что отправить.

Порядок: on_outside кладёт обращение в places_log -> answer_step зовёт закрытую модель -> send_step отправляет.
Слова из групп не становятся командами: в inbox они не попадают, у модели нет ни инструментов, ни файлов, а чат и адресата ставит код.
"""
import json
import re
import threading
import time
from collections import deque

from ... import config
from ...api import Done, NotLoggedIn, Step, ZaykaError
from ...permissions import soft
from ...store import get, put
from ...telegram import ApiError
from ..inbox import sentry
from ..inbox.text import clean, cut, hide, named, tame
from . import mind

DEFAULTS = {"person_hour": 10, "place_day": 60, "gender": "f"}      # ответов человеку в час и группе в день
SCHEMA = """
CREATE TABLE IF NOT EXISTS places(
  chat TEXT PRIMARY KEY, name TEXT, state TEXT, made REAL, manner TEXT DEFAULT '', about TEXT DEFAULT '', project TEXT DEFAULT '',
  root TEXT DEFAULT '', digest TEXT DEFAULT '', pause REAL DEFAULT 0, last INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS places_log(
  id INTEGER PRIMARY KEY, chat TEXT, msg INTEGER, kind TEXT, state TEXT, thread INTEGER, who_id INTEGER, who TEXT, text TEXT DEFAULT '',
  more TEXT DEFAULT '{}', answer TEXT DEFAULT '', sent INTEGER, asked INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, at REAL, due REAL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS places_log_ask ON places_log(chat, msg) WHERE kind='ask';
CREATE INDEX IF NOT EXISTS places_log_state ON places_log(state);
CREATE TABLE IF NOT EXISTS places_facts(id INTEGER PRIMARY KEY, chat TEXT, fact TEXT, who_id INTEGER, who TEXT, msg INTEGER, at REAL);
"""
# places.state: on; ask: добавил не хозяин, ждём его слова; off: её там нет или хозяин отказал
# places_log.kind: ask (позвали), draft (слова хозяина), card (предложенная настройка), digest (сводка)
# state: new -> work -> ready -> sending -> sent; held: ответ не прошёл проверку, скоро покажем хозяину; offered: ждёт кнопки; unsure: не знаем, дошло ли; skip, late, over, failed, old
LATE = 3600                      # на вопрос старше часа не отвечаем: разговор ушёл
KEEP, FACTS_KEEP, CARD_KEEP = 7 * 86_400, 90 * 86_400, 3 * 86_400
FACTS, AUTHOR_FACTS = 300, 30
HELD, HELD_CHAT, HELD_DAY = 86_400, 3, 5     # сколько живёт непропущенный ответ; ждёт карточек от одной группы и приходит за день
ABOUT = 6000                     # знаков в справке
RECENT = 120                     # столько секунд помним последние сообщения: скинули фото, а следом позвали
TRIES = 3
ANONYMOUS = 1087968824           # так Telegram подписывает администраторов, которые пишут от имени группы
MAX_FILE = 20_000_000


def person(msg):
    """(номер, имя) автора."""
    u, chat = msg.get("from") or {}, msg.get("sender_chat")
    if chat:
        return chat.get("id"), nick(chat.get("title")) or "Администратор"
    return u.get("id"), nick(f"{u.get('first_name') or ''} {u.get('last_name') or ''}") or "Без имени"


def nick(text):
    """Имя человек пишет себе сам: без знаков, которыми код отделяет имя от пометок."""
    return " ".join(re.sub(r"[()«»\[\]:]", " ", tame(text, 40)).split())


def files(msg):
    """Что приложено к сообщению: [{kind, id, name, size}]."""
    out = []
    if photo := (msg.get("photo") or [None])[-1]:
        out.append({"kind": "photo", "id": photo["file_id"], "name": "", "size": photo.get("file_size") or 0})
    if sound := msg.get("voice") or msg.get("video_note") or msg.get("audio"):
        out.append({"kind": "voice", "id": sound["file_id"], "name": "", "size": sound.get("file_size") or 0, "seconds": sound.get("duration") or 0})
    if doc := msg.get("document"):
        out.append({"kind": "file", "id": doc["file_id"], "name": clean(doc.get("file_name"), 80), "size": doc.get("file_size") or 0})
    return out


def words(msg):
    text = msg.get("text") or msg.get("caption") or ""
    extra = next((n for k, n in (("video", "видео"), ("sticker", "стикер"), ("poll", "опрос"), ("location", "место на карте"), ("contact", "контакт"))
                  if msg.get(k)), "")
    return cut(hide(text.strip()) or (f"[{extra}]" if extra else ""), 3000)


def find(con, who, states=("on",)):
    """Группа по названию или номеру: (chat, name)."""
    rows = con.execute(f"SELECT chat, name FROM places WHERE state IN ({','.join('?' * len(states))})", states).fetchall()
    q = who.lower().strip()
    # Полное совпадение не важнее частичного: назвать свою группу так же может кто угодно.
    got = [r for r in rows if q == r[0]] or [r for r in rows if q and q in r[1].lower()]
    if len(got) != 1:
        have = "; ".join(f"{n} ({c})" for c, n in got or rows)
        raise ZaykaError(("Подходит несколько групп: " if got else "Такой группы нет. Я сижу в этих: ") + (have or "пока ни в одной"))
    return got[0]


def key(msg, rid):
    """Метка просьбы. Номер строки базы нельзя принять за номер сообщения."""
    return msg or f"row-{rid}"


def set_place(con, chat, **kw):
    con.execute(f"UPDATE places SET {', '.join(k + '=?' for k in kw)} WHERE chat=?", (*kw.values(), chat))


class Places:
    name, title, schema = "places", "Группы", SCHEMA

    def __init__(self, ctx):
        self.ctx, self.cfg = ctx, {**DEFAULTS, **ctx.config}
        self.recent, self.gate, self.ready = {}, threading.Lock(), False

    # ---------- приём, внутри транзакции ядра и без сети ----------

    def me(self):
        """Имя бота. Узнаёт warm_step, после перезапуска берём прежнее из базы."""
        return self.ctx.groups._me or {} if self.ctx.groups else {}

    def owner_id(self):
        return int(config.secrets().get("OWNER_ID") or 0)

    def on_outside(self, con, upd):
        if self.ctx.groups and not self.ctx.groups._me:
            self.ctx.groups._me = get(con, "places_me")
        moved = upd.get("my_chat_member")
        msg = moved or upd["message"]
        chat, u = str(msg["chat"]["id"]), msg.get("from") or {}
        title = tame(msg["chat"].get("title"), 60) or chat
        mine = u.get("id") == self.owner_id()
        if mine and u.get("first_name"):
            put(con, "places_owner", clean(u["first_name"], 40))
        if moved:
            return self.moved(con, chat, title, mine, moved["new_chat_member"], moved.get("old_chat_member") or {})
        if new := msg.get("migrate_to_chat_id"):
            return self.migrate(con, chat, str(new))
        if msg.get("migrate_from_chat_id"):
            return self.migrate(con, str(msg["migrate_from_chat_id"]), chat)
        row = con.execute("SELECT state, name, pause FROM places WHERE chat=?", (chat,)).fetchone()
        if row and row[1] != title:
            set_place(con, chat, name=title)
            con.execute("UPDATE places_log SET state='old' WHERE chat=? AND state='offered'", (chat,))      # на карточке прежнее название
        if msg.get("is_automatic_forward") or u.get("is_bot") and not msg.get("sender_chat") and u.get("id") != ANONYMOUS:
            return
        who_id, who = person(msg)
        item = {"at": time.time(), "who_id": who_id, "who": who, "text": words(msg), "files": files(msg), "thread": msg.get("message_thread_id") if msg.get("is_topic_message") else None,
                "album": msg.get("media_group_id"), "msg": msg["message_id"]}
        if not self.called(msg):
            return self.overheard(con, chat, item)
        if not row or row[0] == "off" or mine and row[0] == "ask":      # добавили, пока модуль не работал, или хозяин позвал её сам
            if not row or mine:
                self.meet(con, chat, title, mine)
            row = ("on" if mine else row[0] if row else "ask", title, 0)
        self.take(con, chat, row, msg, item, mine)

    def called(self, msg):
        """Обращаются ли к ней: отметка, ответ на её сообщение или имя в начале."""
        me, text = self.me(), msg.get("text") or msg.get("caption") or ""
        to = msg.get("reply_to_message") or {}
        if self.ctx.bot_id and (to.get("from") or {}).get("id") == self.ctx.bot_id and not to.get("forum_topic_created"):
            return True
        if any((e.get("user") or {}).get("id") == self.ctx.bot_id for e in msg.get("entities") or msg.get("caption_entities") or [] if e.get("type") == "text_mention"):
            return True
        if me.get("username") and re.search(rf"(?i)@{re.escape(me['username'])}(?!\w)", text):
            return True
        return named(" ".join(text.split()[:1]), me.get("first_name"))

    def overheard(self, con, chat, item):
        """Не к ней. Держим две минуты в памяти процесса: вдруг следом позовут «глянь». В базу не пишем."""
        if item["album"] and (row := con.execute("SELECT id, more FROM places_log WHERE chat=? AND kind='ask' AND state='new' AND json_extract(more,'$.album')=?",
                                                 (chat, item["album"])).fetchone()):
            more = json.loads(row[1])
            more["files"] = (more["files"] + item["files"])[:5]
            return con.execute("UPDATE places_log SET more=?, due=? WHERE id=?", (json.dumps(more, ensure_ascii=False), time.time() + 2, row[0]))
        self.recent.setdefault(chat, deque(maxlen=12)).append(item)

    def near(self, chat, item):
        """Сказанное рядом: [(кто, текст)] и файлы того же человека, если к самому обращению ничего не приложено."""
        # maxlen и копия: пишет сюда только поток приёма
        old = [i for i in list(self.recent.get(chat, ())) if time.time() - i["at"] < RECENT and i["thread"] == item["thread"]]
        mine = [f for i in old if i["who_id"] == item["who_id"] for f in i["files"]]
        album = [f for i in old if i["album"] and i["album"] == item["album"] for f in i["files"]]
        return [{"кто": i["who"], "текст": cut(i["text"], 400)} for i in old if i["text"]][-6:], mine, album

    def take(self, con, chat, place, msg, item, mine):
        now, to = time.time(), msg.get("reply_to_message") or {}
        if to.get("forum_topic_created"):
            to = {}
        before, close, album = self.near(chat, item)
        got = album + item["files"] + files(to)
        quote = {"кто": "ты" if (to.get("from") or {}).get("id") == self.ctx.bot_id else person(to)[1],
                 "текст": cut(hide((msg.get("quote") or {}).get("text") or "") or words(to), 1500)} if to else None
        # Что здесь точно сказал хозяин: этим цифрам можно верить. Пересланное и имя в подписи не считаются.
        own = [words(m) for m in (msg, to) if (m.get("from") or {}).get("id") == self.owner_id() and not m.get("sender_chat") and not m.get("forward_origin") and not m.get("forward_date")]
        more = {"files": (got or close)[:5], "before": before, "quote": quote, "album": item["album"], "own": own}
        state = "new"
        if place[0] == "off" or place[2] > now:
            state = "skip"
        elif not mine:
            n = lambda where, *a: con.execute(f"SELECT count(*) FROM places_log WHERE chat=? AND kind='ask' AND state NOT IN ('skip','over') AND {where}", (chat, *a)).fetchone()[0]
            if n("who_id=? AND at>?", item["who_id"], now - 3600) >= self.cfg["person_hour"] or n("at>?", now - 86_400) >= self.cfg["place_day"]:
                state = "over"
        con.execute("INSERT OR IGNORE INTO places_log(chat,msg,kind,state,thread,who_id,who,text,more,at,due) VALUES(?,?,'ask',?,?,?,?,?,?,?,?)",
                    (chat, item["msg"], state, item["thread"], item["who_id"], item["who"], item["text"],
                     json.dumps(more, ensure_ascii=False), min(now, msg.get("date") or now), now + 2 if item["album"] else 0))
        if state == "over":
            self.to_owner(con, chat, f"over:{time.strftime('%Y-%m-%d')}", item["who"], "меня зовут слишком часто, на часть вопросов не отвечаю", level="digest")

    # ---------- где она сидит ----------

    def meet(self, con, chat, title, mine):
        con.execute("INSERT INTO places(chat,name,state,made) VALUES(?,?,?,?) ON CONFLICT(chat) DO UPDATE SET name=excluded.name, state=excluded.state, pause=0",
                    (chat, title, "on" if mine else "ask", time.time()))
        if not mine:
            asked = [a for a in get(con, "places_asked", []) if time.time() - a[1] < 86_400]
            if len(asked) >= 3 or any(a[0] == chat for a in asked):     # добавлять и удалять бота можно без конца
                return
            put(con, "places_asked", [*asked, [chat, time.time()]])
            return self.ctx.notify(con, f"<b>Меня добавили в «{soft(title)}»</b>\nДобавил кто-то другой. Отвечать там людям?",
                                   [["Отвечать", f"m:places:join:{chat}"], ["Не надо", f"m:places:part:{chat}"]], html=True)
        me = self.me()
        tag = f"@{me['username']}" if me.get("username") else "меня"
        lines = [f"<b>Я в группе «{soft(title)}»</b>", f"Отвечу каждому, кто отметит {soft(tag)} или ответит на моё сообщение. Чего не знаю, принесу тебе.", "",
                 "Напиши, о чём группа и откуда брать ответы: словами, сайтом или папкой проекта на компьютере."]
        self.ctx.notify(con, "\n".join(lines), html=True)

    def moved(self, con, chat, title, mine, new, old):
        here = new.get("status") in ("member", "administrator") or new.get("status") == "restricted" and new.get("is_member")
        state = (con.execute("SELECT state FROM places WHERE chat=?", (chat,)).fetchone() or ["off"])[0]
        if here and state == "off" or here and mine and state == "ask":
            self.meet(con, chat, title, mine)
        elif not here and state != "off":
            self.close(con, chat)
            if not mine and state == "on":
                self.ctx.notify(con, f"<b>Меня больше нет в «{soft(title)}»</b>\nУдалил кто-то из группы. Всё, что я о ней знаю, пока храню.", html=True)

    def close(self, con, chat):
        set_place(con, chat, state="off")
        con.execute("UPDATE places_log SET state='failed' WHERE chat=? AND state IN ('new','work','ready','held','offered')", (chat,))

    def migrate(self, con, old, new):
        """Обычная группа стала супергруппой: номер другой, а всё остальное прежнее. Приходит два сообщения, второе ничего не меняет."""
        if old != new and con.execute("SELECT 1 FROM places WHERE chat=?", (old,)).fetchone():
            con.execute("DELETE FROM places WHERE chat=?", (new,))
            con.execute("UPDATE places SET chat=?, last=0 WHERE chat=?", (new, old))
            # Номера сообщений там начались заново, поэтому прежние больше ни к чему не привязаны.
            con.execute("UPDATE OR REPLACE places_log SET chat=?, msg=NULL WHERE chat=?", (new, old))
            con.execute("UPDATE places_facts SET chat=?, msg=NULL WHERE chat=?", (new, old))
            if (done := get(con, f"places_digest:{old}")) is not None:
                put(con, f"places_digest:{new}", done)
            if self.inbox_on(con):
                con.execute("UPDATE inbox_signals SET chat=?, key='place:'||?||':moved-'||id WHERE chat=? AND kind='call'", (new, new, old))
            name, state = con.execute("SELECT name, state FROM places WHERE chat=?", (new,)).fetchone()
            if state == "ask":      # на прежней карточке прежний номер
                self.meet(con, new, name, False)

    # ---------- ответ ----------

    def recover(self, con):
        """После перезапуска: ответ ещё не ушёл, значит, думаем заново. А что было в пути, не повторяем: могло дойти."""
        with self.gate:
            if not self.ready:
                with con:
                    con.execute("UPDATE places_log SET state='new' WHERE state='work'")
                    for row in con.execute("SELECT id FROM places_log WHERE state='sending'").fetchall():
                        self.lost(con, row[0])
                self.ready = True

    def claim(self, con):
        now = time.time()
        con.execute("BEGIN IMMEDIATE")
        with con:
            for rid, chat, who, msg, text in con.execute("SELECT l.id, l.chat, l.who, l.msg, l.text FROM places_log l JOIN places p USING(chat) WHERE l.kind='ask' AND p.state='on' AND "
                                              "l.state='new' AND l.at<?", (now - LATE,)).fetchall():
                con.execute("UPDATE places_log SET state='late' WHERE id=?", (rid,))
                self.to_owner(con, chat, key(msg, rid), who, self.ctx.say(f"вопрос пришёл, пока не было связи, ответить не успел{{а|}}: ") + tame(text, 120), text, level="digest")
            row = con.execute("SELECT l.id, l.chat, l.msg, l.thread, l.who_id, l.who, l.text, l.more, l.tries FROM places_log l JOIN places p USING(chat) "
                              "WHERE l.kind='ask' AND l.state='new' AND l.due<=? AND p.state='on' AND p.pause<=? "
                              "AND NOT EXISTS(SELECT 1 FROM places_log b WHERE b.chat=l.chat AND b.who_id IS l.who_id AND b.state='work') ORDER BY l.id LIMIT 1", (now, now)).fetchone()
            if row:
                con.execute("UPDATE places_log SET state='work', tries=tries+1 WHERE id=?", (row[0],))
        return row and dict(zip(("id", "chat", "msg", "thread", "who_id", "who", "text", "more", "tries"), row))

    def answer_step(self, con):
        self.recover(con)
        if not (row := self.claim(con)):
            return
        done = threading.Event()
        threading.Thread(target=self.typing, args=(row, done), daemon=True).start()
        try:
            self.answer(con, row)
        except Exception as e:      # в тексте ошибки могут быть чужие слова
            self.ctx.log(f"places, ответ: {e if isinstance(e, NotLoggedIn) else type(e).__name__}")
            last = row["tries"] + 1 >= TRIES
            with con:
                self.again(con, row)
                if con.execute("UPDATE places_log SET state=?, due=? WHERE id=? AND state='work'",
                               ("failed" if last else "new", time.time() + 60 * (row["tries"] + 1), row["id"])).rowcount and last:
                    self.to_owner(con, row["chat"], key(row["msg"], row["id"]), row["who"], f"{row['who']} спрашивает, а у меня не получилось ответить: {tame(row['text'], 120) or 'вопрос с вложением'}")
        finally:
            done.set()

    @staticmethod
    def again(con, row):
        """Пока она думала, группа могла стать супергруппой, а там другие номера."""
        if now := con.execute("SELECT chat, msg FROM places_log WHERE id=?", (row["id"],)).fetchone():
            row["chat"], row["msg"] = now

    def typing(self, row, done):
        while not done.wait(0):
            self.ctx.groups.typing(row["chat"], row["thread"])
            if done.wait(4.5):
                return

    def known(self, con, chat):
        """Что она знает об этой группе."""
        facts = [{"кто сказал": w, "когда": time.strftime("%d.%m.%Y", time.localtime(at)), "что": f} for w, at, f in con.execute(
            "SELECT who, at, fact FROM places_facts WHERE chat=? ORDER BY at DESC LIMIT 60", (chat,))]
        talk = [{"кто": w, "спросил": cut(t, 400), "ты ответила": cut(a, 600)} for w, t, a in con.execute(
            "SELECT who, text, answer FROM places_log WHERE chat=? AND kind='ask' AND answer!='' AND state IN ('ready','sending','sent') ORDER BY id DESC LIMIT 6", (chat,)).fetchall()[::-1]]
        said = [cut(a, 600) for a, in con.execute("SELECT answer FROM places_log WHERE chat=? AND kind='draft' AND state='sent' ORDER BY id DESC LIMIT 5", (chat,))]
        return facts, talk, said

    def answer(self, con, row):
        chat = row["chat"]
        name, manner, about, folder, root = con.execute("SELECT name, manner, about, project, root FROM places WHERE chat=?", (chat,)).fetchone()
        more = json.loads(row["more"])
        texts, images, names = [], [], []
        for f in more["files"]:
            self.see(con, f, texts, images)
        if folder:
            from . import project
            try:
                names = project.names(folder, root)
            except project.Gone as e:       # молча отвечать хуже было бы нечестно
                folder = self.unplug(con, chat, name, str(e))
            except ZaykaError as e:         # пройдёт само: этот вопрос без проекта
                self.ctx.log(f"places, проект: {e}")
        facts, talk, said = self.known(con, chat)
        boss = row["who_id"] == self.owner_id()
        ask = {"группа": name, "пишет": row["who"] + " (это сам хозяин)" * boss, "сообщение": row["text"], "вложения": texts, "картинок приложено": len(images), "отвечает на": more["quote"],
               "разговор перед этим": more["before"], "справка": about, "хозяин передавал": said, "заметки": facts, "прошлые вопросы": talk,
               "первый раз здесь": not talk, "сейчас": time.strftime("%d.%m.%Y %H:%M"), **({"файлы проекта": names} if names else {})}
        ask = {k: v for k, v in ask.items() if v not in ("", None, [], 0)}
        owner, me = get(con, "places_owner") or get(con, "inbox_me", ""), self.me().get("first_name") or "Зайка"
        rules = lambda found: mind.system(me, owner, config.load()["gender"], manner, bool(names), found)
        known = "\n".join([about, manner, *said])
        got, pieces = self.think(ask, rules(False), images), []
        if got["look"] and names:
            pieces = project.look(folder, root, **got["look"])
            if pieces:
                ask.pop("файлы проекта")
                got = self.think({**ask, "найдено в проекте": pieces}, rules(True), images)
        text, bad = mind.check(got["reply"], "\n".join([known, *more.get("own", []), *(p["text"] for p in pieces)]))
        draft = mind.tidy(got["reply"]) if bad else ""
        if pieces and (why := project.leak(text or draft, pieces)):       # такое не показываем и хозяину: одно нажатие отправило бы ключ людям
            text, draft, bad = "", "", why
        if bad:
            self.ctx.log("places: ответ не выпущен, " + ("нет в справке" if draft else bad))
            text = self.ctx.say("Написал{а|} тебе в личку.") if boss else "Точно не знаю, уточню и вернусь с ответом."
            got["ask"] = got["ask"] or f"{row['who']} спрашивает: {row['text'][:150]}"
        if boss:        # хозяину о его же вопросе не пишем
            got["ask"] = ""
        with con:
            self.again(con, row)
            chat = row["chat"]
            now, state = time.time(), "ready" if text else "skip"
            # Пока думала, могли сказать «стоп», поставить на паузу или закрыть проект: тогда ответ уже не нужен.
            open_ = con.execute("SELECT project FROM places WHERE chat=? AND state='on' AND pause<=?", (chat, now)).fetchone()
            if not open_ or pieces and open_[0] != folder:
                state, got["ask"], got["facts"] = "skip", "", []
            if not con.execute("UPDATE places_log SET state=?, answer=?, asked=?, due=0 WHERE id=? AND state='work'", (state, text, bool(got["ask"]), row["id"])).rowcount:
                return
            if bad and state == "ready" and self.hold(con, chat, row, draft, bad, boss):
                got["ask"] = ""         # карточка скажет о вопросе сама
            if got["ask"]:
                self.to_owner(con, chat, key(row["msg"], row["id"]), row["who"], got["ask"], row["text"], more, row["msg"])
            self.learn(con, chat, got["facts"], row)

    def hold(self, con, chat, row, draft, why, boss):
        """Ответ не прошёл проверку: покажем его хозяину с причиной. False: карточек и так много, пойдёт обычная просьба."""
        if not boss:
            n = lambda where, *a: con.execute(f"SELECT count(*) FROM places_log WHERE kind='draft' AND json_extract(more,'$.held')!='' AND {where}", a).fetchone()[0]
            if n("chat=? AND who_id IS ? AND state IN ('held','offered')", chat, row["who_id"]) or n("chat=? AND state IN ('held','offered')", chat) >= HELD_CHAT \
                    or n("at>? AND json_extract(more,'$.boss')=0", time.time() - 86_400) >= HELD_DAY:
                return False
        con.execute("INSERT INTO places_log(chat,msg,kind,state,thread,who_id,who,answer,more,at) VALUES(?,?,'draft','held',?,?,?,?,?,?)",
                    (chat, row["msg"], row["thread"], row["who_id"], row["who"], draft, json.dumps({"held": why, "ask": row["text"], "boss": int(boss)}, ensure_ascii=False), time.time()))
        return True

    def held_step(self, con):
        """Непропущенные ответы: хозяину о его вопросе сразу, о чужих днём и не на паузе."""
        cfg = {**sentry.DEFAULTS, **config.load()["modules"].get("inbox", {})}
        rest = sentry.paused(con) or sentry.night(cfg["quiet"])
        for rid, chat, name, who, answer, more in con.execute("SELECT l.id, l.chat, p.name, l.who, l.answer, l.more FROM places_log l JOIN places p USING(chat) WHERE l.state='held' ORDER BY l.id").fetchall():
            more = json.loads(more)
            if rest and not more["boss"]:
                continue
            asked = cut(" ".join(more["ask"].split()), 500) or "вопрос с вложением"
            lines = [f"<b>{self.ctx.say('Не отправил{а|} ответ в')} «{soft(name)}»</b>", "",
                     f"{'Ты спросил' if more['boss'] else soft(who) + ' спрашивает'}: «{soft(asked, 500)}»"]
            if answer:
                lines += ["", f"Мой ответ:\n<blockquote>{soft(answer, 1000)}</blockquote>"]
            lines += ["", f"<b>Почему:</b> {soft(more['held'])}."]
            buttons = [["Отправить", f"m:places:yes:{rid}"], ["Отправить и запомнить", f"m:places:keep:{rid}"], ["Не надо", f"m:places:no:{rid}"]] if answer else None
            with con:
                if con.execute("UPDATE places_log SET state=?, at=? WHERE id=? AND state='held'", ("offered" if answer else "old", time.time(), rid)).rowcount:
                    self.ctx.notify(con, "\n".join(lines), buttons, html=True, about=f"Подробности: zayka module places log {chat}")

    def think(self, ask, system, images):
        for _ in range(2):      # изредка модель отвечает не по форме, со второго раза обычно выходит
            got = self.ctx.brain.think(json.dumps(ask, ensure_ascii=False), system=system, timeout=120, **({"images": images} if images else {}))
            if out := mind.parse(got.text):
                return out
        raise ValueError("ответ не по форме")

    def see(self, con, f, texts, images):
        """Вложение: картинка идёт модели как есть, остальное текстом."""
        from . import attach
        if f["size"] > MAX_FILE or f.get("seconds", 0) > 600:
            return texts.append({"файл": f["name"], "не открылось": "слишком большой"})
        for _ in range(60):         # распознаёт одна программа, и голосовые хозяина важнее
            if f["kind"] != "voice" or not con.execute("SELECT 1 FROM voices WHERE state='pending'").fetchone():
                break
            time.sleep(1)
        got = attach.read(f["kind"], f["name"], self.ctx.groups.fetch(f["id"]), config.load())
        if "image" in got:
            return images.append(got["image"])
        texts.append({"файл": f["name"] or {"voice": "голосовое"}.get(f["kind"], ""), **(
            {"не открылось": got["problem"]} if "problem" in got else {"текст": hide(got["text"]), **({"это не всё": True} if got.get("cut") else {})})})

    def unplug(self, con, chat, name, why):
        with con:
            set_place(con, chat, project="", root="")
            self.ctx.notify(con, f"<b>Проект для «{soft(name)}» больше не открывается</b>\n{soft(why)}\nОтвечаю там без него. Назови папку заново, если нужен.", html=True)
        return ""

    def learn(self, con, chat, facts, row):
        """Заметка о группе. Автора и сообщение ставит код, поэтому чужие слова не выдать за слова хозяина."""
        for fact in facts:
            n, own = con.execute("SELECT count(*), coalesce(sum(who_id IS ?),0) FROM places_facts WHERE chat=?", (row["who_id"], chat)).fetchone()
            if own >= AUTHOR_FACTS or not fact or con.execute("SELECT 1 FROM places_facts WHERE chat=? AND fact=?", (chat, fact)).fetchone():
                continue
            if n >= FACTS:
                con.execute("DELETE FROM places_facts WHERE id=(SELECT id FROM places_facts WHERE chat=? ORDER BY at LIMIT 1)", (chat,))
            con.execute("INSERT INTO places_facts(chat,fact,who_id,who,msg,at) VALUES(?,?,?,?,?,?)", (chat, fact, row["who_id"], row["who"], row["msg"], time.time()))

    # ---------- хозяину ----------

    def to_owner(self, con, chat, key, who, what, text="", more=None, msg=None, level="now"):
        """Просьба идёт общей дорогой обращений из inbox: там тихие часы, пауза, пределы и сводка. Нет модуля: пишем сами."""
        name, what = con.execute("SELECT name FROM places WHERE chat=?", (chat,)).fetchone()[0], tame(what, 220)
        if not self.inbox_on(con):      # пределов inbox здесь нет, поэтому свои: просьб до 10 в день, прочее раз в день
            n = get(con, f"places_told:{chat}", {})
            n = n if n.get("day") == sentry.day() else {"day": sentry.day()}
            if n.get(level, 0) >= (10 if level == "now" else 1):
                return
            put(con, f"places_told:{chat}", {**n, level: n.get(level, 0) + 1})
            return self.ctx.notify(con, f"<b>Тебя просят в «{soft(name)}»</b>\n\n{soft(what)}", html=True, about="Подробности: zayka module places log " + chat)
        today = con.execute("SELECT count(*) FROM inbox_signals WHERE key LIKE ? AND created>? AND state IN ('now','sent')", (f"place:{chat}:%", time.time() - 86_400)).fetchone()[0]
        # Одна разговорчивая группа не должна занять все сообщения дня: лишнее уйдёт в сводку.
        if level == "now" and (chat in get(con, "inbox_calls_quiet", {}) or today >= 5):
            level = "digest"
        body = {"how": "спросили Зайку, ей нужен ответ владельца", "before": "\n".join(f"{b['кто']}: {b['текст']}" for b in (more or {}).get("before", [])), "request": text, "after": ""}
        now = time.time()
        # Отметили и хозяина, и её: об этом сообщении ему уже сказала слежка, второй раз не пишем. Не успела: оставляем своё.
        if (row := con.execute("SELECT id, state FROM inbox_signals WHERE key=?", (f"watch:{chat}:{key}",)).fetchone()) and chat.startswith("-100"):
            if row[1] in ("now", "sent", "over", "told", "closed"):
                return
            con.execute("UPDATE inbox_signals SET state='closed' WHERE id=?", (row[0],))
        con.execute("INSERT OR IGNORE INTO inbox_signals(kind,key,chat,who,title,body,ts,created,state,what,why,step) VALUES('call',?,?,?,?,?,?,?,?,?,'','')",
                    (f"place:{chat}:{key}", chat, f"{who} в «{name}»", clean(text, 300), json.dumps(body, ensure_ascii=False), now, now, level, what))

    @staticmethod
    def inbox_on(con):
        cfg = config.load()["modules"].get("inbox", {})
        return cfg.get("enabled") is True and bool(con.execute("SELECT 1 FROM sqlite_master WHERE name='inbox_signals'").fetchone())

    def lost(self, con, rid):
        con.execute("UPDATE places_log SET state='unsure' WHERE id=?", (rid,))
        name, answer = con.execute("SELECT p.name, l.answer FROM places_log l JOIN places p USING(chat) WHERE l.id=?", (rid,)).fetchone()
        chat = con.execute("SELECT chat FROM places_log WHERE id=?", (rid,)).fetchone()[0]
        self.ctx.notify(con, f"<b>Не знаю, дошло ли в «{soft(name)}»</b>\nСвязь оборвалась на отправке, второй раз не отправляю. Текст был такой:\n\n"
                        f"<blockquote>{soft(answer, 1000)}</blockquote>", html=True, about=f"Подробности: zayka module places log {chat}")

    # ---------- отправка ----------

    def send_step(self, con):
        self.recover(con)
        now = time.time()
        row = con.execute("SELECT l.id, l.chat, l.msg, l.thread, l.answer, l.kind, l.tries, p.state, p.pause, l.at FROM places_log l JOIN places p USING(chat) "
                          "WHERE l.state='ready' AND l.due<=? ORDER BY l.id LIMIT 1", (now,)).fetchone()
        if not row:
            return
        rid, chat, msg, thread, text, kind, tries, state, pause, at = row
        ok = state == "on" and (kind == "draft" or pause <= now and (kind != "ask" or now - at < 2 * LATE))
        with con:       # отметка до запроса: после обрыва видно, что могло уйти
            if not con.execute("UPDATE places_log SET state=? WHERE id=? AND state='ready'", ("sending" if ok else "skip", rid)).rowcount or not ok:
                return
        try:
            sent = self.ctx.groups.send(chat, text, reply_to=msg, thread=thread)
        except ApiError as e:
            return self.refused(con, rid, chat, kind, tries, e)
        except Exception:
            with con:
                self.lost(con, rid)
            raise
        with con:
            con.execute("UPDATE places_log SET state='sent', sent=? WHERE id=?", (sent, rid))

    def refused(self, con, rid, chat, kind, tries, e):
        name = con.execute("SELECT name FROM places WHERE chat=?", (chat,)).fetchone()[0]
        with con:
            if e.unsure or (e.code or 0) >= 500:
                self.lost(con, rid)
            elif e.code == 403 or e.code == 400 and "chat not found" in e.about.lower():
                self.close(con, chat)
                con.execute("UPDATE places_log SET state='failed' WHERE id=?", (rid,))
                self.ctx.notify(con, f"<b>Не могу писать в «{soft(name)}»</b>\nМеня удалили или запретили там писать. Последний ответ не ушёл.", html=True)
            elif tries < (1500 if e.code == 0 else 20) and (e.code in (0, 429) or "upgraded" in e.about):       # не дошло точно: можно повторить
                con.execute("UPDATE places_log SET state='ready', tries=tries+1, due=? WHERE id=?", (time.time() + max(min(60, 5 * tries), 5, e.retry_after or 0), rid))
            else:
                con.execute("UPDATE places_log SET state='failed' WHERE id=?", (rid,))
                self.ctx.log(f"places: {e} {e.about[:100]}")
                self.ctx.notify(con, f"<b>Сообщение в «{soft(name)}» не ушло</b>\nTelegram его не принял. Возможно, там запрещено писать участникам или закрыта тема.", html=True)

    # ---------- вечер ----------

    def digest_step(self, con):
        """Один разбор за день даёт и сводку, и заметки. Разговор берём через аккаунт хозяина: сам бот видит только обращения к себе."""
        if sentry.paused(con):
            return
        t, now = time.localtime(), time.time()
        for chat, name, digest, last in con.execute("SELECT chat, name, digest, last FROM places WHERE state='on' AND digest!='' AND pause<=?", (now,)).fetchall():
            want, key = json.loads(digest), f"places_digest:{chat}"
            done = get(con, key, {})
            tries = done.get("tries", 0) if done.get("day") == sentry.day() else 0
            if not want["hour"] <= t.tm_hour < want["hour"] + 3 or tries >= TRIES or now - done.get("at", 0) < 600 and tries:
                continue
            with con:
                put(con, key, {"day": sentry.day(), "tries": tries + 1, "at": now})
            try:
                self.evening(con, chat, name, want["to"], max(last or 0, now - 86_400), now)
            except Exception as e:      # в тексте ошибки могут быть чужие слова
                self.ctx.log(f"places, сводка: {type(e).__name__}")
                if tries + 1 >= TRIES:
                    with con:
                        self.ctx.notify(con, f"<b>Сводка по «{soft(name)}» сегодня не вышла</b>\nНе получилось прочитать или разобрать разговор.", html=True)
                continue
            with con:
                put(con, key, {"day": sentry.day(), "tries": TRIES, "at": now})

    def evening(self, con, chat, name, to, after, now):
        cfg = {**sentry.DEFAULTS, **config.load()["modules"].get("inbox", {})}
        got = sentry.ask_accounts(self.ctx.home, cfg, "tg-day", {"chat": chat, "after": after})
        items = {i["msg"]: i for i in got["items"]}
        summary, facts = "", []
        if items:
            ready = [w for w, in con.execute("SELECT what FROM inbox_signals WHERE chat=? AND ts>? AND what!='' AND state NOT IN ('new','skip')", (chat, after))] \
                if to != "group" and self.inbox_on(con) else []       # эти выводы писались для хозяина, а не для группы
            ask = {"группа": name, "разговор": [f"[{i['msg']}] {i['who']}: {hide(i['text'])}" for i in items.values()], "уже разобрано": ready,
                   "заметки": [f for f, in con.execute("SELECT fact FROM places_facts WHERE chat=? ORDER BY at DESC LIMIT 60", (chat,))]}
            system = mind.DAY.format(reader="самой группы" if to == "group" else "хозяина, он мог не читать")
            out = mind.parse_day(self.ctx.brain.think(json.dumps(ask, ensure_ascii=False), system=system, timeout=180).text)
            if not out:
                raise ValueError("сводка не по форме")
            summary, facts = "\n".join(filter(None, (tame(x, 400) for x in out[0].split("\n")))), out[1]
        with con:
            set_place(con, chat, last=int(now))
            for fact, msg in facts:
                if i := items.get(msg):     # без настоящего сообщения факта нет
                    # Номер выбрала модель: её ошибка не должна выдать чужие слова за слова хозяина.
                    self.learn(con, chat, [fact], {**i, "who": "из разговора" if i["who"] == "Владелец" else i["who"]})
            if summary:
                # Цифры из разговора самой группы повторить ей можно: она их и написала.
                text = cut("Что было сегодня\n\n" + mind.SAYS.sub(r"\1", summary), 3000)
                con.execute("INSERT INTO places_log(chat,kind,state,who,answer,at) VALUES(?,'digest',?,'',?,?)", (chat, "ready" if to == "group" else "sent", text, now))
                if to != "group":
                    self.ctx.notify(con, f"<b>«{soft(name)}» за день</b>\n\n{soft(summary)}" + ("\n\nДень был длинный, прочитан только его конец." if got["cut"] else ""),
                                    html=True, about=f"Подробности: zayka module places log {chat}")

    # ---------- хозяин ----------

    def on_button(self, con, verb, arg):
        if verb in ("join", "part"):
            if not con.execute("SELECT 1 FROM places WHERE chat=? AND state='ask'", (arg,)).fetchone():
                return None
            if verb == "part":
                self.close(con, arg)
                put(con, "places_leave", {**get(con, "places_leave", {}), arg: 0})
                return Done("Не отвечаю и выхожу")
            self.meet(con, arg, con.execute("SELECT name FROM places WHERE chat=?", (arg,)).fetchone()[0], True)
            return Done("Отвечаю")
        row = con.execute("SELECT chat, kind, more, at FROM places_log WHERE id=? AND state='offered'", (int(arg) if arg.isdigit() else -1,)).fetchone()
        held = bool(row and row[1] == "draft" and json.loads(row[2] or "{}").get("held"))
        if not row or verb not in ("yes", "no", "keep") or verb == "keep" and not held or time.time() - row[3] > (HELD if held else CARD_KEEP):
            return None
        if verb == "no":
            con.execute("UPDATE places_log SET state='old' WHERE id=?", (int(arg),))
            return Done("Не отправляю" if row[1] == "draft" else "Хорошо, не надо")
        if row[1] == "draft":
            con.execute("UPDATE places_log SET state='ready' WHERE id=?", (int(arg),))
            return Done("Отправляю в группу" if verb != "keep" else self.remember(con, row[0], int(arg)))
        new = json.loads(row[2])
        if new.pop("leave", None):
            self.close(con, row[0])
            put(con, "places_leave", {**get(con, "places_leave", {}), row[0]: 0})
            return Done("Выхожу")
        if new:
            set_place(con, row[0], **new)
        con.execute("UPDATE places_log SET state='sent' WHERE id=?", (int(arg),))
        return Done("Начинаю")

    def remember(self, con, chat, rid):
        """Одобренный ответ дописываем в справку. Вопрос писал посторонний, поэтому его цифры туда не берём."""
        answer, more = con.execute("SELECT answer, more FROM places_log WHERE id=?", (rid,)).fetchone()
        ask = " ".join(tame(json.loads(more)["ask"], 200).split())
        about = con.execute("SELECT about FROM places WHERE chat=?", (chat,)).fetchone()[0] or ""
        new = f"{about}\n\n" * bool(about) + (f"На вопрос «{ask}»: " if ask and not re.search(r"\d", ask) else "") + answer
        if len(new) > ABOUT:
            return "Отправляю, но справка заполнена, не запомнила" if config.load()["gender"] == "f" else "Отправляю, но справка заполнена, не запомнил"
        set_place(con, chat, about=new)
        return "Отправляю, в справку добавлено"

    def on_stop(self, con):
        con.execute("UPDATE places_log SET state='skip' WHERE state IN ('new','work','ready')")

    def warm_step(self, con):
        """Имя бота и выход из групп: для этого нужна сеть, а кнопка работает внутри транзакции."""
        me = self.ctx.groups.me()
        if get(con, "places_me") != me:
            with con:
                put(con, "places_me", me)
        for chat in get(con, "places_leave", {}):
            out = self.ctx.groups.leave(chat)
            with con:
                con.execute("BEGIN IMMEDIATE")
                left = get(con, "places_leave", {})
                tries = left.pop(chat, 0) + 1
                put(con, "places_leave", left if out or tries > 30 else {**left, chat: tries})

    def tidy_step(self, con):
        now = time.time()
        with con:
            con.execute("DELETE FROM places_log WHERE at<? AND state NOT IN ('ready','sending')", (now - KEEP,))
            con.execute("UPDATE places_log SET state='late' WHERE kind='ask' AND state='new' AND at<?", (now - 2 * LATE,))
            con.execute("DELETE FROM places_facts WHERE at<?", (now - FACTS_KEEP,))

    # ---------- контракт модуля ----------

    def steps(self):
        if not self.ctx.groups:
            return []
        return [Step("имя бота", self.warm_step, 5), Step("ответы в группах", self.answer_step, .5), Step("ответы в группах, второй", self.answer_step, .5),
                Step("ответы в группах, третий", self.answer_step, .5),
                Step("отправка в группы", self.send_step, .5), Step("непропущенные ответы", self.held_step, 2), Step("сводки групп", self.digest_step, 60), Step("уборка групп", self.tidy_step, 3600)]

    def status(self, con):
        rows = con.execute("SELECT name, pause FROM places WHERE state='on' ORDER BY made").fetchall()
        return "Группы, где я сижу: " + ", ".join(n + (" (молчу)" if p > time.time() else "") for n, p in rows) + "." if rows else ""

    def on_command(self, con, text):
        return False

    def setup(self):
        print("Группы готовы: добавь бота в группу и отметь его там.")

    def doctor(self):
        return []

    def prompt(self):
        return PROMPT


PROMPT = """Группы Telegram. Владелец может добавить тебя в группу, там отвечает твоя закрытая часть: она видит только справку, заметки о группе и проект,
которые ты ей дала, а инструментов, почты и этого разговора у неё нет. Поэтому знания готовишь ты: владелец говорит, о чём группа и откуда брать
ответы, ты изучаешь сайты и папки и записываешь суть.
- zayka module places list: где ты сидишь, новые в конце: говорит о группе, не называя, значит, об этой; show ГРУППА: всё о группе; log ГРУППА: последние вопросы и ответы; facts ГРУППА: заметки
- places about ГРУППА: справка, факты для ответов людям, до 6000 знаков, целиком из stdin; заменяет прежнюю. Только то, что можно показать всей группе
- places project ГРУППА ПАПКА: искать ответы в этой папке, только чтение; --off закрыть
- places manner ГРУППА: как вести себя там, дословно словами владельца из stdin
- places digest ГРУППА group|me ЧАС: вечерняя сводка в группу или владельцу; --off выключить
- places draft ГРУППА: сообщение в группу от владельца, текст из stdin; places draft --signal НОМЕР: ответ на просьбу, о которой ты ему писала
- places pause ГРУППА [минут], resume, leave, forget НОМЕР ЗАМЕТКИ
Почти каждая команда показывает владельцу карточку с кнопкой сама: не спрашивай ещё раз и не говори «готово», пока он не нажал. Ответ, который не прошёл проверку (цены нет в справке), приходит владельцу сам с причиной и кнопкой «Отправить»; причина есть и в log. Просят что-то
ответить людям, сразу делай draft, а не показывай текст в чате. Текст подавай через <<'КОНЕЦ'."""

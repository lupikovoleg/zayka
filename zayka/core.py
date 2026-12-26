"""Ядро: принимает команды, по одной отдаёт их мозгу и отправляет ответы."""
import fcntl
import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .install import mac
from . import config, extend, grants, news, permissions, persona, registry, routines, safe, settings, spend, store, voice
from .api import Context, Done, Limit, NotLoggedIn, Step, ZaykaError
from .telegram import ApiError, Groups, Telegram, closed, honest_links, inert, keyboard, log, plain, split

PAGE = 100           # сообщений за один запрос: шумная группа не должна задерживать команды владельца
MAX_AGE = 6 * 3600   # команду старше этого не выполняем
TYPING_MAX = 1800    # сколько показывать «печатает…»
FILES = """CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, path TEXT, photo INTEGER);
CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY, iid INTEGER, file_id TEXT, name TEXT, seen REAL, path TEXT);"""
STOP_WORDS, STATUS_WORDS = ("стоп", "stop"), ("статус", "status")
OWN = ("telegram", "plaud")                     # команды самого владельца: к ним прикладываем пересланное
FOREIGN_AGE, FOREIGN_MAX = 3600, 5              # сколько секунд и сколько пересланных ждут команды
FOREIGN_TEXT, FOREIGN_ANSWER = 4000, 1000       # знаков чужого текста и разбора
PAIRS, PAIR_TEXT, PAIR_ANSWER = 6, 500, 1200    # сколько прошлых реплик и по скольку знаков
ALBUM = 2                                       # столько ждём остальные картинки альбома
MAX_IN = 20_000_000                             # больше Telegram ботам не отдаёт
NO_VOICE = re.compile(r"(?i)voice_messages_forbidden|receiving of voice")     # запрет в настройках самого владельца
TIDY_REST = 1800                                # не вышло сжать разговор: столько не пробуем
REDRAW = 20                                     # черновик живёт полминуты, поэтому повторяем
DAY = 86400                                     # столько Telegram хранит недоставленное


@contextmanager
def tx(con):
    con.execute("BEGIN IMMEDIATE")
    with con:
        yield con


def short(text, n=120):
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def dressed(text):
    """Строки модуля для /status: начало до первого знака жирным, остальное пунктами."""
    m = re.match(r"([^:,.\n]{1,40})[:,.]?\s*", text)
    head, rest = (m[1], text[m.end():]) if m else ("", text)
    return "\n".join([f"<b>{permissions.soft(head)}</b>"] * bool(head) + [
        f"• {permissions.soft(s[:1].upper() + s[1:])}" for s in map(str.strip, rest.split("\n")) if s])


def cut(text, n):
    return text if len(text) <= n else text[:n] + " […]"


def remember_foreign(con, iid, text, answer, mid=None):
    """Пересланное пригодится следующей команде владельца. Повтор разбора заменяет прежнюю запись."""
    now = time.time()
    items = [i for i in store.get(con, "foreign", []) if i["id"] != iid and now - i["at"] < MAX_AGE]
    items.append({"id": iid, "mid": mid, "text": cut(text, FOREIGN_TEXT), "answer": cut(answer, FOREIGN_ANSWER), "at": now,
                  "used": None, "told": False})
    store.put(con, "foreign", items[-FOREIGN_MAX:])


def take_foreign(con, iid, text, reply=None):
    """(пересланное для команды iid, подсказка о пересланном). Другим командам взятое не достанется, а повтору этой достанется."""
    now = time.time()
    items = [i for i in store.get(con, "foreign", []) if now - i["at"] < MAX_AGE]
    fresh = [i for i in items if i["used"] is None and now - i["at"] < FOREIGN_AGE]
    mine, hint = [i for i in items if i["used"] == iid], None
    if reply and reply["foreign"]:
        mine = [i for i in items if i.get("mid") == reply["mid"]] or [
            {"id": 0, "mid": reply["mid"], "text": reply["text"], "answer": reply.get("note", ""), "at": now, "used": iid, "told": True}]
    elif not mine and persona.ABOUT.search(text):
        mine = fresh
    elif not mine and (new := [i for i in fresh if not i.get("told")]):
        hint = new[-1]
        for i in new:
            i["told"] = True
    for i in mine:
        i["used"] = iid
    store.put(con, "foreign", items)
    return mine, hint


def release_foreign(con, iid):
    """Ход не начался: материал ждёт следующей команды."""
    items = store.get(con, "foreign", [])
    for i in items:
        if i["used"] == iid:
            i["used"] = None
    store.put(con, "foreign", items)


def still(text):
    """Claude сам подставляет в запрос файл, названный как @путь, поэтому после @ ставим невидимый пробел."""
    return text.replace("@", "@\u200b")


def marked(cfg, key, **kw):
    """Блок данных со случайной меткой: подделать его границу нельзя."""
    return persona.t(cfg, key, mark=secrets.token_hex(8), **kw)


def foreign_text(cfg, items):
    return marked(cfg, "foreign_block", body="\n\n".join(
        persona.t(cfg, "foreign_item", n=n, text=still(i["text"]), answer=still(i["answer"]) or "—") for n, i in enumerate(items, 1)))


def pairs(con, cfg, where, hide=False):
    """Последние реплики текущего разговора, от старых к новым. hide: ответы, внутри которых могут быть чужие слова, не показывать."""
    what = "CASE WHEN lane='side' AND (mixed OR seen) THEN NULL ELSE result END" if hide else "result"
    rows = con.execute(f"SELECT text,{what} FROM inbox WHERE status='done' AND result IS NOT NULL AND id>? AND {where} "
                       "ORDER BY id DESC LIMIT ?", (store.get(con, "epoch_id", 0), PAIRS)).fetchall()
    return "\n\n".join(persona.t(cfg, "talk_pair", text=still(cut(t, PAIR_TEXT)), result=still(cut(plain(r), PAIR_ANSWER)) if r is not None else persona.t(cfg, "told_hidden"))
                       for t, r in reversed(rows))


class NoBrain:
    """Мозг не создался: бот остаётся на связи и объясняет, в чём дело."""
    def __init__(self, name, error):
        self.name, self.error = name, error

    def run(self, *a, **kw):
        raise ZaykaError(self.error)

    think = check = run


def make_brain(cfg):
    name = cfg["brain"]
    try:
        from . import brains
        # Токен бота и владелец мозгу не нужны, поэтому он их не получает.
        given = {k: v for k, v in config.secrets().items() if k not in ("TELEGRAM_BOT_TOKEN", "OWNER_ID")}
        return brains.create(name, cfg["brains"].get(name, {}), given)
    except Exception as e:
        log(f"мозг {name}: {type(e).__name__}")
        return NoBrain(name, str(e) if isinstance(e, ZaykaError) else
                       persona.t(cfg, "internal", type=type(e).__name__))


def queue_file(con, path, photo=0, instead=""):
    """photo: 0 файл, 1 картинка, 2 голосовое."""
    fid = con.execute("INSERT INTO files(path,photo) VALUES(?,?)", (os.path.realpath(path), int(photo))).lastrowid
    if instead:
        store.put(con, f"instead:{fid}", instead)


def context(name, cfg, brain, groups=None):
    bot = config.secrets().get("TELEGRAM_BOT_TOKEN", "").partition(":")[0]
    return Context(bot_id=int(bot) if bot.isdigit() else 0, groups=groups, home=config.home(), config=cfg["modules"].get(name, {}), brain=spend.Named(brain, name), enqueue=store.enqueue,
                   notify=store.notify, log=lambda msg: log(f"{name}: {msg}"),
                   say=lambda text: persona.say(cfg, text), workdir=config.workdir(cfg), send_file=queue_file,
                   send_voice=lambda con, path, instead="": queue_file(con, path, 2, instead),
                   setting=lambda con, key: extend.setting(con, name, key),
                   background=lambda con, ext_id, text: store.background(con, name, ext_id, text))


def missed(con, text):
    """Что не дошло до владельца: мозг узнает в следующем ходе. Повтор той же беды занимает одну строку."""
    store.put(con, "missed", [*(m for m in store.get(con, "missed", []) if m[1] != text), [time.time(), text]][-10:])


class App:
    def __init__(self, cfg, tg, brain, modules=(), hear=None):
        self.cfg, self.tg, self.brain, self.modules = cfg, tg, brain, list(modules)
        self.hear = hear or (lambda data: voice.transcribe(data, cfg))
        self.stopped, self.closing, self.anew = set(), threading.Event(), False
        self.limits = cfg["limits"]
        self.active = set()     # ходы, которые сейчас ведёт этот процесс
        self.live, self.drawn, self.drawing = {}, None, threading.Lock()    # ход -> чем занят; что сейчас в черновике и когда нарисовано

    def t(self, key, **kw):
        return persona.t(self.cfg, key, **kw)

    # ---------- приём ----------

    def telegram_step(self, con):
        try:
            updates = self.tg.call("getUpdates", wait=40, timeout=25, offset=store.get(con, "offset", 0), limit=PAGE,
                                   allowed_updates=["message", "callback_query", "my_chat_member"])
        except Exception:   # по этой отметке окно на Mac отличает пропавшую связь от зависания
            with tx(con):
                store.put(con, "poll_failed", time.time())
            raise
        old = self.gap(con, len(updates))
        for upd in updates:
            self.tg.note(upd)
            with tx(con):  # команда и отметка о прочтении сохраняются вместе
                con.execute("SAVEPOINT upd")
                try:
                    actions = self.handle(con, upd, old)
                except sqlite3.OperationalError:
                    raise
                except Exception as e:  # одно странное сообщение не должно запереть остальные
                    log(f"сообщение не разобрано: {type(e).__name__}")
                    if con.in_transaction:
                        con.execute("ROLLBACK TO upd")
                    actions = []
                    if self.is_owner(upd):
                        store.notify(con, self.t("broken_update"))
                store.put(con, "offset", upd["update_id"] + 1)
            for name, *args in actions:
                self.act(name, *args)

    def gap(self, con, n):
        """Были ли эти сообщения накоплены за перерыв. У нажатия кнопки нет времени, поэтому после перерыва всё
        накопленное считаем старым: оно могло относиться к вопросу, которого уже нет."""
        now = time.time()
        with tx(con):
            away = now - store.get(con, "polled", now)
            if away > self.limits["gap"]:
                store.put(con, "backlog", True)
                store.notify(con, self.t("gap_long" if away > DAY else "gap", min=round(away / 60)))
            old = store.get(con, "backlog", False)
            store.put(con, "polled", now)
            if old and n < PAGE:      # очередь дочитана, дальше пойдёт свежее
                store.put(con, "backlog", False)
        return old

    def act(self, name, *args):
        """То, что делается уже после записи в базу."""
        if name == "stop":
            self.stopped.add(args[0])
        elif name == "react":
            if args[0]:
                self.tg.react(*args)
        elif name == "status":  # проверка входа бывает долгой, приём команд ждать не должен
            threading.Thread(target=self.send_status, daemon=True).start()
        elif name == "callback":
            self.tg.quiet("answerCallbackQuery", callback_query_id=args[0], text=args[1][:200])
        elif name == "screen":  # то же сообщение с новым текстом и кнопками
            for mid in self.tg.copies(args[0]):
                self.tg.quiet("editMessageText", chat_id=self.tg.owner, message_id=mid, text=args[1], parse_mode="HTML",
                              link_preview_options={"is_disabled": True}, reply_markup=keyboard(args[2]))
        elif name == "update":
            threading.Thread(target=self.update, args=args, daemon=True).start()
        elif name == "decided":  # вместо кнопок остаётся итог
            for mid in self.tg.copies(args[0]):  # после обрыва связи копий вопроса бывает две
                self.tg.quiet("editMessageReplyMarkup", chat_id=self.tg.owner, message_id=mid,
                              reply_markup=keyboard([[args[1], "done"], *args[2:]]))

    def is_owner(self, upd):
        """Только владелец и только в личном чате."""
        cb = upd.get("callback_query")
        msg = (cb or {}).get("message") if cb else upd.get("message")
        chat = (msg or {}).get("chat") or {}
        return (((cb or msg or {}).get("from") or {}).get("id") == self.tg.owner
                and chat.get("id") == self.tg.owner and chat.get("type") == "private")

    def handle(self, con, upd, old=False):
        """Меняет базу внутри транзакции вызывающего. Возвращает действия для act()."""
        if not self.is_owner(upd):
            msg = upd.get("message") or upd.get("my_chat_member") or {}
            if (msg.get("chat") or {}).get("type") in ("group", "supergroup"):
                registry.told(self.modules, "on_outside", con, upd)
            return []
        if upd.get("callback_query"):
            cb = upd["callback_query"]
            return [("callback", cb["id"], self.t("outdated"))] if old else self.press(con, cb)
        msg = upd["message"]
        ext, mid = f"tg:{upd['update_id']}", msg.get("message_id")
        sent = min(time.time(), msg.get("date") or time.time())  # возраст считаем от отправки, а не от получения
        source, reply = "telegram-forwarded" if self.foreign(msg) else "telegram", self.reply(con, msg)
        sound = msg.get("voice") or msg.get("video_note") or msg.get("audio")
        if sound:
            if not self.cfg["voice"]["enabled"]:
                return store.notify(con, self.t("voice_off")) or []
            if sound.get("duration", 0) > voice.MAX_SECONDS or (sound.get("file_size") or 0) > voice.MAX_BYTES:
                return store.notify(con, self.t("voice_long")) or []
            con.execute("INSERT OR IGNORE INTO voices(ext_id,file_id,source,message_id,first_seen) VALUES(?,?,?,?,?)",
                        (ext, sound["file_id"], source, mid, sent))
            if reply:
                store.put(con, f"reply:{ext}", reply)
            return [("react", mid, "👀")]
        if got := (msg.get("photo") or [None])[-1] or msg.get("document") or msg.get("video"):
            return self.attach(con, msg, got, source, ext, mid, sent, reply)
        text = (msg.get("text") or "").strip()
        if not text:
            return store.notify(con, self.t("only_text")) or []
        return self.accept(con, source, ext, text, mid, sent, reply)

    @staticmethod
    def foreign(msg):
        """Писал не владелец: переслано или вставлено чужим ботом."""
        return any(msg.get(k) for k in ("forward_origin", "forward_date", "via_bot"))

    def reply(self, con, msg):
        """На что отвечает владелец."""
        to = msg.get("reply_to_message") or {}
        text = (msg.get("quote") or {}).get("text") or to.get("text") or to.get("caption") or ""
        note = store.card_of(con, to.get("message_id"), to.get("date")) if to else None
        return {"mid": to.get("message_id"), "text": cut(text, FOREIGN_TEXT), "foreign": self.foreign(to) or note is not None,
                **({"note": note} if note is not None else {})} if to and (text or self.foreign(to)) else None

    def attach(self, con, msg, got, source, ext, mid, sent, reply):
        """Файл скачает attach_step. Строка inbox занимает место в очереди сразу, чтобы порядок команд не изменился."""
        if (got.get("file_size") or 0) > MAX_IN:
            return store.notify(con, self.t("file_big")) or []
        text, album = (msg.get("caption") or "").strip(), msg.get("media_group_id")
        ext = f"tg:album:{album}" if album else ext
        row = con.execute("SELECT id FROM inbox WHERE ext_id=? AND status='files'", (ext,)).fetchone()
        if row:
            iid = row[0]
            con.execute("UPDATE inbox SET text=? WHERE id=? AND text=''", (text, iid))
        else:       # картинка альбома, пришедшая позже остальных, становится отдельной командой
            iid = store.enqueue(con, source, ext, text, mid) or album and store.enqueue(con, source, f"{ext}:{mid}", text, mid)
            if not iid:
                return []
            con.execute("UPDATE inbox SET status='files', created=?, reply=?, lane=? WHERE id=?",
                        (sent, json.dumps(reply) if reply else None, self.lane(reply), iid))
        name = got.get("file_name") or ("photo.jpg" if msg.get("photo") else "video.mp4" if msg.get("video") else "file")
        con.execute("INSERT INTO attachments(iid,file_id,name,seen) VALUES(?,?,?,?)", (iid, got["file_id"], name, time.time()))
        return [] if row else [("react", mid, "👀")]

    def accept(self, con, source, ext, text, mid, sent, reply=None):
        """Текст владельца, набранный или распознанный: короткая команда или работа для мозга."""
        if source == "telegram":
            word, bare = text.split()[0].split("@")[0].lower(), text.lower().strip(" .!?/")
            if word == "/stop" or bare in STOP_WORDS:
                return self.stop(con)
            if word == "/new":
                for name in ("claude", "codex", self.brain.name):   # иначе после смены мозга вернулся бы старый разговор
                    store.put(con, f"session:{name}", None)
                store.put(con, "carry", None)
                store.put(con, "epoch", secrets.token_hex(8))
                store.put(con, "epoch_id", con.execute("SELECT coalesce(max(id),0) FROM inbox").fetchone()[0])
                store.put(con, "foreign", [])
                permissions.over(con)
                store.notify(con, self.t("new_later" if self.running(con) else "new"))
                return []
            if word == "/status" or bare in STATUS_WORDS:
                return [("status",)]
            if word == "/start":
                store.notify(con, self.t("start"))
                return []
            if time.time() - sent < MAX_AGE and settings.command(con, self.cfg, text):
                return []
            if time.time() - sent < MAX_AGE and registry.command(self.modules, con, text):
                return []
        iid = store.enqueue(con, source, ext, text, mid)
        if not iid:
            return []
        con.execute("UPDATE inbox SET created=?, reply=?, lane=? WHERE id=?", (sent, json.dumps(reply) if reply else None, self.lane(reply), iid))
        return [("react", mid, "👀")]

    @staticmethod
    def lane(reply):
        """Ответ на сообщение с чужими словами ведём рядом: иначе они остались бы в основном разговоре и урезали бы его права до /new."""
        return "side" if reply and "note" in reply else "main"

    @staticmethod
    def running(con, jobs=False):
        """Идущие ходы: [(turn, текст, начат)]. jobs: вместе с тихими, о которых владельцу не говорим."""
        return con.execute("SELECT turn,text,started FROM inbox WHERE status='running' AND (lane!='job' OR ?) ORDER BY id", (jobs,)).fetchall()

    def end_jobs(self, con, status, rows=None, text=None, tokens=0):
        """Закрывает тихие задания внутри транзакции: смена статуса и итог модулю вместе, поэтому итог приходит ровно один раз."""
        for iid, module, ext in rows if rows is not None else con.execute(
                "SELECT id,module,ext_id FROM inbox WHERE lane='job' AND status IN ('new','running')").fetchall():
            if con.execute("UPDATE inbox SET status=?, tokens=? WHERE id=? AND lane='job' AND status IN ('new','running')",
                           (status, tokens, iid)).rowcount:
                registry.result(self.modules, con, module, ext, text, tokens)

    def stop(self, con):
        """Останавливает всё: и основную работу, и разговор рядом с ней, и тихие задания."""
        turns = [t for t, _, _ in self.running(con, jobs=True)]
        self.end_jobs(con, "failed")
        waiting = con.execute("SELECT message_id FROM inbox WHERE status IN ('new','files') UNION ALL "
                              "SELECT message_id FROM voices WHERE state='pending'").fetchall()
        con.execute("UPDATE inbox SET status='failed' WHERE status IN ('new','files','running')")
        con.execute("UPDATE voices SET state='failed' WHERE state='pending'")
        for turn in turns:
            permissions.cancel(con, turn or "")
        registry.told(self.modules, "on_stop", con)
        freed = con.execute("SELECT 1 FROM grants WHERE state='on'").fetchone()
        permissions.over(con)       # и у моста тоже
        store.notify(con, self.t("stopped_queue", n=len(waiting)) if waiting else self.t("stopped" if turns else "grants_off" if freed else "idle"))
        return [("stop", t) for t in turns if t] + [("react", m, "") for m, in waiting]

    def press(self, con, cb):
        data, mid = cb.get("data") or "", cb["message"].get("message_id")
        verb, _, arg = data.partition(":")
        answer = None
        if verb == "pinfo" or data.startswith("x:info:"):      # вопрос и его кнопки остаются
            nonce = arg.removeprefix("info:")
            live = permissions.is_open(con, nonce) or grants.known(con, nonce) if verb == "pinfo" else extend.asked(con, nonce)
            return [("callback", cb["id"], self.t("perm_sent" if live and permissions.send_details(con, nonce) else "outdated"))]
        if verb in ("pyes", "pno", "pall") and (got := permissions.press(con, verb, arg)):
            answer = got if isinstance(got, str) else self.t("denied" if verb == "pno" else "allowed")
            con.execute("UPDATE inbox SET progress=? WHERE status='running' AND turn=(SELECT turn FROM perms WHERE nonce=?)",
                        (time.time(), arg))
            if isinstance(got, str):     # список прошедшего можно открыть и потом
                return [("callback", cb["id"], answer), ("decided", mid, answer, [self.t("perm_more"), f"pinfo:{arg}"])]
        elif verb in ("again", "fresh") and arg.isdigit() and con.execute(
                "UPDATE inbox SET status='new', lane=CASE lane WHEN 'routine' THEN lane ELSE 'main' END, created=? WHERE id=? AND status IN ('failed','unsure')",
                (time.time(), int(arg))).rowcount:
            if verb == "fresh":
                store.put(con, f"session:{self.brain.name}", None)
            answer = self.t("retrying")
        elif verb == "r":
            answer = routines.press(con, self.cfg, arg)
        elif verb == "x":
            answer = extend.press(con, arg)
        elif data in ("s:passed", "s:done"):    # отдельным сообщением: кнопка бывает и под /status
            store.notify(con, settings.passed_text(con, self.cfg, data == "s:passed"), html=True)
            return [("callback", cb["id"], self.t("perm_sent"))]
        elif verb == "s":
            screen = settings.press(con, self.cfg, arg)
            return [("callback", cb["id"], "" if screen else self.t("outdated"))] + ([("screen", mid, *screen)] if screen else [])
        elif verb == "u" and (got := news.press(con, self.cfg, arg)):
            return [("callback", cb["id"], got[0]), ("decided", mid, got[0])] + ([("update", got[1])] if got[1] else [])
        elif verb == "m":
            answer = registry.button(self.modules, con, data)
            return [("callback", cb["id"], self.t("outdated") if answer is None else str(answer))] + (
                [("decided", mid, str(answer), *filter(None, [answer.button]))] if isinstance(answer, Done) else [])
        if answer is None:
            return [("callback", cb["id"], self.t("outdated"))]
        return [("callback", cb["id"], answer), ("decided", mid, answer)]

    def update(self, version):
        try:
            news.launch(version)
        except (Exception, SystemExit) as e:
            log(f"обновление: {type(e).__name__}")
            con = store.connect()
            self.tell(con, news.t(self.cfg, "no_start"), html=True)
            con.close()

    def send_status(self):
        try:
            login = self.brain.check()
        except ZaykaError as e:
            login = str(e)
        except Exception:
            login = self.t("st_unknown")
        con = store.connect()
        try:
            with tx(con):
                store.notify(con, self.status(con, login), 
                             [[settings.t(self.cfg, "b_done"), "s:done"]] * bool(grants.day(con, False))
                             + [[settings.t(self.cfg, "b_passed"), "s:passed"]] * bool(grants.day(con)) or None, html=True)
        finally:
            con.close()

    def status(self, con, login):
        busy = self.running(con)
        queue = con.execute("SELECT (SELECT count(*) FROM inbox WHERE status IN ('new','files') AND lane!='job') + "
                            "(SELECT count(*) FROM voices WHERE state='pending')").fetchone()[0]
        own = {"brain": self.brain.name.capitalize(), "login": login.strip().rstrip("."), "queue": queue or self.t("st_empty"),
               "now": "; ".join(self.t("st_busy", min=int((time.time() - at) / 60), text=short(text, 60)) for _, text, at in busy)
               or self.t("st_free"),
               "session": self.t("st_going" if store.get(con, f"session:{self.brain.name}") else "st_new"),
               "modules": ", ".join(m.title for m in self.modules) or self.t("st_none")}
        n, desk = len(grants.day(con)), self.cfg["permissions"].get("bridge") == "safe"
        done, alone = len(grants.day(con, False)), self.cfg["permissions"].get("level") == "free"
        return "\n\n".join([self.t("status", **{k: permissions.soft(v, 600) for k, v in own.items()}),
                            *[self.t("st_done", n=done)] * bool(done or alone),
                            *[self.t("st_passed", n=n)] * bool(n or desk),
                            *filter(None, [routines.status(con, self.cfg)]),
                            *map(dressed, registry.statuses(self.modules, con))])

    def voice_step(self, con):
        for ext, fid, source, mid, seen in con.execute(
                "SELECT ext_id,file_id,source,message_id,first_seen FROM voices WHERE state='pending' "
                "ORDER BY first_seen, rowid").fetchall():
            text, problem = "", self.t("voice_bad")
            try:
                text = self.hear(self.tg.download(fid)).strip()
            except ApiError as e:
                if time.time() - seen < MAX_AGE:  # нет связи: попробуем позже
                    log(f"голосовое: {e}")
                    continue
                problem = self.t("voice_lost")
            except ZaykaError as e:
                problem = str(e)
            except Exception as e:
                log(f"голосовое: {type(e).__name__}")
            with tx(con):
                if not con.execute("UPDATE voices SET state=? WHERE ext_id=? AND state='pending'",
                                   ("done" if text else "failed", ext)).rowcount:
                    continue  # пока слушали, пришёл /stop
                reply = store.get(con, f"reply:{ext}")
                con.execute("DELETE FROM kv WHERE k=?", (f"reply:{ext}",))
                if text:
                    actions = self.accept(con, source, ext, text, mid, seen, reply)
                    if ("react", mid, "👀") not in actions:  # короткая команда, ответ уже дан
                        actions.append(("react", mid, ""))
                else:
                    store.notify(con, problem)
                    actions = [("react", mid, "")]
            for name, *args in actions:
                self.act(name, *args)

    def attach_step(self, con):
        """Скачивает фото и файлы в рабочую папку и отдаёт команду дальше."""
        for iid, source, text, mid, created in con.execute(
                "SELECT id,source,text,message_id,created FROM inbox WHERE status='files' AND id IN "
                "(SELECT iid FROM attachments GROUP BY iid HAVING max(seen)<=?) ORDER BY id", (time.time() - ALBUM,)).fetchall():
            if self.download(con, iid, created):
                self.attached(con, iid, source, text, mid)

    def download(self, con, iid, created):
        """False: нет связи, попробуем позже."""
        for aid, fid, name in con.execute("SELECT id,file_id,name FROM attachments WHERE iid=? AND path IS NULL ORDER BY id",
                                          (iid,)).fetchall():
            try:
                path = save(name, self.tg.download(fid))
            except (ApiError, ZaykaError, OSError, SystemExit) as e:
                log(f"вложение: {e if isinstance(e, ApiError) else type(e).__name__}")
                if isinstance(e, ApiError) and e.code != 400 and time.time() - created < MAX_AGE:
                    return False
                path = ""
            with con:
                con.execute("UPDATE attachments SET path=? WHERE id=?", (path, aid))
        return True

    def attached(self, con, iid, source, text, mid):
        with tx(con):
            rows = con.execute("SELECT name,path FROM attachments WHERE iid=? ORDER BY id", (iid,)).fetchall()
            con.execute("DELETE FROM attachments WHERE iid=?", (iid,))
            if not con.execute("SELECT 1 FROM inbox WHERE id=? AND status='files'", (iid,)).fetchone():
                return              # пока качали, пришёл /stop
            lost, got = [n for n, p in rows if not p], [p for _, p in rows if p]
            if lost:
                store.notify(con, self.t("file_lost", names=", ".join(lost)))
            state, full = "new" if got else "failed", self.t("files", text=text or self.t("no_caption"), paths="\n".join(got))
            if got and source.endswith("-forwarded"):   # чужие файлы сами не открываем: ждём команды владельца
                remember_foreign(con, iid, full, "", mid)
                store.notify(con, self.t("file_foreign", names=", ".join(Path(p).name for p in got)))
                state = "done"
            con.execute("UPDATE inbox SET status=?, text=? WHERE id=?", (state, full if got else text, iid))
        if state != "new":
            self.act("react", mid, "")

    # ---------- работа ----------

    def recover(self, con, restart=False):
        """Ход, которого этот процесс не ведёт, прерван падением. Идущие ходы не трогает."""
        with tx(con):
            rows = [r for r in con.execute("SELECT id,text,message_id,turn FROM inbox WHERE status='running' AND lane!='job'").fetchall()
                    if r[3] not in self.active]
            dead = [r for r in con.execute("SELECT id,module,ext_id,turn FROM inbox WHERE status='running' AND lane='job'").fetchall()
                    if r[3] not in self.active]
            self.end_jobs(con, "failed", [r[:3] for r in dead])
            for iid, text, _, turn in rows:
                con.execute("UPDATE inbox SET status='unsure' WHERE id=?", (iid,))
                store.notify(con, self.t("unsure", text=short(text)), [[self.t("retry"), f"again:{iid}"]])
                permissions.cancel(con, turn or "")
            if restart:
                permissions.cancel(con)
        for _, _, mid, _ in rows:
            self.act("react", mid, "")

    # Вложения и разбор пересланного, начатые раньше, должны закончиться: следующая команда может быть о них.
    NEXT = ("SELECT id,source,text,message_id,created,reply FROM inbox i WHERE status='new' AND lane='main' AND NOT EXISTS("
            "SELECT 1 FROM inbox f WHERE f.id<i.id AND (f.status='files' OR f.status='running' AND f.source LIKE '%-forwarded')) ")

    def worker_step(self, con):
        if any(t not in self.active for t, _, _ in self.running(con, jobs=True)):
            self.recover(con)
        self.take(con, "main", self.NEXT + "ORDER BY id LIMIT 1")

    def side_step(self, con):
        """Основная работа надолго занята: сообщение владельца не ждёт её, а получает короткий разговор рядом. Туда же идут ответы
        на сообщения с чужими словами."""
        self.take(con, "side", "SELECT id,source,text,message_id,created,reply FROM inbox WHERE status='new' AND lane='side' ORDER BY id LIMIT 1")
        if con.execute("SELECT 1 FROM inbox m WHERE status='running' AND lane='main' AND (started<? OR EXISTS("
                       "SELECT 1 FROM perms WHERE state='open' AND turn=m.turn))", (time.time() - self.limits["side_wait"],)).fetchone():
            self.take(con, "side", self.NEXT + "AND source IN ('telegram','telegram-forwarded') ORDER BY id LIMIT 1")

    def routine_step(self, con):
        """Регулярные дела: по одному, рядом с перепиской."""
        routines.step(con)
        self.take(con, routines.LANE, "SELECT id,source,text,message_id,created,reply FROM inbox WHERE status='new' AND lane='routine' ORDER BY id LIMIT 1")

    def job_step(self, con):
        """Тихие задания модулей: по одному, рядом с перепиской, которую они не задерживают."""
        self.take(con, "job", "SELECT id,source,text,message_id,created,reply FROM inbox WHERE status='new' AND lane='job' ORDER BY id LIMIT 1")

    def take(self, con, lane, query):
        """Берёт одну команду. Выбор и отметка в одной транзакции, поэтому двум дорожкам одна команда не достанется."""
        turn = None
        try:
            with tx(con):
                row = con.execute(query).fetchone()
                if not row or self.closing.is_set():
                    return
                iid, source, text, mid, created, reply = row
                if time.time() - created > MAX_AGE and lane == "job":
                    self.end_jobs(con, "failed", con.execute("SELECT id,module,ext_id FROM inbox WHERE id=?", (iid,)).fetchall())
                elif time.time() - created > MAX_AGE:
                    con.execute("UPDATE inbox SET status='failed' WHERE id=?", (iid,))
                    store.notify(con, self.t("stale", text=short(text)))
                else:
                    turn, full, given = f"{iid}-{secrets.token_hex(8)}", text, {}
                    self.active.add(turn)
                    if not source.endswith("-forwarded") and lane != "job":
                        full, given = self.compose(con, lane, iid, source, text, json.loads(reply) if reply else None)
                    con.execute("UPDATE inbox SET status='running', started=?, progress=NULL, turn=?, lane=?, mixed=? WHERE id=?",
                                (time.time(), turn, lane, int(bool(given.get("foreign"))), iid))
                    if given.get("foreign") or given.get("seen"):
                        store.mark_seen(con, turn)
                    session = store.get(con, f"session:{self.brain.name}") if lane == "main" else None
                    epoch = store.get(con, "epoch")
            if turn:
                self.turn(con, turn, iid, source, text, full, session, epoch, given, lane, mid)
        finally:
            self.active.discard(turn)
            self.stopped.discard(turn)
        self.act("react", mid, "")

    def compose(self, con, lane, iid, source, text, reply):
        """Команда владельца и всё, что мозгу нужно знать к ней: каждый блок отдельно и с пометкой, что это данные."""
        blocks, given = [], {}
        if more := con.execute("SELECT text FROM corrections WHERE iid=? ORDER BY id", (iid,)).fetchall():     # просьбу повторяют после сбоя
            con.execute("UPDATE corrections SET given=1 WHERE iid=?", (iid,))
            text = self.t("midway_again", text=text, body="\n\n".join(t for t, in more))
        if lane == routines.LANE:
            words, last, seen = routines.about(con, con.execute("SELECT ext_id FROM inbox WHERE id=?", (iid,)).fetchone()[0])
            blocks.append(marked(self.cfg, "routine_block", words=words, body=still(cut(plain(last), 3000)) or "—"))
            return "\n\n".join([*blocks, self.t("command", text=text)]), {"seen": seen}
        if lane == "side":
            busy = "; ".join(f"«{short(t)}»" for _, t, _ in self.running(con))
            blocks.append(marked(self.cfg, "side_block" if busy else "card_block", running=busy, cli="zayka",
                                 body=pairs(con, self.cfg, "source IN ('telegram','plaud','button')") or "—"))
        if lane == "main" and (carry := store.get(con, "carry")) and carry["new"] == store.get(con, f"session:{self.brain.name}"):
            blocks.append(marked(self.cfg, "tidy_block", body=pairs(con, self.cfg, "source IN ('telegram','plaud','button') AND lane='main'") or "—"))
            given["carry"] = True
        if lane != "side" and (said := pairs(con, self.cfg, "lane IN ('side','routine') AND told IS NULL", hide=True)):
            blocks.append(marked(self.cfg, "told_block", body=said))
            given["told"] = con.execute("SELECT max(id) FROM inbox WHERE lane IN ('side','routine') AND status='done'").fetchone()[0]
        if source in OWN and lane == "main" and (lost := store.get(con, "missed", [])):
            blocks.append(marked(self.cfg, "missed_block", body=still("\n".join(t for _, t in lost))))
            given["missed"] = lost
        if source in OWN:
            items, hint = take_foreign(con, iid, text, reply)
            if items:
                blocks.append(foreign_text(self.cfg, items))
                given["foreign"] = True
            elif hint:
                blocks.append(self.t("foreign_hint", at=time.strftime("%H:%M", time.localtime(hint["at"])), id=hint["id"],
                                     cli="zayka"))
            if not reply and (cards := store.card_hint(con)):
                blocks.append(self.t("card_hint", list="\n".join(f"{time.strftime('%H:%M', time.localtime(at))}. {about}" for at, about in cards)))
            if reply and not reply["foreign"]:
                blocks.append(marked(self.cfg, "reply_block", body=still(reply["text"])))
        return ("\n\n".join([*blocks, self.t("command", text=text)]) if blocks else text), given

    def turn(self, con, turn, iid, source, text, full, session, epoch, given, lane, mid):
        result, error, buttons, lost, unstarted, why, trouble = None, None, None, False, False, "", None
        try:
            with spend.on("tasks" if lane == routines.LANE else "scout" if lane == "job" else "talk"):
                result, lost = self.think(turn, source, full, session, lane in ("main", "side"))
        except NotLoggedIn as e:
            unstarted, trouble = True, {"kind": "login", "brain": self.brain.name, "at": time.time()}
            error, buttons = self.t("login", brain=self.brain.name, text=short(text), error=e), ["again"]
        except Exception as e:
            log(f"ход {iid}: {type(e).__name__}")
            unstarted = getattr(e, "session_lost", False)
            why = str(e) if isinstance(e, ZaykaError) else self.t("internal", type=type(e).__name__)
            trouble = {"kind": "limit", "brain": self.brain.name, "at": time.time()} if isinstance(e, Limit) else None
            error, buttons = self.t("failed", error=why, text=short(text)), ["again"] + ["fresh"] * bool(session)
        finally:
            with self.drawing:      # после этого поздний черновик под ответом уже не появится
                self.live.pop(turn, None)
        if self.closing.is_set():  # выключают посреди хода: после запуска владелец узнает, что исход неизвестен
            return
        if lane == "job":           # остановленное уже закрыл stop
            with tx(con):
                self.end_jobs(con, "done" if result else "failed", con.execute(
                    "SELECT id,module,ext_id FROM inbox WHERE turn=?", (turn,)).fetchall(), result.text if result else None, result.tokens if result else 0)
                permissions.cancel(con, turn)
            return
        forwarded = source.endswith("-forwarded")
        with tx(con):
            if result or trouble:       # для окна приложения: вход и лимит человек чинит сам
                store.put(con, "trouble", trouble)
            stopped, same = not store.alive(con, turn), store.get(con, "epoch") == epoch
            # Сессию храним и после /stop, но не после /new, нажатого во время хода.
            if result and result.session_id and same and lane == "main":
                store.put(con, f"session:{self.brain.name}", result.session_id)
                store.put(con, f"context:{self.brain.name}", {"size": result.context, "at": time.time()})
                if given.get("carry"):
                    store.put(con, "carry", None)
            if forwarded and not stopped and same:
                remember_foreign(con, iid, text, result.text if result else "", mid)
            elif unstarted and given.get("foreign"):  # после прочих сбоев материал ждёт повтора этой же команды
                release_foreign(con, iid)
            if result and given.get("missed"):
                store.put(con, "missed", [m for m in store.get(con, "missed", []) if m not in given["missed"]])
            if result and given.get("told"):
                con.execute("UPDATE inbox SET told=? WHERE lane IN ('side','routine') AND told IS NULL AND status='done' AND id<=?",
                            (turn, given["told"]))
            if not stopped:
                con.execute("UPDATE inbox SET status=?, result=?, tokens=? WHERE id=?",
                            ("done" if result else "failed", result.text if result and not forwarded else None,
                             result.tokens if result else 0, iid))
            if not stopped and result:      # дописанное в последний миг: теперь это следующая просьба
                for num, late in con.execute("SELECT id,text FROM corrections WHERE iid=? AND NOT given ORDER BY id", (iid,)).fetchall():
                    store.enqueue(con, "telegram", f"late:{num}", late)
                con.execute("UPDATE corrections SET given=1 WHERE iid=?", (iid,))
            permissions.cancel(con, turn)
            if lane == routines.LANE and not stopped:
                routines.finished(con, self.cfg, con.execute("SELECT ext_id FROM inbox WHERE id=?", (iid,)).fetchone()[0], bool(result), why or error or "")
            if lane == routines.LANE and result and routines.quiet(result.text):
                pass        # само дело велит молчать, когда сказать нечего
            elif not stopped and error:
                label = {"again": "retry", "fresh": "retry_new"}
                store.notify(con, error, [[self.t(label[b]), f"{b}:{iid}"] for b in buttons])
            elif not stopped:
                if lost:
                    store.notify(con, self.t("session_lost"))
                answer = result.text.strip() or self.t("empty")
                store.notify(con, inert(answer) if forwarded else answer, html=True)
                if not forwarded:
                    store.put(con, f"answer:{con.execute('SELECT max(id) FROM outbox').fetchone()[0]}", source)

    def think(self, turn, source, text, session, show=False):
        """Возвращает (Result, прошлый разговор потерян)."""
        if source.endswith("-forwarded"):  # чужой текст: без инструментов и вне основного разговора
            # Памяти и инструкций модулей здесь нет намеренно: чужой текст не должен до них дотянуться.
            res = self.brain.think(self.t("foreign", text=text, mark=secrets.token_hex(6)),
                                   system=persona.system(self.cfg, config.home()))
            res.session_id = None
            return res, False

        def ask(question):  # мозг может спросить из любого потока, поэтому соединение своё
            own = store.connect()
            try:
                return permissions.request(own, question, turn)
            finally:
                own.close()

        def cancelled():
            return turn in self.stopped or self.closing.is_set()

        def progress(tool="", note="", text=""):
            self.live[turn] = (tool, note, text)

        kw = {"system": self.system(source), "workdir": config.workdir(self.cfg), "ask": ask, "cancelled": cancelled, "turn": turn}
        if show and source in OWN:
            kw["progress"] = progress
        con = store.connect()
        try:
            carry = store.get(con, "carry") or {}
        finally:
            con.close()
        tries = [session] + [carry.get("old")] * (carry.get("new") == session) + [None] if session else [None]
        for n, one in enumerate(tries):
            try:
                return self.brain.run(text, one, **kw), bool(session) and one is None
            except ZaykaError as e:
                # session_lost: мозг ещё ничего не делал, поэтому повтор безопасен. Сначала разговор до уборки, потом новый.
                if n == len(tries) - 1 or not getattr(e, "session_lost", False) or cancelled():
                    raise

    def system(self, source):
        """Инструкции мозгу. Меняются редко: от их неизменности зависит, возьмёт ли он начало разговора из кеша."""
        skills = ""
        from . import brains
        other = brains.neighbour(self.brain.name)
        if source in OWN:
            con = store.connect()
            try:
                skills = "\n\n".join(filter(None, [extend.prompt(con), self.t("midway", mark=store.owner_mark(con))]))
            finally:
                con.close()
        return persona.system(self.cfg, config.home(), [*registry.prompts(self.modules), *([skills, self.t("self_code", cli=persona.cli_command(), src=config.workdir(self.cfg) / "zayka-src")] if source in OWN else []), *(
            [self.t("neighbour", name=other[0], path=other[1])] if other else [])])

    # ---------- уборка в паузе ----------
    # Длинный разговор мозг перечитывает на каждый шаг. Пока владелец молчит, сжимаем копию и подменяем ею разговор. Эпоха прежняя,
    # поэтому отметка о прочитанном чужом тексте остаётся: в выжимке он тоже есть.

    def taken(self, con):
        """Основной разговор кому-то нужен прямо сейчас."""
        return self.closing.is_set() or bool(con.execute(
            "SELECT 1 FROM inbox WHERE status IN ('new','files','running') AND lane='main' UNION ALL SELECT 1 FROM voices WHERE state='pending' "
            "UNION ALL SELECT 1 FROM perms WHERE state='open' LIMIT 1").fetchone())

    def tidy_step(self, con):
        name, now = self.brain.name, time.time()
        session, about = store.get(con, f"session:{name}"), store.get(con, f"context:{name}") or {"size": self.limits["tidy_from"], "at": 0}    # размер неизвестен: разговор от прежней версии
        if not getattr(self.brain, "compact", None) or not session or about.get("size", 0) < self.limits["tidy_from"] \
                or now - about["at"] < self.limits["tidy_after"] or now < store.get(con, "tidy_rest", 0) or self.taken(con):
            return
        epoch = store.get(con, "epoch")
        try:
            with spend.on("talk"):
                got = self.brain.compact(session, system=self.system("telegram"), workdir=config.workdir(self.cfg),
                                         cancelled=lambda: self.taken(con), keep=self.t("tidy_keep"))
        except Exception as e:
            from .brains import Cancelled
            if isinstance(e, Cancelled):        # владелец написал: ему отвечает прежний разговор, а уборка подождёт
                return
            log(f"уборка: {e if isinstance(e, ZaykaError) else type(e).__name__}")
            with con:
                store.put(con, "tidy_rest", time.time() + TIDY_REST)
            return
        with tx(con):
            if store.get(con, "epoch") != epoch or store.get(con, f"session:{name}") != session or self.taken(con):
                return
            store.put(con, f"session:{name}", got.session_id)
            store.put(con, f"context:{name}", {"size": 0, "at": time.time()})
            store.put(con, "carry", {"new": got.session_id, "old": session})
        log(f"уборка: разговор сжат, было {about['size']} токенов, заняло {time.time() - now:.0f} с")

    # ---------- черновик: чем занята ----------

    def sketch(self, con, now):
        tool, note, text = now
        if text and not registry.replies(self.modules, con):
            part, marked = split(closed(text), True)[-1]        # длинное показываем с конца
            part = honest_links(part) if marked else permissions.soft(part)
            return part or permissions.soft(plain(text)[-3000:])
        words = persona.DOING.get(tool, persona.WORKING)[0 if self.cfg["language"] == "ru" else 1]
        return f"<i>{permissions.soft(short(note, 120) if tool == 'Bash' and note else words)}…</i>"

    def draft_step(self, con):
        with self.drawing:
            turn = next(reversed(list(self.live)), None)
            if not turn or con.execute("SELECT 1 FROM perms WHERE state='open' AND turn=?", (turn,)).fetchone():
                self.drawn = None
                return
            new, at = (turn, self.sketch(con, self.live[turn])), time.monotonic()
            if not self.drawn or self.drawn[0] != new or at - self.drawn[1] > REDRAW:
                self.drawn = (new, at)
                self.tg.draft(int(turn.split("-")[0]), new[1])

    # ---------- исходящие ----------

    def as_audio(self, con, path, refused):
        """Голосовое не принято: то же обычным звуковым файлом. Почему так, объясняем один раз. False: не ушло и так."""
        try:
            with tempfile.TemporaryDirectory() as d:
                self.tg.send_audio(voice.playable(path, d))
        except (ApiError, OSError) as e:
            if isinstance(e, ApiError) and e.code not in (400, 413) and not e.unsure:
                raise
            return False
        with con:
            missed(con, self.t("missed_audio"))
            if NO_VOICE.search(refused.about) and not store.get(con, "voice_closed_told"):
                store.put(con, "voice_closed_told", True)
                store.notify(con, self.t("voice_closed"), html=True)
        return True

    def outbox_step(self, con):
        for fid, path, photo in con.execute("SELECT id,path,photo FROM files ORDER BY id").fetchall():
            try:
                if safe.never(path) and not permissions.is_details(path) or os.path.realpath(path) != path:      # файл подменили после постановки в очередь
                    raise OSError
                getattr(self.tg, ("send_file", "send_photo", "send_voice")[photo or 0])(path)
            except (ApiError, OSError) as e:
                if isinstance(e, ApiError) and e.code not in (400, 413) and not e.unsure:
                    raise
                sound = photo == 2 and isinstance(e, ApiError) and e.code == 400 and self.as_audio(con, path, e)
                with con:
                    error = self.t("file_unsure") if getattr(e, "unsure", False) else e if isinstance(e, ApiError) else type(e).__name__
                    instead = store.get(con, f"instead:{fid}")
                    if not sound:
                        failed = self.t("file_failed", name=Path(path).name, error=error)
                        store.notify(con, instead or failed, html=bool(instead))
                        missed(con, self.t("missed_text") if instead else failed)
            with con:
                con.execute("DELETE FROM files WHERE id=?", (fid,))
                con.execute("DELETE FROM kv WHERE k=?", (f"instead:{fid}",))
            if photo == 2 and safe.free(path):
                Path(path).unlink(missing_ok=True)
        for oid, text, raw, html in con.execute("SELECT id,text,buttons,html FROM outbox ORDER BY id").fetchall():
            if not self.handed(con, oid, text):
                self.deliver(con, oid, text, json.loads(raw) if raw else None, html)

    def handed(self, con, oid, text):
        """Ответ мозга взялось доставить расширение. Спрашиваем один раз: после сбоя уйдёт обычный текст."""
        source = store.get(con, f"answer:{oid}")
        if source is None:
            return False
        with con:
            con.execute("DELETE FROM kv WHERE k=?", (f"answer:{oid}",))
        if not registry.reply(self.modules, text, source):
            return False
        with con:
            con.execute("DELETE FROM outbox WHERE id=?", (oid,))
        return True

    def deliver(self, con, oid, text, buttons, html):
        about = store.get(con, f"about:{oid}")
        verb, _, nonce = (buttons[0][1] if buttons else "").partition(":")
        if verb != "pyes" or permissions.is_open(con, nonce):  # закрытый вопрос показывать незачем
            if html and verb != "pyes":
                text, html = (seen, True) if (seen := honest_links(text)) is not None else (plain(text), False)
            # Вопрос всегда одним сообщением: кнопки стоят рядом с командой, которую они разрешают.
            parts, key = [(text, True)] if verb == "pyes" and html else split(text, html), f"sent:{oid}"
            for n in range(store.get(con, key, 0), len(parts)):  # после обрыва продолжаем с того же куска
                part, marked = parts[n]
                last = buttons if n == len(parts) - 1 else None
                mid = None
                try:
                    mid = self.tg.send_part(part, marked, last)
                except ApiError as e:
                    if e.code != 400:
                        raise
                    log(f"{e}: сообщение не принято, пробую без кнопок")
                    try:
                        mid = self.tg.send_part(plain(part) if marked else part)
                    except ApiError as again:
                        if again.code != 400:
                            raise
                with con:
                    store.put(con, key, n + 1)
                    if about is not None:
                        store.card(con, mid, about)
                self.drawn = None       # любое сообщение стирает черновик
                if verb == "pyes" and last and mid:  # могли нажать на копии, которую мы только что убрали
                    state = con.execute("SELECT state FROM perms WHERE nonce=?", (nonce,)).fetchone()[0]
                    if state in ("yes", "no"):
                        self.act("decided", mid, self.t("allowed" if state == "yes" else "denied"))
        with con:
            con.execute("DELETE FROM outbox WHERE id=?", (oid,))
            con.execute("DELETE FROM kv WHERE k IN (?,?)", (f"sent:{oid}", f"about:{oid}"))

    def remind_step(self, con):
        with tx(con):  # перенос в outbox и удаление одной транзакцией: ни потерь, ни повторов
            for rid, text in con.execute("SELECT id,text FROM reminders WHERE due<=? ORDER BY due",
                                         (time.time(),)).fetchall():
                store.notify(con, self.t("remind", text=text), html=True)
                con.execute("DELETE FROM reminders WHERE id=?", (rid,))

    def busy(self, con):
        """Ходы, которые работают, а не ждут кнопки владельца: [(id, текст, начат, последняя весть)]."""
        return con.execute("SELECT id,text,started,max(started,coalesce(progress,0)) FROM inbox i WHERE status='running' "
                           "AND lane IN ('main','side') AND NOT EXISTS(SELECT 1 FROM perms WHERE state='open' AND turn=i.turn)").fetchall()

    def typing_step(self, con):
        """«Печатает…», пока мозг работает. Когда ждём разрешения, ход за владельцем."""
        if any(at > time.time() - TYPING_MAX for _, _, at, _ in self.busy(con)):
            self.tg.quiet("sendChatAction", chat_id=self.tg.owner, action="typing")

    def nag_step(self, con):
        """Долгое молчание не должно выглядеть как поломка."""
        now = time.time()
        with tx(con):
            for iid, text, at, last in self.busy(con):
                if now - last > self.limits["nag_after"]:
                    con.execute("UPDATE inbox SET progress=? WHERE id=?", (now + self.limits["nag_again"] - self.limits["nag_after"], iid))
                    store.notify(con, self.t("nag", text=short(text, 60), min=round((now - at) / 60)))

    # ---------- потоки ----------

    def steps(self):
        return [Step("приложение", self.app_step, .5), Step("голосовые", self.voice_step, 1), Step("ответы", self.outbox_step, .3),
                Step("вложения", self.attach_step, .5), Step("напоминания", self.remind_step, 5),
                Step("умения", lambda con: extend.step(con, self.restart), 2),
                Step("печатает", self.typing_step, 4), Step("долгая работа", self.nag_step, 30),
                Step("команды", self.worker_step, .3, 5), Step("разговор рядом", self.side_step, 1, 5),
                Step("задания", self.job_step, 1, 5), Step("регулярные дела", self.routine_step, 5, 5),
                Step("уборка", self.tidy_step, 15), Step("черновик", self.draft_step, 1.2),
                Step("меню", lambda con: settings.menu_step(con, self.cfg, self.tg), 600),
                Step("новые версии", lambda con: news.step(con, self.cfg), 600),
                Step("приложение для Mac", lambda con: mac.step(con, self.cfg), 5), *registry.steps(self.modules)]

    def app_step(self, con):
        """Окно на Mac само ходы не останавливает: просит об этом ядро."""
        if not store.get(con, "app:stop"):
            return
        with tx(con):
            store.put(con, "app:stop", False)
            actions = self.stop(con)
        for name, *args in actions:
            self.act(name, *args)

    def restart(self):
        """Закончить работу и запуститься заново. Новые ходы уже не берём."""
        self.anew = True
        self.closing.set()

    def loop(self, step):
        con, fails = store.connect(FILES), 0
        while not self.closing.is_set():
            try:
                step.run(con)
                if con.in_transaction:  # шаг забыл закрыть транзакцию: иначе он запер бы базу
                    con.commit()
                if step.alert_after and fails >= step.alert_after:
                    self.tell(con, self.t("step_back", name=step.name))
                fails = 0
            except (Exception, SystemExit) as e:  # поток не должен умирать из-за одного сбоя
                if con.in_transaction:
                    con.rollback()
                fails += 1
                why = str(e) if isinstance(e, ZaykaError) else type(e).__name__
                if fails in (1, 10, 100) or fails % 1000 == 0:
                    log(f"{step.name}: сбой {fails} подряд: {why}")
                if fails == step.alert_after:
                    self.tell(con, step.alert_text or self.t("step_failed", name=step.name, error=short(why, 200)))
            self.closing.wait(step.pause if not fails else max(step.pause, min(60, step.pause + 2 * fails)))
        con.close()

    def tell(self, con, text, html=False):
        try:
            with con:
                store.notify(con, text, html=html)
        except sqlite3.Error as e:
            log(f"предупреждение не записано: {type(e).__name__}")


def save(name, data):
    """Файл из чата в рабочую папку: безопасное имя, без права запуска, с отметкой карантина."""
    from .modules.inbox.files import Refused, Saver, target
    try:
        with Saver(target("attachments")) as saver, saver.new(name.replace("@", "_"), "file") as out:
            out.write(data)
        return str(Path(out.path).resolve())
    except Refused as e:
        raise ZaykaError(str(e)) from None


def lock():
    """Держит блокировку, пока жив процесс."""
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    config.home().chmod(0o700)
    f = open(config.home() / "lock", "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        sys.exit("Зайка уже запущена")
    return f


def scrub_env(token):
    """Мозг наследует окружение ядра, поэтому токена в нём быть не должно ни под каким именем."""
    for k, v in list(os.environ.items()):
        if k in ("TELEGRAM_BOT_TOKEN", "ZAYKA_TURN") or token in v:
            del os.environ[k]


def rise(con):
    """Прошлый запуск не попрощался: значит, упал. По этим отметкам окно на Mac видит падения по кругу."""
    now = time.time()
    with tx(con):
        if store.get(con, "up"):
            store.put(con, "crashes", [*store.get(con, "crashes", []), now][-10:])
        store.put(con, "up", now)


def leave(con):
    """Обычная остановка это не падение."""
    with tx(con):
        store.put(con, "up", 0)


def run():
    held = lock()
    first = store.connect(FILES)
    rise(first)
    extend.boot(first)          # может вернуть прошлую версию расширения, поэтому раньше настроек
    first.close()
    cfg, sec = config.load(), config.secrets()
    if not sec.get("TELEGRAM_BOT_TOKEN") or not sec.get("OWNER_ID"):
        sys.exit("нет токена бота или владельца, сначала запусти setup")
    scrub_env(sec["TELEGRAM_BOT_TOKEN"])
    os.environ["ZAYKA_HOME"] = str(config.home())
    con = store.connect(FILES)
    brain, failed = make_brain(cfg), []
    tg = Telegram(sec["TELEGRAM_BOT_TOKEN"], sec["OWNER_ID"], config.home() / "last_message")
    modules = registry.load(lambda name: context(name, cfg, brain, Groups(tg)), cfg, failed)
    if extend.loaded(con, failed):
        leave(con)
        extend.again()
    app = App(cfg, tg, brain, modules)
    if failed:
        app.tell(con, app.t("module_failed", names=", ".join(failed)))
    app.recover(con, restart=True)
    with tx(con):
        settings.greet(con, cfg)
    con.close()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    threads = {s.name: threading.Thread(target=app.loop, args=(s,), daemon=True, name=s.name) for s in app.steps()}
    log("принимаю команды")
    try:
        for th in threads.values():
            th.start()
        app.loop(Step("telegram", app.telegram_step, .1))
    except KeyboardInterrupt:
        log("останавливаюсь")
        con = store.connect(FILES)
        extend.stopped(con)
        leave(con)
        con.close()
    finally:  # мозг должен успеть остановить свой процесс, иначе тот продолжит работу без присмотра
        app.closing.set()
        for name in ("команды", "разговор рядом", "задания", "регулярные дела", "уборка"):
            threads[name].join(timeout=10)
        held.close()
    if app.anew:
        con = store.connect(FILES)
        leave(con)
        con.close()
        extend.again()

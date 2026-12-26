"""Черновик с кнопкой «Отправить»: сообщение уходит из личного Telegram владельца только после его нажатия.

Кому, на какое сообщение и что именно, записано в строке до карточки и потом не меняется. Отправляет отдельный процесс
(accounts tg-send): он получает только номер строки и пропускает в Telegram ровно один запрос с этим текстом.

offered -> ready (нажал, 10 секунд на «Отменить») -> sending -> wire (запрос уже в пути) -> sent.
stale: в чате появилось новое; failed: Telegram не принял; unsure: связь оборвалась в пути; old, no: заменён или не нужен.
"""
import json
import re
import secrets
import subprocess
import sys
import time

from ... import store
from ...api import Done, ZaykaError
from ...brains import common
from ...permissions import soft
from .sentry import SCHEMA, accounts_cmd, accounts_env, ask_accounts, clock, spend, spent, tg_python
from .text import LINK, PHONE, SITE, clean, stdin_text

LONG = 2000             # знаков в сообщении
LIVE = 86_400           # столько ждёт карточка
WAIT, LATE = 10, 120    # секунд на «Отменить»; не ушло за столько после нажатия: спросим заново
DAY = 20                # сообщений в день
EDIT = 600              # столько ждём новый текст
KEEP = 3 * 86_400       # столько храним тексты
MONEY = re.compile(r"(?i)\d[\d\s.,]*(?:₽|\$|€|₸|руб|тыс|млн|р\b|евро|доллар|тенге)|[$€]\s?\d")


def whom(home, cfg, chat):
    """Кто это на самом деле: имя, @имя и номер берём у Telegram, а не из слов мозга."""
    got = ask_accounts(home, cfg, "tg-whom", str(chat))
    if got.get("error"):
        raise ZaykaError(got["error"])
    return got


def offer(con, got, text, sid=None, reply=False, head="", notify=store.notify):
    """Новая карточка. Прежняя для того же чата гаснет: нажать можно только на последнюю. Внутри транзакции."""
    text = text.strip()
    con.execute("UPDATE inbox_drafts SET state='old' WHERE chat=? AND state IN ('offered','ready','stale','failed')", (got["chat"],))
    more = {k: got.get(k) for k in ("user", "contact", "same", "said", "mine")}
    to = (reply if type(reply) is int else got["last"]) if reply and got["last"] else None
    did = con.execute("INSERT INTO inbox_drafts(sid,chat,who,reply_to,last,text,more,random_id,state,made) VALUES(?,?,?,?,?,?,?,?,'offered',?)",
                      (sid, got["chat"], got["who"], to, got["last"], text, json.dumps(more, ensure_ascii=False), secrets.randbits(62) + 1, time.time())).lastrowid
    about = [f"@{got['user']}" if got.get("user") else "", "в контактах" if got.get("contact") else "нет в контактах"]
    risky = [w for w, rx in (("ссылку", LINK), ("ссылку", SITE), ("телефон", PHONE), ("сумму", MONEY)) if rx.search(text)]
    lines = [head, f"<b>Отправить: {soft(got['who'], 80)}?</b>", soft(", ".join(filter(None, about))),
             f"Есть ещё один с таким именем: {soft(', '.join(got['same']), 200)}. Проверь, что это тот." if got.get("same") else "",
             f"\n{'Твоё последнее сообщение' if got.get('mine') else 'Пишет'}: «{soft(clean(got['said'], 400), 400)}»" if got.get("said") else "",
             f"\n<blockquote>{soft(text, LONG)}</blockquote>",
             "Проверь " + " и ".join(dict.fromkeys(risky)) + "." if risky else "",
             "Уйдёт от твоего имени" + (", ответом на его сообщение." if to else ".")]
    notify(con, "\n".join(filter(None, lines)), [["Отправить", f"m:inbox:send:{did}"], ["Изменить", f"m:inbox:fix:{did}"], ["Не надо", f"m:inbox:drop:{did}"]],
           html=True, about=f"Черновик {did}, ещё не отправлен. Другой текст в тот же чат: zayka module inbox draft --again {did}, текст в stdin")
    return did


def cli(argv, home, cfg):
    """draft --signal N | --to ИМЯ | --again N [--reply]. Сам ничего не отправляет: только карточка владельцу."""
    reply, argv = "--reply" in argv, [a for a in argv if a != "--reply"]
    if len(argv) != 2 or argv[0] not in ("--signal", "--to", "--again"):
        sys.exit("draft --signal НОМЕР | --to ИМЯ | --again НОМЕР [--reply], текст сообщения в stdin")
    con = store.connect(SCHEMA)
    try:
        key, arg = argv
        sid, before = None, None
        if key == "--to":       # кому писать, решает только сам владелец, а не присланный текст
            common.owner_only(con)
            chat = arg
        elif not (arg.isascii() and arg.isdigit()):
            sys.exit("нужен номер")
        elif key == "--signal":
            row = con.execute("SELECT chat FROM inbox_signals WHERE id=? AND kind='chat'", (int(arg),)).fetchone()
            if not row:
                sys.exit("Это не личный чат: отправить могу только в личный Telegram. Покажи черновик текстом.")
            chat, sid = row[0], int(arg)
        else:
            row = con.execute("SELECT chat, sid, reply_to FROM inbox_drafts WHERE id=?", (int(arg),)).fetchone()
            if not row:
                sys.exit("такого черновика нет")
            chat, sid, before = row
        text = stdin_text(LONG)
        got = whom(home, cfg, chat)
        con.execute("BEGIN IMMEDIATE")
        with con:
            offer(con, got, text, sid, reply or before or False)
    finally:
        con.close()
    print("Карточка с текстом и кнопкой «Отправить» уже у владельца. Пока он не нажал, ничего не ушло. Текст в ответе не повторяй.")


class Post:
    """Половина модуля inbox, которая отвечает за карточки и отправку."""

    def __init__(self, ctx, cfg):
        self.ctx, self.cfg = ctx, cfg

    # ---------- кнопки: внутри транзакции ядра ----------

    def press(self, con, verb, did):
        row = con.execute("SELECT state, made, who FROM inbox_drafts WHERE id=?", (did,)).fetchone()
        if not row:
            return Done("Уже неактуально")
        state, made, who = row
        if state == "old":
            return Done("Есть черновик новее")
        if state == "offered" and time.time() - made > LIVE:
            con.execute("UPDATE inbox_drafts SET state='late' WHERE id=?", (did,))
            state = "late"
        move = lambda new, *was, **k: con.execute(
            f"UPDATE inbox_drafts SET state=?, due=? WHERE id=? AND state IN ({','.join('?' * len(was))})", (new, k.get("due"), did, *was)).rowcount
        if verb in ("send", "anew"):
            if state == "offered" and verb == "send" or state == "unsure" and verb == "anew":
                if time.time() < store.get(con, "inbox_post_off", 0):
                    return "Telegram пока ограничил отправку. Попробуй " + clock(store.get(con, "inbox_post_off", 0))
                if spent(con, "posts") >= DAY:
                    return f"Сегодня уже отправлено {DAY} сообщений, больше не могу"
                move("ready", state, due=time.time() + WAIT)
                return Done(f"Отправлю через {WAIT} секунд", ["Отменить", f"m:inbox:halt:{did}"])
        elif verb == "halt":
            if move("no", "ready"):
                return Done("Не отправляю")
            return Done("Уже отправлено") if state == "sent" else "Уже отправляю, отменить нельзя" if state in ("sending", "wire") else Done("Уже неактуально")
        elif verb == "drop":
            if move("no", "offered", "unsure", "late"):
                return Done("Хорошо, не надо")
        elif verb == "fix" and state == "offered":
            store.put(con, "inbox_edit", {"id": did, "at": time.time()})
            self.ctx.notify(con, f"<b>Пришли новый текст следующим сообщением</b>\nПолучатель: {soft(who, 80)}. Перед отправкой снова покажу и спрошу.", html=True)
            return "Жду новый текст"
        return Done({"sent": "Уже отправлено", "no": "Уже отменено", "late": "Черновик устарел, попроси новый"}.get(state, "Уже неактуально")) \
            if state not in ("ready", "sending", "wire", "offered", "unsure") else "Уже отправляю"

    def typed(self, con, text):
        """Слова владельца после «Изменить» становятся новым текстом дословно. True: взяли."""
        edit = store.get(con, "inbox_edit")
        if not edit:
            return False
        store.put(con, "inbox_edit", None)
        if time.time() - edit["at"] > EDIT or text.startswith("/"):
            return False
        row = con.execute("SELECT sid, chat, who, reply_to, last, more FROM inbox_drafts WHERE id=? AND state='offered'", (edit["id"],)).fetchone()
        if not row:
            return False
        if len(text) > LONG:
            store.put(con, "inbox_edit", edit)
            self.ctx.notify(con, f"Слишком длинно: {len(text)} знаков, а нужно до {LONG}. Пришли короче.")
            return True
        sid, chat, who, to, last, more = row
        offer(con, {"chat": chat, "who": who, "last": last, **json.loads(more)}, text, sid, to or False, notify=self.ctx.notify)
        return True

    def stop(self, con):
        con.execute("UPDATE inbox_drafts SET state='no' WHERE state='ready'")
        store.put(con, "inbox_edit", None)

    # ---------- отправка ----------

    def run(self, did):
        """Отдельный процесс. None: пропал без ответа, судим по строке в базе."""
        try:
            r = subprocess.run([*accounts_cmd(tg_python(self.ctx.home, self.cfg)), "tg-send"], input=json.dumps(did), capture_output=True,
                               text=True, encoding="utf-8", timeout=200, env=accounts_env(self.ctx.home))
            return json.loads(r.stdout) if not r.returncode else None
        except (subprocess.TimeoutExpired, ValueError, OSError):
            return None

    def step(self, con):
        now = time.time()
        # Остались от прошлого запуска. Не дошло до отправки: точно не ушло. Запрос был в пути: сначала поищем в чате.
        for did, state in con.execute("SELECT id, state FROM inbox_drafts WHERE state IN ('sending','wire')").fetchall():
            self.done(con, did, self.run(did) if state == "wire" else None)
        for did, due in con.execute("SELECT id, due FROM inbox_drafts WHERE state='ready' AND due<=? ORDER BY due", (now,)).fetchall():
            with con:
                late = now - due > LATE
                if not con.execute("UPDATE inbox_drafts SET state=? WHERE id=? AND state='ready'", ("sending", did)).rowcount:
                    continue
            self.done(con, did, {"state": "late"} if late else self.run(did))
        with con:
            con.execute("UPDATE inbox_drafts SET text='', more='{}' WHERE text!='' AND made<? AND state NOT IN ('ready','sending','wire')", (now - KEEP,))

    def done(self, con, did, got):
        """Чем кончилось. Повторно ничего не отправляем сами: после любой неясности решает владелец."""
        con.execute("BEGIN IMMEDIATE")
        with con:
            sid, chat, who, to, last, text, more, state = con.execute(
                "SELECT sid,chat,who,reply_to,last,text,more,state FROM inbox_drafts WHERE id=?", (did,)).fetchone()
            if state not in ("sending", "wire"):
                return
            got = got or {"state": "unsure" if state == "wire" else "failed", "why": "Нет связи с Telegram."}
            end = got["state"]
            con.execute("UPDATE inbox_drafts SET state=?, sent=? WHERE id=?", (end, time.time() if end == "sent" else None, did))
            name, again = soft(who, 80), {"chat": chat, "who": who, "last": last, **json.loads(more)}
            if end == "sent":
                spend(con, "posts")
                self.ctx.notify(con, self.ctx.say("Отправил{а|}: ") + name + ".", html=True)
            elif end == "unsure":
                self.ctx.notify(con, f"<b>Не знаю, дошло ли: {name}</b>\nСвязь оборвалась на отправке. Загляни в чат. Если сообщения там нет, отправлю ещё раз, двух одинаковых не будет.",
                                [["Отправить ещё раз", f"m:inbox:anew:{did}"], ["Не надо", f"m:inbox:drop:{did}"]], html=True)
            elif end in ("stale", "late"):
                head = "<b>Не успел{а|} отправить вовремя, поэтому спрашиваю ещё раз</b>\n" if end == "late" else \
                    "<b>Пока не отправил{а|}: в чате уже есть твоё новое сообщение</b>\n" if got.get("mine") else "<b>Пока не отправил{а|}: в чате появилось новое сообщение</b>\n"
                offer(con, {**again, **{k: got[k] for k in ("last", "said", "mine") if k in got}}, text, sid, to or False, self.ctx.say(head), self.ctx.notify)
            else:
                if got.get("rest"):
                    store.put(con, "inbox_post_off", time.time() + got["rest"])
                self.ctx.notify(con, f"<b>Не ушло: {name}</b>\n{soft(got.get('why') or 'Telegram не принял сообщение.', 300)}\n\nТекст:\n<blockquote>{soft(text, LONG)}</blockquote>", html=True,
                                about=f"Сообщение не отправлено. Попробовать снова: zayka module inbox draft --again {did}, текст в stdin")

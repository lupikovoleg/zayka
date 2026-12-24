"""Модуль places: Зайка в группах Telegram. Команды здесь для мозга владельца, а сами ответы людям в desk.py."""
import json
import os
import re
import sys
import time
import unicodedata

from ... import config, store
from ...api import ZaykaError
from ...brains import common
from ...permissions import soft
from ..inbox.text import BLANK, cut, framed, hide
from .desk import PROMPT, SCHEMA, Places, find, set_place

ABOUT, MANNER, DRAFT = 6000, 1500, 1000
HELP = PROMPT


def create(ctx):
    return Places(ctx)


def turn_text(con):
    """Слова владельца в этом ходе. Пусто, если ход не его или в него переслали чужое."""
    turn = os.environ.get("ZAYKA_TURN", "")
    row = con.execute("SELECT text FROM inbox WHERE turn=? AND status='running'", (turn,)).fetchone()
    return row[0] if row and common.source(turn) in common.OWNERS else ""


def flat(text):
    return " ".join(re.findall(r"\w+", text.lower()))


def offer(con, chat, kind, head, body, text="", new=None, msg=None, yes="Начать"):
    """Карточка с кнопкой. Новая того же рода гасит прежнюю: нажать можно только на последнюю."""
    more = json.dumps(new or {}, ensure_ascii=False)
    with con:
        for rid, old in con.execute("SELECT id, more FROM places_log WHERE chat=? AND kind=? AND msg IS ? AND state='offered'", (chat, kind, msg)).fetchall():
            if set(json.loads(old)) == set(new or {}):
                con.execute("UPDATE places_log SET state='old' WHERE id=?", (rid,))
        rid = con.execute("INSERT INTO places_log(chat,msg,kind,state,answer,more,at) VALUES(?,?,?,'offered',?,?,?)",
                          (chat, msg, kind, text, more, time.time())).lastrowid
        store.notify(con, f"<b>{head}</b>\n\n{body}", [[yes, f"m:places:yes:{rid}"], ["Не надо", f"m:places:no:{rid}"]], html=True,
                     about=f"Подробности: zayka module places show {chat}")
    print("Карточка с кнопкой уже у владельца. Пока он не нажал, ничего не изменилось и не ушло. Текст карточки в ответе не повторяй.")


def change(con, chat, name, own, head, body, done, **new):
    """Прямая просьба владельца действует сразу, иначе нужна кнопка."""
    if not own:
        return offer(con, chat, "card", head, body, new=new)
    with con:
        set_place(con, chat, **new)
    print(f"«{name}»: {done}. Скажи об этом владельцу.")


def signal(con, sid):
    """(группа, сообщение) по номеру просьбы, о которой писали владельцу."""
    has = con.execute("SELECT 1 FROM sqlite_master WHERE name='inbox_signals'").fetchone()
    row = has and sid.isdigit() and con.execute("SELECT key, chat, state FROM inbox_signals WHERE id=? AND kind='call'", (int(sid),)).fetchone()
    if not row:
        raise ZaykaError("Такой просьбы из группы нет.")
    if row[2] == "closed":
        print("Владелец, похоже, уже ответил там сам или прочитал обращение: упомяни это.")
    msg = row[0].rsplit(":", 1)[1]
    # В обычной группе у аккаунта владельца и у бота номера одного сообщения разные.
    same = row[0].startswith("place:") or row[1].startswith("-100")
    return row[1], int(msg) if same and msg.isdigit() else None


def show(con, chat, name):
    manner, about, folder, digest, pause = con.execute("SELECT manner, about, project, digest, pause FROM places WHERE chat=?", (chat,)).fetchone()
    n = con.execute("SELECT count(*) FROM places_facts WHERE chat=?", (chat,)).fetchone()[0]
    waiting = [{"карточка": k, "текст": a or json.loads(m)} for k, a, m in con.execute(
        "SELECT kind, answer, more FROM places_log WHERE chat=? AND state='offered'", (chat,))]
    return {"группа": name, "номер": chat, "как себя вести": manner, "справка": about, "проект": folder, "сводка": json.loads(digest or "null"),
            "молчит до": time.strftime("%d.%m %H:%M", time.localtime(pause)) if pause > time.time() else "", "заметок": n, "ждёт кнопки": waiting}


def log(con, chat):
    return [{"когда": time.strftime("%d.%m %H:%M", time.localtime(at)), "вид": k, "кто": w, "текст": cut(t or "", 700), "ответ": a, "состояние": s}
            for k, w, t, a, s, at in con.execute("SELECT kind, who, text, answer, state, at FROM places_log WHERE chat=? AND kind!='card' "
                                                 "ORDER BY id DESC LIMIT 30", (chat,)).fetchall()[::-1]]


def facts(con, chat):
    return [{"номер": i, "что": f, "кто сказал": w, "когда": time.strftime("%d.%m.%Y", time.localtime(at))} for i, f, w, at in con.execute(
        "SELECT id, fact, who, at FROM places_facts WHERE chat=? ORDER BY at", (chat,))]


def text_in(limit):
    # Невидимого владелец на карточке не заметил бы.
    text = "".join(c for c in sys.stdin.read() if c in "\n\t\u200d\ufe0f" or c not in BLANK and unicodedata.category(c)[0] != "C").strip()
    if not text or len(text) > limit:
        raise ZaykaError("Нужен текст из stdin." if not text else f"Длиннее {limit} знаков, сократи.")
    if hide(text) != text:
        raise ZaykaError("В тексте похоже на пароль, ключ или код. В группу такое нельзя, убери.")
    return text


def cli(argv):
    off, argv = "--off" in argv, [a for a in argv if a != "--off"]
    cmd, rest = argv[0] if argv else "", argv[1:]
    con = store.connect(SCHEMA)
    try:
        run(con, cmd, rest, off)
    finally:
        con.close()


def run(con, cmd, rest, off):
    turn = os.environ.get("ZAYKA_TURN", "")
    if cmd == "list":
        rows = con.execute("SELECT name, chat, state, pause FROM places WHERE state!='off' ORDER BY made").fetchall()
        return print(framed("\n".join(f"{n} ({c})" + (", ждёт решения владельца" if s == "ask" else ", молчу" if p > time.time() else "") for n, c, s, p in rows)) if rows else
                     "Пока ни в одной группе. Владелец добавляет меня в группу сам, как обычного участника.")
    if cmd in ("show", "log", "facts") and len(rest) == 1:
        chat, name = find(con, rest[0], ("on", "ask", "off"))
        with con:       # до вывода: дальше в ходе есть слова посторонних
            store.mark_seen(con, turn)
        got = {"show": lambda: show(con, chat, name), "log": lambda: log(con, chat), "facts": lambda: facts(con, chat)}[cmd]()
        return print(framed(json.dumps(got, ensure_ascii=False, indent=1)))
    if cmd not in ("about", "project", "manner", "digest", "draft", "pause", "resume", "leave", "forget") or not rest:
        return print(HELP)
    if common.source(turn) in ("scout", common.PART):
        raise ZaykaError("Сейчас нельзя: группы меняет только владелец.")
    if not turn and con.execute("SELECT 1 FROM inbox WHERE status='running'").fetchone():
        raise ZaykaError("Не понимаю, чья это просьба, поэтому не делаю.")
    said = turn_text(con)
    # Без хода команду набрал человек в терминале. Прочитано чужое: просьба могла прийти оттуда, поэтому карточка.
    own = not turn or bool(said) and not store.seen(con, turn)
    if cmd == "draft":
        return draft(con, rest)
    if cmd == "forget":
        if not (said or not turn) or len(rest) != 1 or not rest[0].isdigit():
            raise ZaykaError("Нужен номер заметки и прямая просьба владельца.")
        with con:
            n = con.execute("DELETE FROM places_facts WHERE id=?", (int(rest[0]),)).rowcount
        return print("Забыла." if n else "Такой заметки нет.")
    chat, name = find(con, rest[0])
    title, more = soft(name), rest[1:]
    if cmd == "about":
        text = text_in(ABOUT)
        offer(con, chat, "card", f"Справка для «{title}»", f"По ней я отвечаю людям, её может увидеть вся группа.\n\n{soft(text, ABOUT)}", new={"about": text})
    elif cmd == "manner":
        text = text_in(MANNER)
        word_for_word = bool(said) and f" {flat(text)} " in f" {flat(said)} "
        change(con, chat, name, word_for_word or not turn, f"Как вести себя в «{title}»", soft(text), "веду себя так, как сказал владелец", manner=text)
    elif cmd == "project":
        open_project(con, chat, name, more, off, bool(said) or not turn)
    elif cmd == "digest":
        if off:
            return change(con, chat, name, own, f"Сводка по «{title}»", "Больше не присылать.", "сводки больше не будет", digest="")
        if len(more) != 2 or more[0] not in ("group", "me") or not more[1].isdigit() or int(more[1]) > 23:
            raise ZaykaError("Нужно: digest ГРУППА group|me ЧАС")
        if not (config.home() / "inbox/telegram.json").exists():
            raise ZaykaError("Для сводки нужен личный Telegram владельца: сама я в группе вижу только обращения ко мне. Подключить: zayka module inbox setup")
        where = "в саму группу" if more[0] == "group" else "владельцу в личку"
        change(con, chat, name, own, f"Сводка по «{title}»", f"Каждый день в {more[1]}:00, {where}.", f"сводка каждый день в {more[1]}:00 {where}",
               digest=json.dumps({"to": more[0], "hour": int(more[1])}))
    elif cmd == "pause":        # замолчать можно и по ответу на карточку: хуже от этого не станет
        minutes = int(more[0]) if more and more[0].isdigit() else 0
        change(con, chat, name, True, "", "", f"молчу {minutes} мин" if minutes else "молчу, пока владелец не попросит вернуться",
               pause=time.time() + (min(minutes, 10 ** 6) * 60 or 3650 * 86_400))
    elif cmd == "resume":
        change(con, chat, name, own, f"Снова отвечать в «{title}»?", "Сейчас я там молчу.", "снова отвечаю", pause=0)
    elif cmd == "leave":
        offer(con, chat, "card", f"Выйти из «{title}»?", "Вернуть меня можно, только добавив заново.", new={"leave": True}, yes="Выйти")


def open_project(con, chat, name, more, off, own):
    from . import project as P
    if off:
        with con:       # закрыть можно всегда
            set_place(con, chat, project="", root="")
        return print(f"«{name}»: проект закрыт. Скажи об этом владельцу.")
    if not own or len(more) != 1:
        raise ZaykaError("Нужна папка и прямая просьба владельца.")
    folder, root = P.check(more[0])
    got = P.summary(folder, root)
    if not got["open"]:
        raise ZaykaError("В этой папке нет ни текстов, ни кода, которые можно показать группе.")
    offer(con, chat, "card", f"Открыть группе «{soft(name)}» проект «{soft(os.path.basename(folder))}»?",
          f"Папка: <code>{soft(folder)}</code>\n\nКогда людям не хватит справки, поищу ответ там и перескажу своими словами, без вопросов тебе. Менять там ничего не могу.\n\n"
          f"• Открыты тексты и код: {got['open']}\n• Закрыты ключи, настройки, таблицы, выгрузки и прочее: {got['closed']}\n\n"
          "Пароль, забытый в обычном тексте, могу не узнать. Открывай только то, что не страшно показать всей группе.",
          new={"project": folder, "root": root}, yes="Открыть")


def draft(con, rest):
    msg = None
    if rest[0] == "--signal" and len(rest) == 2:
        chat, msg = signal(con, rest[1])
        row = con.execute("SELECT name FROM places WHERE chat=? AND state='on'", (chat,)).fetchone()
        if not row:
            raise ZaykaError("Меня в этой группе нет, отправить не могу. Дай владельцу готовый текст в <code>, он отправит сам.")
        name = row[0]
    elif len(rest) == 1 and not rest[0].startswith("-"):
        chat, name = find(con, rest[0])
    else:
        raise ZaykaError("Нужно: draft ГРУППА или draft --signal НОМЕР")
    text = text_in(DRAFT)
    owner = store.get(con, "places_owner") or store.get(con, "inbox_me", "")
    text = (f"{owner} передаёт: " if owner else "Передаю от хозяина: ") + text
    offer(con, chat, "draft", f"Отправить в «{soft(name)}»?", f"<blockquote>{soft(text)}</blockquote>", text=text, msg=msg, yes="Отправить в группу")

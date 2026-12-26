"""Связь с приложением для Mac: строка JSON на вход, строка JSON на выход. Ничего не решает за ядро, а только читает и правит то же, что и оно.

Просьба: {"id": 1, "do": "tasks", "with": {...}}. Ответ: {"id": 1, "ok": данные} или {"id": 1, "error": "текст для человека"}.
Сама присылает {"event": "changed"}, когда в базе, настройках или памяти что-то поменялось, и {"event": "pair", ...} при знакомстве с ботом.
Секреты приходят только сюда, в stdin: в аргументах их увидела бы любая программа. Обратно они не отдаются.
Человек за окном и есть владелец, поэтому из хода Зайки команда не работает: иначе прочитанное письмо могло бы нажимать её кнопки."""
import contextlib
import html
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import brains, config, extend, grants, news, permissions, persona, registry, routines, settings, spend, store, voice
from .api import NotLoggedIn, ZaykaError
from .brains import links
from .install import doctor, mac, paths, service, setup, tools
from .install import update as install_update
from .install import voice as speech_files
from .modules import calendar, memory
from .modules.memory import inherit, tidy
from .modules.memory.note import parse
from .modules.places import desk
from .modules.inbox import debts, providers, sentry
from .modules.inbox import setup as mail_setup

DO, SLOW = {}, set()
TODAY, RUNS, LOG = 30, 10, 200
WATCH = .5              # как часто смотрим, не поменялось ли что-нибудь
answers = queue.Queue()     # «это ты?» при знакомстве с ботом
asking = [None]


def do(slow=False):
    """Просьба с именем функции. slow: идёт в своём потоке, чтобы окно не ждало сеть и launchd."""
    def add(f):
        DO[f.__name__] = f
        if slow:
            SLOW.add(f.__name__)
        return f
    return add


def text_of(value, most, what="Текст"):
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > most:
        raise ZaykaError(f"{what}: нужно до {most} знаков." if text else f"{what}: пусто.")
    return text


def plain(text):
    """Разметка Telegram в окне не нужна."""
    from .telegram import plain as strip
    return strip(text or "")


def first_line(text, most=140):
    line = next((x for x in plain(text).splitlines() if x.strip()), "")
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"


def ready():
    sec = config.secrets()
    return bool(sec.get("TELEGRAM_BOT_TOKEN") and sec.get("OWNER_ID"))


def restart(con):
    """Мягко: ядро дочитает настройки, когда закончит дела."""
    store.put(con, "ext:restart", True)


# ---------- Зайка ----------

def coming(con):
    rows = [{"kind": "task", "id": i, "title": n or first_line(t, 80), "at": at} for i, n, t, at in con.execute(
        "SELECT id,name,text,next FROM routines WHERE state='on'")]
    rows += [{"kind": "reminder", "id": i, "title": first_line(t, 80), "at": at} for i, t, at in con.execute("SELECT id,text,due FROM reminders")]
    return sorted(rows, key=lambda r: r["at"])


def done_today(con):
    d = time.localtime()
    midnight = time.mktime((d.tm_year, d.tm_mon, d.tm_mday, 0, 0, 0, 0, 0, -1))
    names = {i: n or first_line(t, 80) for i, n, t in con.execute("SELECT id,name,text FROM routines")}
    out = []
    for iid, ext, lane, text, result, at in con.execute(
            "SELECT id,ext_id,lane,text,result,started FROM inbox WHERE status='done' AND result IS NOT NULL AND started>? AND lane!='job' "
            "ORDER BY started DESC LIMIT ?", (midnight, TODAY)):
        if lane == routines.LANE and routines.quiet(result):
            continue
        own = lane == routines.LANE
        out.append({"id": iid, "at": at, "title": names.get(routines.number(ext), "") if own else first_line(text, 100), "about": first_line(result),
                    "kind": "task" if own else "ask"})
    return out


def looping(con):
    """Падает сразу после каждого запуска: launchd поднимает её снова раз в полминуты."""
    now = time.time()
    falls = [t for t in store.get(con, "crashes", []) if now - t < 300]
    return len(falls) >= 3 and now - falls[-1] < 90


@do()
def state(con, app="99.0.0"):
    cfg = config.load()
    pid = service.state()
    now = [{"id": i, "title": first_line(t, 100), "at": at, "waits": bool(w)} for i, t, at, w in con.execute(
        "SELECT id,text,started,EXISTS(SELECT 1 FROM perms WHERE state='open' AND turn=i.turn) FROM inbox i "
        "WHERE status='running' AND lane!='job' ORDER BY id")] if pid else []
    alive = bool(pid) and paths.locked(config.home() / "lock")
    trouble = store.get(con, "trouble")
    if trouble and trouble["brain"] != cfg["brain"]:
        trouble = None
    return {"name": cfg["name"], "gender": cfg["gender"], "language": cfg["language"], "brain": cfg["brain"], "links": {n: cfg["brains"][n]["auth"] for n in LINKS},
            "models": {n: cfg["brains"][n].get("model") or "" for n in LINKS}, "level": cfg["permissions"].get("level"), "ready": ready(), "running": alive,
            "service": "on" if pid is not None else "off" if service.plist().exists() else "none", "looping": looping(con),
            "installed": bool(paths.installed()), "version": paths.version(paths.installed()) if paths.installed() else "",
            "bot": store.get(con, "bot", ""), "update": news.waiting(con) or "", "updating": install_update.progress(), "fresh": mac.waiting(app), "now": now, "today": done_today(con), "soon": coming(con)[:5],
            "trouble": trouble, "polled": store.get(con, "polled", 0), "unreached": store.get(con, "poll_failed", 0),
            "queue": con.execute("SELECT count(*) FROM inbox WHERE status='new' AND lane!='job'").fetchone()[0]}


@do()
def usage(con, days=30):
    if days not in (7, 30, 90):
        raise ZaykaError("Есть 7, 30 и 90 дней.")
    return spend.report(con, days)


@do()
def ask(con, text):
    """Просьба владельца голосом или из окна. Дальше она идёт как написанная в Telegram, туда же придёт и ответ."""
    text = text_of(text, 8000, "Просьба")
    if not ready():
        raise ZaykaError("Сначала подключи бота.")
    with con:
        iid = store.enqueue(con, "telegram", f"app:{secrets.token_hex(8)}", text)
        store.notify(con, f"<i>С Mac:</i> {permissions.soft(text, 1500)}", html=True)
    return {"id": iid}


@do()
def asked(con, id):
    """Что с просьбой: для голосовой плашки."""
    row = con.execute("SELECT status,result,turn FROM inbox WHERE id=?", (int(id),)).fetchone()
    if not row:
        raise ZaykaError("Такой просьбы нет.")
    waits = con.execute("SELECT 1 FROM perms WHERE turn=? AND state='open'", (row[2],)).fetchone()
    ahead = con.execute("SELECT count(*) FROM inbox WHERE id<? AND lane='main' AND status IN ('new','running')", (int(id),)).fetchone()[0]
    return {"status": row[0], "answer": plain(row[1]), "waits": bool(waits), "ahead": ahead}


@do()
def answer(con, id):
    row = con.execute("SELECT text,result,started FROM inbox WHERE id=? AND status='done'", (int(id),)).fetchone()
    if not row:
        raise ZaykaError("Ответ уже не хранится.")
    return {"ask": row[0], "answer": plain(row[1]), "at": row[2]}


@do()
def stop(con):
    with con:
        store.put(con, "app:stop", True)


# ---------- дела ----------

def runs(con, rid):
    return [{"id": i, "at": at, "ok": s == "done", "running": s in ("new", "running"), "answer": first_line(r)} for i, at, s, r in con.execute(
        "SELECT id,coalesce(started,created),status,result FROM inbox WHERE lane=? AND ext_id LIKE ? ORDER BY id DESC LIMIT ?", (routines.LANE, f"routine:{rid}:%", RUNS))]


@do()
def tasks(con):
    own = [{"id": i, "name": plain(n) or first_line(t, 60), "text": plain(t), "rule": r, "words": w, "state": s, "next": nx if s == "on" else None, "fails": f, "why": plain(why),
            "gone": g, "runs": runs(con, i)} for i, n, t, r, w, s, nx, f, why, g in con.execute(
        "SELECT id,name,text,rule,words,state,next,fails,why,gone FROM routines WHERE state!='off' OR gone>? ORDER BY id", (time.time() - routines.KEEP,))]
    return {"tasks": [t for t in own if t["state"] != "off"], "gone": [t for t in own if t["state"] == "off"],
            "reminders": [{"id": i, "text": plain(t), "at": at} for i, t, at in con.execute("SELECT id,text,due FROM reminders ORDER BY due")],
            **promises(con)}


def promises(con):
    """Договорённости и недавно закрытые. Таблица есть, только если почта и Telegram хоть раз включались."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='inbox_debts'").fetchone():
        return {"debts": [], "closed": []}
    show = lambda r: {k: r[k] for k in ("id", "side", "who", "what", "quote", "since", "hint")} | {"due": r["due"] and debts.at_hour(r["due"])}
    return {"debts": [show(r) for r in debts.rows(con)], "closed": [show(r) for r in debts.rows(con, "'done','drop'", time.time() - 7 * 86_400)]}


@do()
def debt(con, id, act):
    acts = {"done": debts.close, "later": debts.later, "drop": lambda c, i: debts.close(c, i, "drop"), "open": debts.reopen}
    if act not in acts:
        raise ZaykaError("Так с договорённостью нельзя.")
    with con:
        if not acts[act](con, int(id)):
            raise ZaykaError("Эта договорённость уже изменилась.")


@do()
def debts_set(con, on):
    with config.editing() as cfg:
        cfg["modules"].setdefault("inbox", {})["debts"] = bool(on)


def kept(con, table, id, text):
    """Окно показывает текст без разметки. Не поменяли слова: оставляем прежний вместе с ней."""
    row = con.execute(f"SELECT text FROM {table} WHERE id=?", (int(id),)).fetchone() if id is not None else None
    return row[0] if row and plain(row[0]).strip() == text else None


def rule_of(rule):
    """check рассчитан на терминал: первая строка его отказа понятна и в окне."""
    try:
        return routines.check(" ".join(str(rule).split()))
    except SystemExit as e:
        why = str(e).splitlines()[0]
        raise ZaykaError(why[:1].upper() + why[1:] + ".") from None


@do()
def save_task(con, text, rule, words, name="", id=None):
    text, words, name = text_of(text, 4000, "Что сделать"), text_of(words, 200, "Расписание"), " ".join(str(name).split())[:80]
    rule = " ".join(str(rule).split())
    due = rule_of(rule)
    text = kept(con, "routines", id, text) or text
    con.execute("BEGIN IMMEDIATE")
    with con:
        if id is None:
            if con.execute("SELECT count(*) FROM routines WHERE state!='off'").fetchone()[0] >= routines.MAX:
                raise ZaykaError(f"Дел уже {routines.MAX}, сначала убери лишнее.")
            id = con.execute("INSERT INTO routines(name,rule,words,text,next,made) VALUES(?,?,?,?,?,?)", (name, rule, words, text, due, time.time())).lastrowid
        elif not con.execute("UPDATE routines SET name=?, rule=?, words=?, text=?, next=? WHERE id=? AND state!='off'", (name, rule, words, text, due, int(id))).rowcount:
            raise ZaykaError("Этого дела уже нет.")
    return {"id": id, "next": due}


@do()
def task(con, id, act):
    acts = {"pause": lambda: con.execute("UPDATE routines SET state='paused' WHERE id=? AND state='on'", (int(id),)).rowcount,
            "run": lambda: con.execute("UPDATE routines SET next=? WHERE id=? AND state='on'", (time.time(), int(id))).rowcount,
            "resume": lambda: routines.resume(con, int(id)), "remove": lambda: routines.remove(con, int(id)), "restore": lambda: routines.restore(con, int(id))}
    if act not in acts:
        raise ZaykaError("Так с делом нельзя.")
    with con:
        if not acts[act]():
            raise ZaykaError({"resume": "Время этого дела уже прошло. Выбери новое и сохрани.", "run": "Дело на паузе, сначала включи его."}.get(act, "Дело уже изменилось."))


@do()
def save_reminder(con, text, at, id=None):
    text = text_of(text, 2000, "Напоминание")
    if float(at) <= time.time():
        raise ZaykaError("Это время уже прошло.")
    text = kept(con, "reminders", id, text) or html.escape(text, quote=False)       # напоминание уходит в Telegram с разметкой
    with con:
        if id is None:
            id = con.execute("INSERT INTO reminders(due,text) VALUES(?,?)", (float(at), text)).lastrowid
        elif not con.execute("UPDATE reminders SET due=?, text=? WHERE id=?", (float(at), text, int(id))).rowcount:
            raise ZaykaError("Это напоминание уже пришло.")
    return {"id": id}


@do()
def drop_reminder(con, id):
    with con:
        con.execute("DELETE FROM reminders WHERE id=?", (int(id),))


# ---------- память ----------

STAMP = re.compile(r"(.+)\.(\d{15,})")


def old_notes():
    """Прежние тексты из корзины: {имя: [(когда, файл)]}, свежие первыми."""
    out = {}
    for p in (memory.folder() / ".trash").glob("*.md"):
        if (m := STAMP.fullmatch(p.stem)) and p.is_file() and not p.is_symlink():
            out.setdefault(m[1], []).append((int(m[2]) / 1e9, p))
    return {n: sorted(v, reverse=True) for n, v in out.items()}


def shown(note, at, **more):
    return {"name": note.name, "about": note.about, "text": note.full(), "rule": note.type == memory.RULE, "at": at, "from": note.origin and "Claude Code", **more}


@do()
def notes(con):
    con.executescript(tidy.SCHEMA)
    own, old, gone, why = memory.notes(), old_notes(), [], tidy.why(con)
    have = {n.name for n in own}
    for name, files in old.items():
        if name not in have:
            with contextlib.suppress(OSError):
                note = parse(files[0][1].read_text("utf-8", "replace"), name)
                note.name = name
                gone.append(shown(note, files[0][0]))
    out = []
    for n in own:
        with contextlib.suppress(OSError):
            when, quote = why.get(n.name, (0, ""))
            out.append(shown(n, (memory.folder() / f"{n.name}.md").stat().st_mtime, older=n.name in old, itself=bool(when), quote=quote))
    mine = config.load()["modules"].get("memory", {})
    return {"on": mine.get("enabled") is True, "tidy": tidy.view(con), "notes": out, "me": tidy.page(), "gone": sorted(gone, key=lambda g: -g["at"]), "inherit": mine.get("inherit") or []}


@do(slow=True)
def inherited(con):
    """Сколько заметок есть у Claude Code и Codex: читает сотни файлов, поэтому отдельно."""
    return {s: len(inherit.load(sources=[s], cfg=config.load()["modules"].get("memory", {}))) for s in inherit.SOURCES}


def write_note(con, name, text, rule, before=None):
    memory.folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    name, own = memory.clean(name), {n.name: n for n in memory.notes()}
    old = own.get(before) if before else None
    if name != before and name in own:
        raise ZaykaError(f"Запись «{name}» уже есть.")
    note = parse(text_of(text, memory.MAX_BODY, "Запись"), name)
    note.name, note.origin = name, old.origin if old else ""
    note.type = memory.RULE if rule else old.type if old and old.type != memory.RULE else "project"
    memory.check(note)
    if note != old:
        by_hand(con, name, lambda: put_note(note, old), before)
    return {"name": name}


def put_note(note, old):
    memory.put(note, old)
    if old and old.name != note.name:
        (memory.folder() / f"{old.name}.md").unlink(missing_ok=True)


def by_hand(con, name, act, before=None):
    """Правка владельца. Ночной разбор такую запись не трогает."""
    con.execute("BEGIN IMMEDIATE")
    with con, memory.hold():
        act()
        tidy.lock(con, name, before)


@do()
def save_note(con, name, text, rule=False, before=None):
    return write_note(con, name, text, rule, before)


@do()
def forget(con, name):
    with memory.hold():
        memory.trash(memory.get(name).name)


@do()
def restore_note(con, name):
    """Забытое возвращается, а у живой записи прежний текст меняется местами с нынешним."""
    name = memory.clean(name)
    files = old_notes().get(name)
    if not files:
        raise ZaykaError("Прежнего текста нет.")
    note = parse(files[0][1].read_text("utf-8", "replace"), name)
    note.name = name
    memory.check(note)
    by_hand(con, name, lambda: (memory.put(note, next((n for n in memory.notes() if n.name == name), None)), files[0][1].unlink(missing_ok=True)))


@do()
def save_self(con, text):
    """Страница «О себе» целиком. Пусто: начать заново."""
    memory.folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    with memory.hold():
        tidy.set_page(str(text))


@do()
def tidy_now(con):
    """Разбирает служба: приложение только просит."""
    if not paths.locked(config.home() / "lock"):
        raise ZaykaError("Сейчас я не запущена. Включи меня, и сразу начну.")
    con.executescript(tidy.SCHEMA)
    with con:
        store.put(con, "memory_tidy_now", True)


@do()
def tidy_set(con, on=None, tell=None, thoughts=None):
    with config.editing() as cfg:
        mine = cfg["modules"].setdefault("memory", {})
        for key, value in (("tidy", on), ("tidy_tell", tell), ("thoughts", thoughts)):
            if value is not None:
                mine[key] = bool(value)


@do()
def tidy_undo(con, id):
    con.execute("BEGIN IMMEDIATE")
    with con:
        return {"text": tidy.undo(con, int(id))}


@do()
def inherit_from(con, source, on):
    if source not in inherit.SOURCES:
        raise ZaykaError("Такого источника нет.")
    with config.editing() as cfg:
        mine = cfg["modules"].setdefault("memory", {})
        mine["inherit"] = [s for s in inherit.SOURCES if (s in (mine.get("inherit") or []) if s != source else on)]


# ---------- группы ----------

@do()
def groups(con):
    con.executescript(desk.SCHEMA)
    out = []
    for chat, name, st, manner, about, project, digest, pause in con.execute(
            "SELECT chat,name,state,manner,about,project,digest,pause FROM places WHERE state!='off' ORDER BY made").fetchall():
        last = con.execute("SELECT max(at) FROM places_log WHERE chat=? AND kind='ask' AND state='sent'", (chat,)).fetchone()[0]
        facts = [{"id": i, "text": f, "who": w or "", "at": at} for i, f, w, at in con.execute("SELECT id,fact,who,at FROM places_facts WHERE chat=? ORDER BY at DESC", (chat,))]
        out.append({"chat": chat, "name": name, "asks": st == "ask", "manner": manner, "about": about, "project": project, "digest": json.loads(digest or "null"),
                    "pause": pause if pause > time.time() else 0, "last": last, "facts": facts})
    return {"groups": out, "digests": (config.home() / "inbox/telegram.json").exists()}


@do()
def save_group(con, chat, **new):
    """about, manner, project, pause, digest: ровно то, что человек поправил в окне."""
    con.executescript(desk.SCHEMA)
    limits = {"about": 6000, "manner": 1500}
    if not new or set(new) - {*limits, "project", "pause", "digest"}:
        raise ZaykaError("Этого у группы поменять нельзя.")
    for k, most in limits.items():
        if len(str(new.get(k, ""))) > most:
            raise ZaykaError(f"Слишком длинно, нужно до {most} знаков.")
    if new.get("project"):
        from .modules.places import project
        new["project"], new["root"] = project.check(str(new["project"]))
    elif "project" in new:
        new["root"] = ""
    if "digest" in new:
        d = new["digest"]
        if d and not (d.get("to") in ("group", "me") and d.get("hour") in range(24)):
            raise ZaykaError("Итоги: выбери время.")
        new["digest"] = json.dumps(d) if d else ""
    with con:
        desk.set_place(con, str(chat), **new)


@do()
def forget_fact(con, id):
    con.executescript(desk.SCHEMA)
    with con:
        con.execute("DELETE FROM places_facts WHERE id=?", (int(id),))


# ---------- подключения, умения, разрешения ----------

@do()
def skills(con):
    cfg = config.load()
    own = [{"name": n, "title": settings.label(cfg, settings.MODULES[n]), "about": next((m[2] for m in setup.MODULES if m[0] == n), ""),
            "on": settings.is_on(cfg, n), "can": bool(settings.by_button(cfg, n))} for n in settings.packages()]
    learned = []
    for n in cfg["extensions"]:
        if n not in settings.MODULES:
            about = ""
            with contextlib.suppress(Exception):
                about = str(extend.manifest(extend.where() / n).get("about") or "")
            learned.append({"name": n, "title": extend.title(n).strip("«»"), "about": about, "on": extend.enabled(n), "can": True})
    return {"skills": own, "learned": learned, "later": bool(store.get(con, "ext:restart"))}


@do()
def skill(con, name, on):
    cfg, on = config.load(), bool(on)
    if name in cfg["extensions"] and name not in settings.MODULES:
        extend.enable(name, on)
        with con:
            if not on:
                store.put(con, "ext:todo", [t for t in store.get(con, "ext:todo", []) if t["name"] != name])
            restart(con)
        return
    if name not in settings.packages() or on and not settings.by_button(cfg, name):
        raise ZaykaError("Здесь нужен вход, его делают в Терминале: zayka setup modules")
    if settings.is_on(cfg, name) == on:
        return
    if name == "memory" and on:
        memory.folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    if not on:
        settings.change(cfg, "modules", name, "ready", value=True)
    elif name == "scout" and "level" not in cfg["modules"].get("scout", {}):
        settings.change(cfg, "modules", "scout", "level", value="calm")
    settings.change(cfg, "modules", name, "enabled", value=on)
    with con:
        restart(con)


@do(slow=True)
def put_calendar(con):
    """macOS спросит о доступе сама, от имени программы «Зайка Календарь»."""
    if calendar.app.call("request").get("access") != "full":
        raise ZaykaError(calendar.app.NO_ACCESS)
    cfg = config.load()
    own = store.connect(calendar.SCHEMA)
    try:
        calendar.target(own, cfg)
    except calendar.app.Unsure:
        raise
    except ZaykaError:      # своего рядом не создать: пишем в первый, где это можно
        can = [c for c in calendar.app.call("calendars")["calendars"] if c["writable"]]
        if not can:
            raise ZaykaError("Календаря, в который можно писать, на этом Mac нет.") from None
        settings.change(cfg, "modules", "calendar", "calendar", value=f"{can[0]['source']}/{can[0]['title']}")
    finally:
        own.close()
    settings.change(cfg, "modules", "calendar", "enabled", value=True)
    settings.change(cfg, "modules", "calendar", "ready", value=True)
    with con:
        restart(con)


# ---------- почта и личный Telegram ----------

def inbox_on(con):
    """Первый вход включает и сам присмотр, дальше ядро дочитывает настройки, когда освободится."""
    cfg = config.load()
    if not settings.is_on(cfg, "inbox"):
        settings.change(cfg, "modules", "inbox", "enabled", value=True)
    settings.change(cfg, "modules", "inbox", "ready", value=True)
    with con:
        restart(con)


def inbox_off(con):
    """Отключили последнее: присматривать не за чем."""
    if not any((config.home() / "inbox" / f).exists() for f in sentry.CONF.values()):
        settings.change(config.load(), "modules", "inbox", "enabled", value=False)
        settings.change(config.load(), "modules", "inbox", "ready", value=False)
    with con:
        restart(con)


def chat_conf():
    try:
        return json.loads((config.home() / "inbox" / sentry.CONF["chat"]).read_text())
    except (OSError, ValueError):
        return {}


@do()
def accounts(con):
    """Что подключено. Паролей и ключей здесь нет."""
    mail = [{"email": b.get("email", ""), "service": next((p["title"] for p in providers.PROVIDERS.values() if b.get("host", "imap.yandex.ru") in (p["host"], p.get("spare"))), b.get("host", ""))}
            for b in sentry.mailboxes(config.home())]
    tg = chat_conf()
    return {"mail": mail, "telegram": bool(tg), "name": tg.get("name") or "", "keys": bool(tg.get("api_id")), "debts": debts.on(),
            "services": [{"id": k, "title": p["title"], "host": p["host"], "domains": list(p["domains"]), "help": p["brief"], "page": p["page"]} for k, p in providers.PROVIDERS.items()]}


@do(slow=True)
def mail_add(con, email, password, service="", host="", port=993):
    email, password, host = str(email).strip(), str(password), str(host).strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        raise ZaykaError("Это не похоже на адрес почты.")
    if service and service not in providers.PROVIDERS:
        raise ZaykaError("Такого сервиса нет.")
    if service:
        host, port, password = providers.PROVIDERS[service]["host"], 993, re.sub(r"\s", "", password)
    if not re.fullmatch(r"[a-z0-9.-]+", host) or not str(port).isdecimal() or not 0 < int(port) < 65536:
        raise ZaykaError("Впиши адрес сервера IMAP, например imap.example.com.")
    if not password.strip() or not password.isascii():
        raise ZaykaError("Это не похоже на пароль приложения.")
    try:
        mail_setup.connect_mail(config.home(), email, password.strip(), service or None, host, int(port))
    except SystemExit as e:
        raise ZaykaError(str(e).replace(" Ничего не сохранено.", "")) from None
    inbox_on(con)


@do()
def mail_drop(con, email):
    mail_setup.drop_mail(config.home(), email)
    inbox_off(con)


class Entry:
    """Вход в Telegram по шагам. Говорит отдельная программа, потому что библиотека Telegram живёт в своём окружении."""
    now, lock = None, threading.Lock()

    def __init__(self, python):
        env = {**sentry.accounts_env(config.home()), "PYTHONUTF8": "1"}
        self.p = subprocess.Popen([*sentry.accounts_cmd(python), "tg-login"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.late = threading.Timer(900, self.p.kill)       # забыли на полпути
        self.late.daemon = True
        self.late.start()

    def say(self, **what):
        try:
            self.p.stdin.write(json.dumps(what) + "\n")
            self.p.stdin.flush()
            line = self.p.stdout.readline()
        except (OSError, ValueError):
            line = ""
        if not line:
            raise ZaykaError("Вход прервался. Начни заново.")
        return json.loads(line)

    def close(self):
        self.late.cancel()
        self.p.kill()
        self.p.wait()
        for f in (self.p.stdin, self.p.stdout):
            with contextlib.suppress(OSError):
                f.close()


def tg_say(con, **what):
    entry = Entry.now
    if not entry:
        raise ZaykaError("Вход прервался. Начни заново.")
    got = entry.say(**what)
    if "ask" in got:
        return {"next": got["ask"], "wrong": got.get("wrong", ""), "name": ""}
    tg_stop(con)
    if "done" not in got:
        raise ZaykaError(got.get("error") or "Не получилось войти.")
    if not got.get("same"):
        mail_setup.new_owner()
    inbox_on(con)
    return {"next": "done", "wrong": "", "name": got["done"]}


@do(slow=True)
def tg_start(con, phone, api_id="", api_hash=""):
    phone, api_id, api_hash = re.sub(r"[\s()-]", "", str(phone)), str(api_id).strip(), str(api_hash).strip()
    if not re.fullmatch(r"\+\d{7,15}", phone):
        raise ZaykaError("Впиши номер с плюсом и кодом страны.")
    if not chat_conf().get("api_id") and not (api_id.isdecimal() and re.fullmatch(r"[0-9a-f]{32}", api_hash)):
        raise ZaykaError("Скопируй api_id и api_hash целиком: первый из цифр, второй из 32 знаков.")
    with Entry.lock:
        tg_stop(con)
        try:
            python = mail_setup.library(config.home(), config.load()["modules"].get("inbox", {}))
        except (subprocess.CalledProcessError, OSError):
            raise ZaykaError("Не получилось скачать то, что нужно для Telegram. Проверь интернет и повтори.") from None
        except SystemExit as e:
            raise ZaykaError(str(e)) from None
        Entry.now = Entry(python)
    return tg_say(con, phone=phone, **({"api_id": int(api_id), "api_hash": api_hash} if api_id else {}))


@do(slow=True)
def tg_answer(con, code="", password=""):
    return tg_say(con, **({"password": str(password)} if password else {"code": re.sub(r"\D", "", str(code))}))


@do()
def tg_stop(con):
    entry, Entry.now = Entry.now, None
    if entry:
        entry.close()


@do(slow=True)
def tg_drop(con):
    """Закрыть вход и забыть аккаунт вместе с ключами."""
    home, cfg = config.home(), config.load()["modules"].get("inbox", {})
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run([*sentry.accounts_cmd(sentry.tg_python(home, cfg)), "tg-logout"], env=sentry.accounts_env(home), stdin=subprocess.DEVNULL, capture_output=True, timeout=150)
    for f in (home / "inbox").glob("personal.session*"):
        f.unlink(missing_ok=True)
    (home / "inbox" / sentry.CONF["chat"]).unlink(missing_ok=True)
    mail_setup.new_owner()
    inbox_off(con)


@do()
def rights(con):
    cfg = config.load()
    level = cfg["permissions"].get("level")
    if level == "free" and store.get(con, "free") is not True:      # файл поправили руками, а владелец не подтверждал
        level = "ask"
    names = permissions.titles()
    return {"level": level, "secrets": cfg["permissions"].get("secrets") is True, "bridge": cfg["permissions"].get("bridge"), "desktop": settings.is_on(cfg, "desktop"),
            "spare": cfg["permissions"].get("spare") is True,
            "log": [{"at": at, "what": plain(w), "from": (names.get(t.removeprefix(permissions.BRIDGE)) or "Claude Desktop") if t.startswith(permissions.BRIDGE) else ""}
                    for bridge in (False, True) for at, t, w in grants.day(con, bridge)[:LOG]]}


@do()
def set_rights(con, level=None, secrets=None, bridge=None, spare=None):
    cfg = config.load()
    if level is not None:
        if level not in settings.NEVER:
            raise ZaykaError("Такого уровня нет.")
        with con:
            store.put(con, "free", level == "free")
            store.put(con, "hello", False)
        settings.change(cfg, "permissions", "level", value=level)
        if level == "free":     # о таком владелец должен узнать и на телефоне
            with con:
                store.notify(con, settings.t(cfg, "free_on"), html=True)
    if secrets is not None:
        settings.change(cfg, "permissions", "secrets", value=bool(secrets))
    if spare is not None:
        settings.change(cfg, "permissions", "spare", value=bool(spare))
    if bridge is not None:
        if bridge not in settings.BRIDGE:
            raise ZaykaError("Такого уровня нет.")
        settings.change(cfg, "permissions", "bridge", value=bridge)
    with con:
        restart(con)


@do()
def rename(con, name=None, gender=None):
    cfg = config.load()
    if name is not None:
        name = " ".join(str(name).split())
        if not settings.NAME.fullmatch(name):
            raise ZaykaError("Имя: до 30 букв, без особых знаков.")
        settings.change(cfg, "name", value=name)
    if gender in ("f", "m"):
        settings.change(cfg, "gender", value=gender)
    with con:
        restart(con)


MODEL = re.compile(r"[\w./:@\[\]+-]{1,100}", re.ASCII)
LINKS = {"claude": ("login", "api_key", "gateway"), "codex": ("login", "gateway")}
GATES = {"claude": ("GATEWAY_URL", "GATEWAY_TOKEN"), "codex": ("CODEX_GATEWAY_URL", "CODEX_GATEWAY_TOKEN")}


def given():
    return {k: v for k, v in config.secrets().items() if k not in ("TELEGRAM_BOT_TOKEN", "OWNER_ID")}


def model_name(text):
    if (text := str(text).strip()) and not MODEL.fullmatch(text):
        raise ZaykaError("Это не похоже на название модели.")
    return text


def moved(con, brain):
    """Прежний разговор остаётся у прежнего сервиса, новый получит последние сообщения. Ход, который идёт сейчас, старый разговор уже
    не вернёт: эпоха другая. А отметки, что в разговоре было чужое, переходят в новую: в последних сообщениях оно тоже есть."""
    with con:
        old, new = store.get(con, "epoch"), secrets.token_hex(8)
        store.put(con, "epoch", new)
        for k in ("seen_in", "web_in"):
            if store.get(con, k) == [old]:
                store.put(con, k, [new])
        store.put(con, f"session:{brain}", None)
        if brain == config.load()["brain"] and con.execute("SELECT 1 FROM inbox WHERE status='done' AND lane='main'").fetchone():
            store.put(con, "carry", {"new": None, "old": None})
        store.put(con, "trouble", None)
        restart(con)


@do(slow=True)
def think_with(con, brain=None, model=None, of=None):
    """Кем и чем думать, меняет только человек. Разговор не теряется: новый мозг получит последние сообщения.
    Модель чужого сервиса сначала пробуем: с опечаткой в названии она молчала бы на каждую просьбу."""
    cfg = config.load()
    if brain not in (None, *LINKS) or of not in (None, *LINKS):
        raise ZaykaError("Такого ИИ нет.")
    if model is not None:
        of, model = of or brain or cfg["brain"], model_name(model)
        mine = {**cfg["brains"][of], "model": model}
        if of == "codex" and mine["auth"] == "gateway" and not model:
            raise ZaykaError("У чужого сервиса обычной модели нет, выбери её сама.")
        if mine["auth"] != "login":
            brains.create(of, mine, given()).probe()
        settings.change(cfg, "brains", of, "model", value=model)
    if brain is not None and brain != cfg["brain"]:
        settings.change(cfg, "brain", value=brain)
        with con:
            if con.execute("SELECT 1 FROM inbox WHERE status='done' AND lane='main'").fetchone():
                store.put(con, f"session:{brain}", None)
                store.put(con, "carry", {"new": None, "old": None})
            store.put(con, "trouble", None)
    with con:
        restart(con)


@do(slow=True)
def models(con, brain):
    if brain not in LINKS:
        raise ZaykaError("Такого ИИ нет.")
    return brains.create(brain, config.load()["brains"][brain], given()).models()


@do()
def link(con, brain):
    """Нынешнее подключение, чтобы владелец видел его в окне. Сам ключ не отдаём: только то, что он сохранён."""
    if brain not in LINKS:
        raise ZaykaError("Такого ИИ нет.")
    mine, have = config.load()["brains"][brain], given()
    url, key = (have.get(k) or "" for k in GATES[brain])
    return {"kind": mine["auth"], "model": mine.get("model") or "", "url": url, "key": bool(url and key), "api": brain == "claude" and bool(have.get("ANTHROPIC_API_KEY"))}


def saved(brain, kind, url=""):
    """Сохранённый ключ. Ключ одного адреса другому не отдаём."""
    have = given()
    where, what = GATES[brain]
    same = kind == "api_key" or have.get(where) and links.clean(brain, have[where]) == url
    if not (key := same and have.get("ANTHROPIC_API_KEY" if kind == "api_key" else what)):
        raise ZaykaError("Впиши ключ.")
    return key


@do(slow=True)
def service_models(con, brain, url, key=""):
    """Что есть у сервиса, который ещё не подключён."""
    url = links.clean(brain, url)
    key = key_of(key) if key else saved(brain, "gateway", url)
    return links.listed(url + "/v1" * (brain == "claude"), key)


def key_of(text):
    if not re.fullmatch(r"[!-~]{8,300}", text := str(text).strip()):
        raise ZaykaError("Это не похоже на ключ.")
    return text


@do(slow=True)
def connect(con, brain, kind, key="", url="", model=""):
    """Ключ API или чужой сервис. Сначала настоящая проба, потом запись: не вышло, значит, работает прежнее."""
    if kind not in LINKS.get(brain, ())[1:]:
        raise ZaykaError("Так подключить нельзя.")
    url, model = links.clean(brain, url) if kind == "gateway" else "", model_name(model)
    key = key_of(key) if key else saved(brain, kind, url)
    new = {"ANTHROPIC_API_KEY": key} if kind == "api_key" else dict(zip(GATES[brain], (url, key)))
    if brain == "codex" and not model:
        raise ZaykaError("Выбери модель: обычной у чужого сервиса нет.")
    quick = config.DEFAULTS["brains"][brain]["think_model"]
    change = {"auth": kind, "model": model, "think_model": quick, "judge_model": ""}
    b = brains.create(brain, {**config.load()["brains"][brain], **change}, {**given(), **new})
    b.probe()
    if quick:           # быстрой модели у сервиса может не быть, тогда и короткие разборы делает основная
        try:
            b.probe(quick)
        except ZaykaError:
            change["think_model"] = ""
    config.set_secrets(**new)
    with config.editing() as cfg:
        cfg["brains"][brain].update(change)
    moved(con, brain)


def login_of(name, cfg):
    try:
        return {"state": "ok", "text": brains.create(name, cfg["brains"][name], given()).check()}
    except NotLoggedIn as e:
        return {"state": "login", "text": str(e)}
    except ZaykaError as e:
        return {"state": "none", "text": str(e)}


@do(slow=True)
def logins(con):
    """Вошёл ли владелец в Claude и Codex. Токены при этом не тратятся."""
    cfg, out = config.load(), {}
    threads = [threading.Thread(target=lambda n=n: out.__setitem__(n, login_of(n, cfg))) for n in ("claude", "codex")]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    return {n: out.get(n, {"state": "none", "text": "Не отвечает."}) for n in ("claude", "codex")}


@do(slow=True)
def login(con, brain):
    """Обычный вход самого Claude Code или Codex: он открывает браузер. Пароля мы не видим.
    Был ключ или чужой сервис: уходим от него, только когда вход удался."""
    if brain not in LINKS:
        raise ZaykaError("Такого ИИ нет.")
    cfg = config.load()
    was = cfg["brains"][brain]["auth"]
    if was != "login":
        cfg["brains"][brain] = {**cfg["brains"][brain], "auth": "login", "model": "", "think_model": config.DEFAULTS["brains"][brain]["think_model"], "judge_model": ""}
    got = login_of(brain, cfg)
    if got["state"] == "login":
        b = brains.create(brain, cfg["brains"][brain], given())
        argv = [b.exe(), "auth", "login"] if brain == "claude" else [b.exe(), "login"]
        try:
            subprocess.run(argv, env=b.env() if brain == "claude" else None, stdin=subprocess.DEVNULL, capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            raise ZaykaError("Вход не закончен. Попробуй ещё раз.") from None
        got = login_of(brain, cfg)
    if got["state"] == "ok":
        if was != "login":
            with config.editing() as now:
                now["brains"][brain].update({k: cfg["brains"][brain][k] for k in ("auth", "model", "think_model", "judge_model")})
            moved(con, brain)
        with con:
            store.put(con, "trouble", None)
            restart(con)
    return got


@do(slow=True)
def put_brain(con, brain):
    """Поставить Claude Code или Codex, если их нет. Вход отдельно: он откроет браузер."""
    if brain not in LINKS:
        raise ZaykaError("Такого ИИ нет.")
    cfg = config.load()
    try:
        brains.create(brain, cfg["brains"][brain], given()).exe()
    except ZaykaError:
        tools.put(brain)
    return login_of(brain, cfg)


# ---------- голосовые ----------

hearing = threading.Lock()


@do()
def speech(con):
    """Понимает ли голосовые в Telegram. size: сколько мегабайт осталось скачать."""
    lack = speech_files.lacking()
    return {"on": config.load()["voice"]["enabled"] and not voice.missing(), "size": round(sum(speech_files.MODELS[n][1] for n in lack) / 1e6), "busy": hearing.locked()}


@do(slow=True)
def put_speech(con):
    if not hearing.acquire(blocking=False):
        raise ZaykaError("Уже скачиваю.")
    try:
        lack = speech_files.lacking()
        size, done, said = sum(speech_files.MODELS[n][1] for n in lack), 0, -1

        def show(n):
            nonlocal said
            if (now := (done + n) * 100 // size) != said:
                said = now
                tell({"event": "speech", "percent": now})
        for name in lack:
            speech_files.download(name, show)
            done += speech_files.MODELS[name][1]
    finally:
        hearing.release()
    if left := voice.missing():
        raise ZaykaError(f"Не хватает программы {', '.join(left)}. Обнови приложение Зайки.")
    if not config.load()["voice"]["enabled"]:
        with config.editing() as cfg:
            cfg["voice"]["enabled"] = True
        with con:
            restart(con)


# ---------- бот и служба ----------

@do(slow=True)
def bot(con, token):
    """Подключить бота. Владельца узнаём по коду, который он сам пришлёт, а потом подтвердит в окне."""
    token = str(token).strip()
    if not re.fullmatch(r"\d{5,}:[\w-]{30,}", token, re.ASCII):
        raise ZaykaError("Это не похоже на ключ бота. Скопируй его из ответа BotFather целиком.")
    tg = setup.Telegram(token, 0)
    while not answers.empty():
        answers.get()
    mine = asking[0] = object()         # нажали «Назад» или вставили другой ключ: прежнее ожидание больше ничего не решает

    def agree(who):
        if asking[0] is not mine:
            return False
        tell({"event": "pair", "who": who})
        try:
            return answers.get(timeout=setup.PAIR_TIME) and asking[0] is mine
        except queue.Empty:
            return False
    try:
        username = tg.call("getMe")["username"]
        sec = config.secrets()
        if sec.get("OWNER_ID") and setup.bot_id(sec.get("TELEGRAM_BOT_TOKEN", "")) == setup.bot_id(token):     # тот же бот, владелец прежний
            config.set_secrets(TELEGRAM_BOT_TOKEN=token)
        else:
            setup.adopt(token, *setup.pair(tg, username, lambda name, code: tell({"event": "pair", "bot": name, "code": code}), agree, lambda: asking[0] is mine))
    except setup.ApiError as e:
        raise ZaykaError({401: "Telegram не принял ключ. Возьми новый у BotFather.", 404: "Telegram не принял ключ. Возьми новый у BotFather.",
                          409: "Этого бота уже слушает другая программа."}.get(e.code, "Telegram не ответил. Проверь интернет и повтори.")) from None
    with con:
        store.put(con, "bot", username)
    return {"bot": username}


@do()
def pair_answer(con, yes):
    answers.put(bool(yes))


@do()
def pair_stop(con):
    asking[0] = None
    answers.put(False)


@do(slow=True)
def serve(con, act):
    """start | stop | restart. Служба из Терминала остаётся его службой: приложение только включает и выключает её."""
    if act not in ("start", "stop", "restart"):
        raise ZaykaError("Так со службой нельзя.")
    if act != "stop" and not service.plist().exists():
        act = "install"
    if service.main([act]):
        raise ZaykaError("Не запустилась. Посмотри «Проверку» в настройках.")


SOURCE = "https://github.com/lupikovoleg/zayka"
HERE = Path(__file__).resolve().parents[1]


def own_python():
    """Python из приложения кладём рядом с кодом: само приложение могут перенести или удалить, а служба должна жить."""
    exe = Path(sys.executable).resolve()
    if ".app/Contents/" not in str(exe):
        return sys.executable
    root = exe.parents[1]
    to = paths.prefix() / "runtime" / f"python-{sys.version.split()[0]}"
    if not to.exists():
        to.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=to.parent, prefix=".new-"))
        try:
            shutil.copytree(root, tmp / "p", symlinks=True)
            os.replace(tmp / "p", to)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return str(to / "bin/python3")


@do(slow=True)
def settle(con):
    """Поставить код из приложения. Стоит своя версия новее или из Терминала: не трогаем, та обновляется сама."""
    mark, now = paths.prefix() / "from-app", paths.installed()
    fresh = paths.version(HERE)
    if now and (not mark.exists() or now == HERE or install_update.key(paths.version(now)) >= install_update.key(fresh)):
        return {"done": False}
    python = own_python()
    env = {**os.environ, "ZAYKA_PYTHON": python, "ZAYKA_REPO": SOURCE, "ZAYKA_PREFIX": str(paths.prefix())}
    if now:         # с копией базы и возвратом, если новая не поднимется
        new = paths.prefix() / "versions" / fresh
        if not new.exists():
            shutil.copytree(HERE, new, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        (paths.prefix() / "python").write_text(python + "\n")
        try:
            install_update.switch(now, new)
        except install_update.Failed as e:
            raise ZaykaError(str(e)) from None
        return {"done": True}
    got = subprocess.run(["/bin/bash", str(HERE / "install.sh")], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    if got.returncode:
        raise ZaykaError("Не получилось поставить программу. Проверь, что на диске есть место.")
    mark.touch()
    return {"done": True}


@do(slow=True)
def remove(con):
    """Убрать Зайку с этого Mac. Память и дела остаются в папке настроек, ключи и входы стираем."""
    if service.main(["uninstall"]):
        raise ZaykaError("Не получилось остановить. Попробуй ещё раз.")
    for name in ("secrets.json", "inbox/telegram.json", "inbox/personal.session", "inbox/mail.json"):
        (config.home() / name).unlink(missing_ok=True)
    return {"left": str(config.home())}


@do(slow=True)
def check(con):
    out = []
    for title, ok, text in doctor.rows():
        out.append({"part": title, "state": "ok" if ok else "note" if ok is None else "bad", "text": text})
        if m := re.search(r"бот @(\w+) отвечает", text):
            with con:
                store.put(con, "bot", m[1])
    return out


@do()
def update(con, version):
    if version != news.waiting(con):
        raise ZaykaError("Такого обновления нет.")
    news.launch(version)


@do(slow=True)
def versions(con, app="", look=False):
    """Приложение идёт следом за ядром: служба скачивает его сама (install/mac.py), а заменяет себя оно само."""
    said = news.look(con) if look else []
    root, new = news.running(), news.waiting(con)
    if look:
        with con:
            store.put(con, "app:out", news.package(said))
    pack = store.get(con, "app:out") or {}
    if install_update.key(pack.get("version", "")) <= install_update.key(app):
        pack = {}
    elif root:
        pack = {**pack, "how": "after" if mac.newer(pack["version"], paths.version(root)) else "soon"}
    return {"core": paths.version(paths.installed()) if paths.installed() else "", "own": bool(root), "new": new, "auto": service.plist(service.UPDATER).exists(),
            "notes": news.about(said, new) if new else "", "app": pack, "looked": store.get(con, "news:looked", 0)}


@do(slow=True)
def auto_update(con, on):
    try:
        install_update.auto(on is True)
    except install_update.Failed as e:
        raise ZaykaError(f"Не включено: {e}.") from None


# ---------- разговор с окном ----------

out, gate = None, threading.Lock()


def tell(what):
    line = json.dumps(what, ensure_ascii=False)
    with gate:
        try:
            out.write(line + "\n")
            out.flush()
        except (OSError, ValueError):       # окно закрыли, говорить больше не с кем
            os._exit(0)


def obey(con, call):
    """Ответ на одну просьбу. Незнакомый сбой называем только по типу: в тексте могло оказаться что угодно."""
    num = call.get("id") if isinstance(call, dict) else None
    try:
        f = DO.get(call["do"])
        if not f:
            raise ZaykaError("Приложение новее Зайки: обнови её.")
        return {"id": num, "ok": f(con, **(call.get("with") or {}))}
    except (ZaykaError, SystemExit) as e:
        return {"id": num, "error": str(e) or "Не получилось."}
    except Exception as e:
        return {"id": num, "error": f"Что-то сломалось ({type(e).__name__})."}
    finally:
        if con.in_transaction:
            con.rollback()


def alone(call):
    con = store.connect()
    try:
        tell(obey(con, call))
    finally:
        con.close()


def marks():
    """Что поменялось бы, если поправить настройки или память."""
    seen = []
    for p in (config.home() / "config.json", config.home() / "lock", paths.prefix() / "update.json", memory.folder(), *memory.folder().glob("*.md")):
        with contextlib.suppress(OSError):
            seen.append((str(p), p.stat().st_mtime_ns))
    return seen


def watch():
    con, before, mine = store.connect(), None, news.running()
    while True:
        with contextlib.suppress(Exception):
            if mine and news.running() != mine and (install_update.progress() or {}).get("step") in (None, "done", "failed", "ask"):
                os._exit(0)     # Зайка обновилась, а мы ещё на прежнем коде: приложение поднимет нас заново
            now = (con.execute("PRAGMA data_version").fetchone()[0], marks(), paths.locked(config.home() / "lock"), (install_update.progress() or {}).get("step"))
            if before and now != before:
                tell({"event": "changed"})
            before = now
        time.sleep(WATCH)


def main(argv):
    global out
    if argv:
        sys.exit("Эту команду вызывает приложение, людям она не нужна.")
    if service.inside():
        sys.exit("Из самой Зайки это не работает.")
    # Дальше печатать в stdout может только tell: чужая строка сломала бы разговор с окном.
    out, sys.stdout = sys.stdout, sys.stderr
    con = store.connect()
    tell({"event": "hello", "version": paths.version(paths.installed()) if paths.installed() else "", "can": sorted(DO)})
    threading.Thread(target=watch, daemon=True).start()
    for line in sys.stdin:
        try:
            call = json.loads(line)
        except ValueError:
            continue
        if isinstance(call, dict) and call.get("do") in SLOW:
            threading.Thread(target=alone, args=(call,), daemon=True).start()
        else:
            tell(obey(con, call))

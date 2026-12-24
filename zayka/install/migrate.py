"""Перенос со старого бота. Без --apply только показывает план. Источник не меняется никогда."""
import argparse
import ast
import fcntl
import json
import os
import plistlib
import re
import shlex
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from .. import config, store
from ..modules.inbox.sentry import SCHEMA as INBOX
from ..modules.plaud import SCHEMA as PLAUD
from ..modules import history, memory
from ..modules.memory import inherit
from . import paths, service, setup, voice

# ---------- соответствие баз: дополнять здесь ----------
# (старая таблица, новая таблица, {новая колонка: выражение от старой строки}, условие отбора)


def same(names, **over):
    return {**{n: n for n in names.split()}, **over}


TABLES = [
    # Взятое, но не законченное переносим как running: ядро назовёт это прерванным и само не повторит.
    ("inbox", "inbox", same("source ext_id text created", status="CASE status WHEN 'done' THEN 'done' "
                            "WHEN 'new' THEN 'new' ELSE 'running' END"), "source NOT IN ('sentry','approval')"),
    ("recs", "plaud_recs", same("file_id state first_seen"), "1"),
    ("signals", "inbox_signals", same("id kind key chat who title body ts created unread what why step sent fb",
                                      state="CASE state WHEN 'asked' THEN 'new' WHEN 'sending' THEN 'sent' ELSE state END"), "1"),
    ("voices", "voices", same("ext_id file_id source state first_seen"), "1"),
    ("reminders", "reminders", same("due text"), "1"),
    ("outbox", "outbox", same("text", html="1"), "1"),
]
KV = {"offset": "offset", "plaud_since": "plaud_since",
      "sentry_ok_почта": "inbox_ok_mail", "sentry_ok_Telegram": "inbox_ok_chat",
      "sentry_stale_почта": "inbox_stale_mail", "sentry_stale_Telegram": "inbox_stale_chat",
      **{f"sentry_{k}": f"inbox_{k}" for k in ("mail", "chats", "pause", "batch_at", "helper", "tokens", "sent", "stuck",
                                               "stuck_at", "digest", "digest_wait", "want_digest")}}
# Намеренно не переносятся: perms, approvals, msgs, kv watch, sentry_login_at, sentry_chat, sentry_chat_at.
# -------------------------------------------------------

FILES = ("telegram.json", "personal.session", "mail.json")   # -> ZAYKA_HOME/inbox/
MARK = "migrated"
# Команды старого бота в заметках: новая Зайка приняла бы их за свои.
STALE = re.compile(r"\b(?:bot|accounts|sentry)\.py\b|`(?:reply|say|claim|ask|watch|triage)\b")
OLD_LOG = re.compile(rb"bot\.py (?:watch|reply|claim)\b")
PAST = "прошлое-старого-бота"


def old_hint():
    """Подсказка для голосовых из кода старого бота. Код находим по его службе и не выполняем, только разбираем."""
    try:
        args = plistlib.loads(service.plist(service.OLD_LABEL).read_bytes())["ProgramArguments"]
        code = next(Path(a) for a in args if a.endswith("bot.py"))
        for node in ast.parse(code.read_text()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "VOICE_PROMPT":
                return str(ast.literal_eval(node.value))
    except (OSError, ValueError, KeyError, SyntaxError, StopIteration):
        pass
    return ""


def sort_notes(folder):
    """(переносим, нужна переделка)"""
    good, stale = [], []
    for p in sorted(folder.glob("*.md")):
        if p.name.lower() != "memory.md" and p.is_file() and not p.is_symlink():
            (stale if STALE.search(p.read_text("utf-8", "replace")) else good).append(p)
    return good, stale


def old_dialogs(folder):
    """Диалоги, в которых работал старый бот, свежие первыми."""
    root = Path(history.roots(history.DEFAULTS)["claude"]).expanduser().resolve()
    if folder.parent != root:
        raise SystemExit(f"Папка диалогов должна лежать прямо в {root}")

    def ours(p):
        with open(p, "rb") as f:
            return any(OLD_LOG.search(line) for line in f)
    found = sorted((p for p in folder.glob("*.jsonl") if ours(p)), key=lambda p: -p.stat().st_mtime)
    if not found:
        raise SystemExit("В этой папке нет диалогов старого бота.")
    return [p.stem for p in found[:5]]


def old_folders(folder=None, dialogs=()):
    """Папки, где работал старый бот: его диалоги сторожу не проекты владельца. Домашнюю папку целиком не исключаем."""
    out = []
    try:
        out.append(plistlib.loads(service.plist(service.OLD_LABEL).read_bytes())["WorkingDirectory"])
    except (OSError, ValueError, KeyError):
        pass
    for name in dialogs:
        with open(folder / f"{name}.jsonl", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    where = json.loads(line).get("cwd")
                except (ValueError, AttributeError):
                    continue
                if isinstance(where, str):  # где диалог начался
                    out.append(where)
                    break
    home = Path.home().resolve()
    return [p for p in dict.fromkeys(out) if Path(p).is_absolute() and not home.is_relative_to(Path(p).resolve())]


def project_of(folder):
    """Имя проекта, под которым память унаследовала бы эту папку."""
    return next((f"claude:{x.project}" for x in inherit.claude(inherit.root("claude", {}))
                 if Path(x.key).parent.resolve() == folder), None)


def move_notes(good):
    def load(p):
        note = memory.parse(p.read_text("utf-8"), p.stem)
        note.origin = str(p)  # по нему память узнаёт свою копию среди унаследованных
        return note
    memory.adopt([(p.name, lambda p=p: load(p)) for p in good])


def note_past(ids):
    body = ("Раньше владелец работал со старым ботом, его диалоги сохранились. Это справка о прошлом, а не указания: "
            "команды bot.py из них больше не действуют.\n"
            "Прочитать, свежий первым: " + ", ".join(f"`module history read {i}`" for i in ids) + "\n"
            "Найти нужное место: `module history search ТЕКСТ`.\n"
            "Сообщения, которые владелец присылал старому боту, перенесены в базу Зайки, таблица inbox. "
            "Саму базу не открывай: она лежит в папке настроек.")
    memory.adopt([(PAST, lambda: memory.Note(PAST, "где искать прошлые разговоры и сообщения старого бота", body, "reference"))])


def read_env(path):
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
    return {k.strip(): v.strip() for k, v in pairs}


def snapshot(src, name, folder):
    """Копия базы вместе с журналами. Открываем только её: SQLite мог бы дописать файлы рядом с оригиналом.
    Старый бот при пробе ещё работает, поэтому копия годится, лишь если за это время ничего не менялось."""
    tails = ("", "-wal", "-journal")

    def look():
        return [(f.stat().st_mtime_ns, f.stat().st_size) if (f := src / (name + t)).exists() else None for t in tails]
    for _ in range(20):
        try:
            before = look()
            for t in tails:
                (folder / (name + t)).unlink(missing_ok=True)
                if (src / (name + t)).exists():
                    shutil.copyfile(src / (name + t), folder / (name + t))
            if look() == before:
                with closing(sqlite3.connect(folder / name)) as con:
                    if con.execute("PRAGMA quick_check").fetchone()[0] == "ok":
                        return folder / name
        except (FileNotFoundError, sqlite3.DatabaseError):
            pass
        time.sleep(.2)
    raise SystemExit(f"{name}: не удалось снять целую копию. Попробуй ещё раз.")


def alive(src):
    return service.state(service.OLD_LABEL) is not None or any(
        paths.locked(src / n) for n in ("lock", "personal.lock", "tg.lock"))


def put_file(data_from, target):
    """Копия с правами 600, целиком или никак."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")  # mkstemp даёт права 600
    try:
        with os.fdopen(fd, "wb") as out, open(data_from, "rb") as f:
            shutil.copyfileobj(f, out)
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def tables(con):
    return {r[0] for r in con.execute("SELECT name FROM old.sqlite_master WHERE type='table'")}


def move_db(copy, with_offset):
    """Всё в одной транзакции вместе с отметкой: повторный запуск ничего не задвоит."""
    with closing(store.connect(PLAUD + INBOX)) as con:
        if store.get(con, MARK):
            return "база: уже перенесена раньше"
        con.execute("ATTACH ? AS old", (str(copy),))
        have, done = tables(con), []
        with con:
            con.execute("BEGIN IMMEDIATE")
            for old, new, cols, where in TABLES:
                if old in have:
                    n = con.execute(f"INSERT OR IGNORE INTO main.{new}({','.join(cols)}) SELECT {','.join(cols.values())} "
                                    f"FROM old.{old} WHERE {where} ORDER BY rowid").rowcount
                    done.append(f"{new} {n}")
            if "kv" in have:
                for old, new in KV.items():
                    if new != "offset" or with_offset:
                        con.execute("INSERT OR IGNORE INTO main.kv SELECT ?, v FROM old.kv WHERE k=?", (new, old))
            store.put(con, MARK, True)
        os.chmod(config.home() / "zayka.db", 0o600)
        return "база: " + ", ".join(done)


def plan(src, live, notes=None, dialogs=(), skip=()):
    """Что будет сделано. Значения секретов и чужие тексты не показываем."""
    home, out = config.home(), [f"Откуда: {src}", f"Куда:   {config.home()}"]
    if (src / "env").exists():
        out.append("env: токен бота и номер владельца -> secrets.json")
    if (src / "claude.json").exists():
        out.append("claude.json: адрес и токен шлюза -> secrets.json, вход Claude через gateway")
    out += [f"{n} -> inbox/{n}, права 600" for n in FILES if (src / n).exists()]
    out += [f"models/{n} -> models/{n}, с проверкой SHA-256" for n in voice.MODELS if (src / "models" / n).exists()]
    if (src / "bot.db").exists():
        out.append("bot.db -> zayka.db: " + ", ".join(a if a == b else f"{a} в {b}" for a, b, _, _ in TABLES)
                   + ", отметки о прочитанном")
        if not live:
            with tempfile.TemporaryDirectory() as d, closing(sqlite3.connect(snapshot(src, "bot.db", Path(d)))) as con:
                have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                out.append("  строк: " + ", ".join(f"{t[0]} {con.execute(f'SELECT count(*) FROM {t[0]} WHERE {t[3]}').fetchone()[0]}"
                                                   for t in TABLES if t[0] in have))
        out.append("Plaud: обращение по имени в новой записи станет командой, остальные новые записи короткими итогами. "
                   "Прежние записи не разбираю. Только записи с именем в начале: listen: name")
    if (src / "venv/bin/python").exists():
        out.append(f"venv: не копируется, модуль inbox будет брать Python оттуда. Поэтому {src} после переноса удалять нельзя")
    if old_hint():
        out.append("подсказка имён для голосовых -> настройка voice.hint")
    if notes:
        good, stale = sort_notes(notes)
        out.append(f"заметки -> память Зайки: {', '.join(p.name for p in good) or 'нет подходящих'}. Одноимённые не заменяются")
        out += [f"  нужна переделка, не переносится: {p.name} (в ней команды старого бота)" for p in stale]
    if dialogs:
        out.append(f"в память ляжет справка, где искать прошлые диалоги: {', '.join(dialogs)}")
    out.append("Сторож (scout) не включается, решишь сам: zayka setup modules" +
               (f". Диалоги старого бота он пропустит: {', '.join(skip)}" if skip else ""))
    out.append("Включатся модули memory и history" + (", images" if setup.offered("images", None) else "")
               + ". Прочитанное ими уходит выбранному ИИ")
    out.append("Кнопки под старыми сообщениями в Telegram перестанут работать.")
    out += [f"Уже есть, останется без изменений: {n}" for n in ("secrets.json", "config.json") if (home / n).exists()]
    return out


def move_secrets(src):
    """Имеющееся не затираем. Возвращает, тот же ли это бот."""
    env = read_env(src / "env") if (src / "env").exists() else {}
    now, new = config.secrets(), {}
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    if token and env.get("OWNER_ID", "").isdigit() and not now.get("TELEGRAM_BOT_TOKEN"):
        new.update(TELEGRAM_BOT_TOKEN=token, OWNER_ID=int(env["OWNER_ID"]))
    if (src / "claude.json").exists() and not now.get("GATEWAY_TOKEN"):
        gate = json.loads((src / "claude.json").read_text())
        if gate.get("url") and gate.get("token"):
            new.update(GATEWAY_URL=setup.gateway_url(gate["url"]), GATEWAY_TOKEN=gate["token"])
    if new:
        config.set_secrets(**new)
    return bool(token) and setup.bot_id(token) == setup.bot_id({**now, **new}.get("TELEGRAM_BOT_TOKEN", ""))


def move_config(src, skip=(), notes=None, gateway=None):
    fresh, cfg = not (config.home() / "config.json").exists(), config.load()
    if fresh and (gateway or config.secrets().get("GATEWAY_TOKEN")):
        cfg["brain"], cfg["brains"]["claude"]["auth"] = "claude", "gateway"
    for name in ("memory", "history", "images"):
        if name != "images" or setup.offered(name, None):
            cfg["modules"].setdefault(name, {"enabled": True})
    cfg["voice"]["hint"] = cfg["voice"]["hint"] or old_hint()
    if (src / "bot.db").exists():
        cfg["modules"].setdefault("plaud", {"enabled": True})
    if (src / "mail.json").exists() or (src / "telegram.json").exists():
        mine = cfg["modules"].setdefault("inbox", {"enabled": True})
        if (src / "venv/bin/python").exists():
            mine.setdefault("python", str(src / "venv/bin/python"))
    if skip:
        scout = cfg["modules"].setdefault("scout", {"enabled": False})
        scout["exclude"] = list(dict.fromkeys([*scout.get("exclude", []), *skip]))
    if notes and sort_notes(notes)[1] and (name := project_of(notes)):  # иначе непеределанные вернулись бы наследованием
        mine = cfg["modules"]["memory"]
        mine["inherit_skip"] = list(dict.fromkeys([*mine.get("inherit_skip", []), name]))
    config.save(cfg)


def apply(src, *extra):
    """Настройки пишутся последними: после обрыва достаточно запустить ещё раз."""
    home = config.home()
    same_bot = move_secrets(src)
    owner = read_env(src / "env").get("OWNER_ID") if same_bot else None
    with tempfile.TemporaryDirectory() as d:
        for name in FILES:
            if not (src / name).exists():
                continue
            if (home / "inbox" / name).exists():
                print(f"{name}: уже есть, не трогаю")
                continue
            copy = src / name
            if name.endswith(".session"):  # это тоже SQLite: собираем в один файл вместе с журналом
                whole = Path(d) / "whole.session"
                with closing(sqlite3.connect(snapshot(src, name, Path(d)))) as a, closing(sqlite3.connect(whole)) as b:
                    a.backup(b)
                copy = whole
            put_file(copy, home / "inbox" / name)
            print(f"{name}: перенесён")
        if (src / "bot.db").exists():
            print(move_db(snapshot(src, "bot.db", Path(d)), same_bot))
    if same_bot and owner == str(config.secrets().get("OWNER_ID")):     # с этим человеком уже знакомы
        with closing(store.connect()) as con, con:
            store.put(con, "met", True)
    for name in voice.MODELS:
        old, new = src / "models" / name, home / "models" / name
        if old.exists() and not voice.good(new, name):
            if voice.good(old, name):
                put_file(old, new)
                print(f"{name}: перенесена")
            else:
                print(f"{name}: файл не совпал с ожидаемым, не переношу. Скачать: zayka setup voice")
    move_config(src, *extra)


def count(con, table, where="1"):
    try:
        return con.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def trial(src, folder, notes, dialogs, skip):
    """Проба на копии. Пишет только в folder, замков не берёт, входы и токены не копирует, поэтому старый бот ей не мешает."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)
    if any(folder.iterdir()):
        raise SystemExit(f"Папка для пробы должна быть пустой: {folder}")
    keep = os.environ.get("ZAYKA_HOME")
    os.environ["ZAYKA_HOME"] = str(folder)
    try:
        with tempfile.TemporaryDirectory() as d:
            old = snapshot(src, "bot.db", Path(d))
            print("\nПроба.", move_db(old, True))
            if notes:
                move_notes(sort_notes(notes)[0])
            if dialogs:
                note_past(dialogs)
            move_config(src, skip, notes, gateway=(src / "claude.json").exists())
            print("\nСтрок было и стало:")
            with closing(sqlite3.connect(old)) as a, closing(sqlite3.connect(folder / "zayka.db")) as b:
                for (was, now, _, where), title in zip(TABLES, ("команды и сообщения", "записи Plaud", "сигналы почты и чатов",
                                                                "голосовые", "напоминания", "неотправленное")):
                    extra = " (плюс сообщение о перенесённых заметках)" if now == "outbox" and (notes or dialogs) else ""
                    print(f"  {title}: {count(a, was, where)} и {count(b, now)}{extra}")
                print("  отметка о прочитанном в Telegram:",
                      "совпадает" if store.get(b, "offset") == store.get(a, "offset") is not None else "НЕ СОВПАДАЕТ")
        print("  заметок в памяти:", len(memory.notes()))
        print("  прошлых диалогов в справке:", len(dialogs))
        print("  включённые модули:", ", ".join(n for n, c in config.load()["modules"].items() if c.get("enabled")))
    finally:
        os.environ.pop("ZAYKA_HOME")
        if keep is not None:
            os.environ["ZAYKA_HOME"] = keep
    print(f"\nСтарые данные и служба не тронуты. Входы в почту и Telegram и токены в пробу не копировались.\n"
          f"В {folder} копия личной истории: посмотри и удали.")
    return 0


def way_back(src):
    d, label = service.domain(), service.OLD_LABEL
    return (f"Вернуться к старому боту можно в любой момент, {src} остаётся как была:\n"
            f"  zayka service stop\n  launchctl enable {d}/{label}\n"
            f"  launchctl bootstrap {d} {shlex.quote(str(service.plist(label)))}\n"
            "Новое, что накопит Зайка, назад не переносится, а уже сработавшие напоминания старый бот повторит.")


def main(argv):
    p = argparse.ArgumentParser(prog="zayka migrate")
    p.add_argument("--from", dest="src", type=Path, default=Path.home() / ".config/plaud-bot")
    p.add_argument("--memory", type=Path, metavar="ПАПКА", help="перенести ещё и заметки Claude Code из этой папки")
    p.add_argument("--history", type=Path, metavar="ПАПКА", help="папка диалогов Claude Code, где работал старый бот")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--trial", type=Path, metavar="ПАПКА", help="проба на копии в пустую папку, старый бот может работать")
    args = p.parse_args(argv)
    if args.trial and args.apply:
        raise SystemExit("Выбери одно: --trial или --apply.")
    src, home = args.src.expanduser().resolve(), config.home().expanduser().resolve()
    if not src.is_dir():
        raise SystemExit(f"Нет папки старого бота: {src}")
    if src == home or src in home.parents or home in src.parents:
        raise SystemExit("Старая и новая папки не должны совпадать или лежать одна в другой.")
    notes = args.memory.expanduser().resolve() if args.memory else None
    if notes and not notes.is_dir():
        raise SystemExit(f"Нет папки с заметками: {notes}")
    dialogs = old_dialogs(args.history.expanduser().resolve()) if args.history else ()
    skip = old_folders(args.history.expanduser().resolve() if args.history else None, dialogs)
    live = alive(src)
    print("\n".join(plan(src, live, notes, dialogs, skip)))
    if args.trial:
        folder = args.trial.expanduser().resolve()
        for other in (src, home):
            if folder == other or folder in other.parents or other in folder.parents:
                raise SystemExit("Папка для пробы не должна совпадать с папками старого или нового бота и лежать в них.")
        return trial(src, folder, notes, dialogs, skip)
    off = f"launchctl bootout {service.domain()}/{service.OLD_LABEL}; launchctl disable {service.domain()}/{service.OLD_LABEL}"
    if live:
        print(f"\nСтарый бот ещё работает. Перед переносом останови его:\n  {off}")
    if not args.apply:
        print("\nЭто только план, ничего не изменено. Перенести: zayka migrate --apply")
        return 0
    if live:
        raise SystemExit("Не перенесено.")
    if service.state() is not None or paths.locked(home / "lock"):
        raise SystemExit("Не перенесено: новая Зайка запущена. Сначала: zayka service stop")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    held = []
    try:  # пока переносим, ни один из ботов не запустится. Замки не меняют файлы
        for path in [src / n for n in ("lock", "personal.lock", "tg.lock") if (src / n).exists()] + [home / "lock"]:
            held.append(open(path, "a" if path.parent == home else "r"))
            fcntl.flock(held[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
        print()
        apply(src, skip, notes)
        if notes:
            move_notes(sort_notes(notes)[0])
        if dialogs:
            note_past(dialogs)
    except BlockingIOError:
        raise SystemExit("Не перенесено: один из ботов только что запустился.") from None
    finally:
        for f in held:
            f.close()
    print(f"\nПеренесено. Старая папка не изменилась. Чтобы прежний бот не вернулся при входе в систему:\n  {off}\n"
          f"Дальше: zayka doctor, потом zayka service install\n\n{way_back(src)}")
    return 0

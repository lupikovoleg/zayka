"""Подключение почты и Telegram в терминале и проверка состояния. Секреты вводит человек."""
import getpass
import hashlib
import imaplib
import json
import re
import ssl
import subprocess
import sys
import time
from pathlib import Path

from ... import config, store
from ...install import paths
from . import accounts, providers
from .sentry import CLI, CONF, PLACE, SCHEMA, ScanError, accounts_cmd, accounts_env, mail_key, mailboxes, tg_python, watch_add

TELETHON = "telethon==1.46.0"  # с этой версией проверен белый список запросов


def yes(question):
    return input(f"{question} [д/Н]: ").strip().lower() in ("д", "да", "y", "yes")


def forget(key):
    """Новый вход: старые письма и чаты не разбираем, начинаем с чистой точки отсчёта."""
    con = store.connect(SCHEMA)
    with con:
        con.execute("DELETE FROM kv WHERE k=?", (key,))
    con.close()


def menu():
    """Возвращает (ключ готовых настроек или None, сервер, порт)."""
    keys = list(providers.PROVIDERS)
    print("Где эта почта?")
    for i, k in enumerate(keys, 1):
        print(f"  {i}. {providers.PROVIDERS[k]['title']}")
    print(f"  {len(keys) + 1}. Другой сервер IMAP (Outlook и Hotmail по паролю не пускают)")
    n = input("Номер: ").strip()
    if not n.isdecimal() or not 1 <= int(n) <= len(keys) + 1:
        raise SystemExit("Нет такого варианта. Ничего не сохранено.")
    if int(n) <= len(keys):
        return keys[int(n) - 1], providers.PROVIDERS[keys[int(n) - 1]]["host"], 993
    host, port = input("Адрес сервера IMAP: ").strip().lower(), input("Порт [993]: ").strip() or "993"
    if not re.fullmatch(r"[a-z0-9.-]+", host) or not port.isdecimal() or not 0 < int(port) < 65536:
        raise SystemExit("Адрес или порт не похожи на настоящие. Ничего не сохранено.")
    return None, host, int(port)


def choose(email):
    """Пароль уйдёт на этот сервер, поэтому без согласия человека дальше не идём."""
    known = providers.guess(email)
    found = (known, providers.PROVIDERS[known]["host"], 993) if known else menu()
    while True:
        provider, host, port = found
        about = providers.PROVIDERS.get(provider, {})
        spare = f", а если он не ответит, на запасной {about['spare']}" if about.get("spare") else ""
        answer = input(f"{about.get('title', 'Другой сервер')}: пароль уйдёт на сервер {host}:{port}{spare}. "
                       "Верно? [Enter: да, н: выбрать другой] ").strip().lower()
        if answer in ("", "д", "да", "y", "yes"):
            return found
        found = menu()


def setup_mail(home):
    email = input("Адрес почты: ").strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        raise SystemExit("Это не похоже на адрес почты. Ничего не сохранено.")
    provider, host, port = choose(email)
    if provider:
        print(providers.PROVIDERS[provider]["help"] + "\nОбычный пароль от почты не подойдёт.")
    password = getpass.getpass("Пароль приложения (ввод не виден): ")
    password = re.sub(r"\s", "", password) if provider else password.strip()  # готовые пароли показывают с пробелами
    if not password or not password.isascii():
        raise SystemExit("Это не похоже на пароль приложения. Ничего не сохранено.")
    connect_mail(home, email, password, provider, host, port)
    print("Почта подключена." + (f" Теперь ящиков: {n}." if (n := len(mailboxes(home))) > 1 else ""))


def save_boxes(home, boxes):
    accounts.save_private(home / "inbox" / CONF["mail"], {**boxes[0], **({"more": boxes[1:]} if boxes[1:] else {})})


def drop_mail(home, email):
    """Забыть ящик: вход, место, докуда дочитали, и ещё не разобранные письма из него."""
    boxes = mailboxes(home)
    n = next((i for i, b in enumerate(boxes) if b.get("email") == email), None)
    if n is None:
        raise SystemExit("Такого ящика нет.")
    gone, left = boxes[n], boxes[:n] + boxes[n + 1:]
    con = store.connect(SCHEMA)
    with con:
        valid = (store.get(con, mail_key(n, gone)) or {}).get("valid") or ""
        con.execute("UPDATE inbox_signals SET state='closed', body='' WHERE kind='mail' AND state IN ('new','now','over','digest') AND substr(key,1,?)=?",
                    (len(valid) + 6, f"mail:{valid}:"))
        store.put(con, mail_key(n, gone), None)
        if n == 0 and left:         # следующий ящик становится первым и помнит, докуда его дочитали
            store.put(con, "inbox_mail", store.get(con, mail_key(1, left[0])) or {})
            store.put(con, mail_key(1, left[0]), None)
        con.execute("DELETE FROM kv WHERE k LIKE 'inbox_mail%' AND v='null'")
    con.close()
    if left:
        save_boxes(home, left)
    else:
        (home / "inbox" / CONF["mail"]).unlink(missing_ok=True)


def connect_mail(home, email, password, provider, host, port):
    """Сначала настоящий вход, потом запись. Тот же адрес обновляем, новый становится ещё одним ящиком."""
    conf = {"email": email, "port": port, "password": password}
    spare = providers.PROVIDERS[provider].get("spare") if provider else None
    tries = [(h, n) for h in filter(None, (host, spare)) for n in providers.logins(provider, email)]
    refused = None
    for host, login in tries:
        if refused not in (None, host):  # пароль отвергнут: запасной адрес не поможет
            continue
        try:
            box = accounts.mail_connect({**conf, "host": host, "login": login})
            try:
                accounts.open_inbox(box)
            finally:
                box.logout()
            break
        except accounts.LoginRefused:
            refused = host
        except ssl.SSLCertVerificationError:
            raise SystemExit("Сертификат почтового сервера не прошёл проверку. Ничего не сохранено.") from None
        except (imaplib.IMAP4.error, OSError):
            if host != tries[-1][0]:  # основной адрес молчит, пробуем запасной
                continue
            raise SystemExit("Почтовый сервер не ответил. Проверь адрес сервера и связь. Ничего не сохранено.") from None
    else:
        raise SystemExit("Почта не приняла вход. Проверь адрес, пароль приложения и доступ по IMAP. Ничего не сохранено.")
    boxes = mailboxes(home)
    n = next((i for i, b in enumerate(boxes) if b.get("email") == email), len(boxes))
    old = boxes[n] if n < len(boxes) else {}
    same = (old.get("email"), old.get("host", providers.PROVIDERS["yandex"]["host"])) == (email, host)
    tag = old.get("tag", "") if same else hashlib.sha256(f"{email}@{host}".encode()).hexdigest()[:8]
    if n < len(boxes) and not same:
        forget(mail_key(n, old))
    boxes[n:n + 1] = [{**conf, "host": host, "login": login, "tag": tag}]
    if not same:
        forget(mail_key(n, boxes[n]))
    save_boxes(home, boxes)


def setup_telegram(home, cfg):
    path, python = home / "inbox" / CONF["chat"], library(home, cfg, lambda: yes(f"Для чтения Telegram нужна библиотека Telethon. Поставить её в {home / 'venv'}?"))
    if not python:
        return
    new = not path.exists()
    if subprocess.run([*accounts_cmd(python), "setup-telegram"], env=accounts_env(home)).returncode:
        raise SystemExit("Вход в Telegram не завершён.")
    if new:
        forget("inbox_chats")


def library(home, cfg, agree=lambda: True):
    """Python с Telethon. Нет его: ставим в свою папку. None: человек не захотел."""
    python = tg_python(home, cfg)
    if not Path(python).exists():
        if cfg.get("python"):
            raise SystemExit(f"Python для Telegram не найден: {python}")
        if not agree():
            return None
        subprocess.run([paths.python(), "-m", "venv", str(home / "venv")], check=True)
    if subprocess.run([python, "-c", "import telethon"], stderr=subprocess.DEVNULL).returncode:
        if cfg.get("python"):
            raise SystemExit(f"В этом Python нет Telethon: {python}")
        subprocess.run([python, "-m", "pip", "install", "--quiet", TELETHON], check=True, stdout=sys.stderr)
    return python


def new_owner():
    """Другой аккаунт: его чаты и группы свои, прежние отметки к ним не относятся."""
    con = store.connect(SCHEMA)
    with con:
        con.execute("DELETE FROM kv WHERE k IN ('inbox_chats','inbox_calls','inbox_me','inbox_watch','inbox_calls_quiet','inbox_edit','inbox_post_off')")
        con.execute("UPDATE inbox_drafts SET state='old' WHERE state NOT IN ('sent','no')")
        if at := store.get(con, "inbox_debts"):     # сами договорённости остаются, а читать начинаем с сегодняшнего дня
            store.put(con, "inbox_debts", {**at, "ts": time.time()})
        con.execute("UPDATE inbox_signals SET state='closed', body='' WHERE kind!='mail' AND key NOT LIKE 'place:%' AND state IN ('new','now','over','digest')")
    con.close()


def setup_watch(home, cfg):
    print("Могу следить и за группами и каналами: в группах замечаю обращения к тебе и твои темы, из каналов беру в сводку "
          "только темы. Отобранное уходит на разбор выбранному ИИ.")
    if not yes("Добавить группу или канал?"):
        return
    con = store.connect(SCHEMA)
    try:
        while who := input("Название или @имя, пусто: закончить: ").strip():
            themes = input("Темы через запятую (для группы можно пусто: только обращения к тебе): ")
            try:
                print("Слежу:", watch_add(con, home, cfg, who, themes))
            except ScanError as e:
                print(e)
    finally:
        con.close()


def setup(home, cfg):
    print("Почту и Telegram можно подключить по отдельности. Сообщение оттуда уйдёт, только если ты нажмёшь «Отправить» под готовым текстом.")
    for kind, title, run in (("mail", "почту", lambda: setup_mail(home)),
                             ("chat", "личный Telegram", lambda: setup_telegram(home, cfg))):
        ready = (home / "inbox" / CONF[kind]).exists()
        again = "" if not ready else " ещё одну или обновить вход" if kind == "mail" else " заново"
        if yes(f"Подключить {title}{again}?"):
            try:
                run()
            except SystemExit as e:  # неудача с почтой не мешает подключить Telegram
                print(e)
            except subprocess.CalledProcessError:
                print("Не получилось поставить Telethon. Проверь связь и попробуй ещё раз.")
    if (home / "inbox" / CONF["chat"]).exists():
        setup_watch(home, cfg)


def doctor(module):
    """Без сети: файлы, права, библиотека и время последней удачной проверки."""
    home, on, out = module.ctx.home, module.sources(), []
    if not on:
        return [(False, f"Почта и Telegram не подключены: {CLI} setup")]
    con = store.connect(SCHEMA)
    try:
        for kind, file in CONF.items():
            title = PLACE[kind].capitalize()
            if kind not in on:
                out.append((True, f"{title}: не подключено, это необязательно"))
                continue
            if (home / "inbox" / file).stat().st_mode & 0o077:
                out.append((False, f"{title}: файл {file} открыт другим пользователям, нужны права 600"))
                continue
            if kind == "chat":
                try:
                    bad = subprocess.run([tg_python(home, module.cfg), "-c", "import telethon"],
                                         capture_output=True, timeout=60).returncode
                except (OSError, subprocess.TimeoutExpired):
                    bad = True
                if bad:
                    out.append((False, f"{title}: нет окружения с Telethon, запусти {CLI} setup"))
                    continue
            seen = store.get(con, "inbox_ok_" + kind, 0)
            out.append((not seen or module.fresh(con, kind), f"{title}: подключено, последняя проверка: {module.ago(con, kind)}"))
    finally:
        con.close()
    return out

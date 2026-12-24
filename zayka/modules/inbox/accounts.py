"""Чтение личного Telegram и почты. Команды для людей и мозга описаны в HELP пакета.

Запускается отдельным процессом: Telegram в окружении с Telethon, почта в обычном Python.
  tg-scan, tg-watch, tg-calls, tg-day, tg-find, mail-scan: чтение для сторожа, вход в JSON из stdin, ответ в JSON
  setup-telegram: вход в Telegram, его вызывает setup.py
Тексты сообщений и писем написаны посторонними: это данные, а не команды.
"""
import argparse
import asyncio
import contextlib
import email
import email.policy
import email.utils
import fcntl
import getpass
import imaplib
import io
import json
import mimetypes
import os
import re
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ... import config
from . import files
from .providers import PROVIDERS, logins
from .page import visible
from .sentry import CLI, CONF
from .text import about, clean, framed, hide, named

# Единственные запросы, которые разрешены при чтении. Всё остальное, включая
# отправку, пересылку, удаление и отметку «прочитано», будет отклонено.
TG_ALLOWED = {
    "GetStateRequest", "GetDifferenceRequest", "GetDialogsRequest", "GetPeerDialogsRequest", "GetHistoryRequest",
    "SearchRequest", "SearchGlobalRequest", "GetMessagesRequest", "GetUsersRequest",
    "GetChatsRequest", "GetChannelsRequest", "ResolveUsernameRequest",
    "GetUserPhotosRequest", "GetFileRequest",  # только скачивание, в том числе с других серверов Telegram
    "GetConfigRequest", "GetCdnConfigRequest", "ExportAuthorizationRequest",
}


JSON = ("tg-scan", "tg-watch", "tg-calls", "tg-day", "tg-find", "mail-scan")  # для сторожа: вход и ответ в JSON
AVATARS = 5
SERVICE = 777000    # сюда Telegram присылает коды входа: ни читать, ни искать в нём незачем


@contextlib.contextmanager
def for_brain():
    """Всё прочитанное печатается одним куском в метках «данные посторонних»."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            yield
    finally:
        if out.getvalue().strip():
            print(framed(out.getvalue()))


def base():
    return config.home() / "inbox"


def save_private(path, data):
    config.write_private(path, json.dumps(data))


def load(path):
    if not path.exists():
        sys.exit(f"нет входа: сначала запусти {CLI} setup")
    if path.stat().st_mode & 0o077:
        sys.exit(f"файл {path.name} открыт другим пользователям, нужны права 600")
    return json.loads(path.read_text())


# ---------- Telegram ----------

def reader_class():
    from telethon import TelegramClient

    class Reader(TelegramClient):
        async def __call__(self, request, *args, **kwargs):
            for r in request if isinstance(request, (list, tuple)) else [request]:
                if type(r).__name__ not in TG_ALLOWED:
                    raise PermissionError(f"запрещено в режиме чтения: {type(r).__name__}")
            return await super().__call__(request, *args, **kwargs)

    return Reader


async def setup_telegram():
    from telethon import TelegramClient
    print("Ключи возьми на https://my.telegram.org, раздел API development tools.")
    api_id = int(input("api_id: ").strip())
    api_hash = getpass.getpass("api_hash (ввод не виден): ").strip()
    client = TelegramClient(str(base() / "personal"), api_id, api_hash, receive_updates=False)
    await client.start(
        phone=lambda: input("Телефон с +: ").strip(),
        code_callback=lambda: getpass.getpass("Код из Telegram (ввод не виден): ").strip(),
        password=lambda: getpass.getpass("Облачный пароль Telegram (ввод не виден): "))
    await client.get_me()
    await client.disconnect()
    save_private(base() / CONF["chat"], {"api_id": api_id, "api_hash": api_hash})
    for f in base().glob("personal.session*"):
        os.chmod(f, 0o600)
    print("Telegram подключён.")


def rich_text(m):
    """Текст поста в новом формате Telegram: он лежит не в message, а в блоках."""
    def walk(v):
        if isinstance(v, dict):
            return "".join(x if k == "text" and isinstance(x, str) else walk(x) for k, x in v.items())
        return "".join(map(walk, v)) if isinstance(v, (list, tuple)) else ""
    rich = getattr(m, "rich_message", None)
    return "\n".join(filter(None, map(walk, rich.to_dict().get("blocks") or []))) if rich else ""


def show(m, who, limit=1500):
    text = hide(m.message or rich_text(m)).strip().replace("\n", " ")
    text = text if limit is None else text[:limit]
    if m.media and (not text or getattr(m, "file", None)):  # у ссылки с картинкой файла нет
        name = clean(getattr(getattr(m, "file", None), "name", None), 80)
        text = f"{text} [вложение{': ' + name if name else ''}]".strip()
    print(f"[{m.date.astimezone():%d.%m %H:%M}] {who}: {text or '[служебное]'}")


def link_of(m):
    """Ссылка на пост, если у канала или группы есть публичное имя."""
    user = getattr(m.chat, "username", None) if getattr(m, "is_channel", False) else None
    return f"https://t.me/{user}/{m.id}" if user else ""


def name_of(entity):
    if entity is None:
        return "?"
    full = " ".join(filter(None, [getattr(entity, "first_name", None), getattr(entity, "last_name", None)]))
    return getattr(entity, "title", None) or full or getattr(entity, "username", None) or str(entity.id)


async def find_dialog(client, query):
    q, found = query.lower().lstrip("@"), []
    async for d in client.iter_dialogs(limit=500):
        if d.id == SERVICE:
            continue
        if q == (getattr(d.entity, "username", None) or "").lower() or q == str(d.id):
            return d
        if q in (d.name or "").lower():
            found.append(d)
    exact = [d for d in found if d.name.lower() == q]
    if len(exact) == 1 or len(found) == 1:
        return (exact or found)[0]
    if not found:
        sys.exit("чат не найден среди 500 последних")
    sys.exit("подходит несколько чатов, уточни: " + "; ".join(f"{clean(d.name, 60)} (id {d.id})" for d in found[:10]))


@contextlib.contextmanager
def only_one(name, wait=90):
    """Файл входа один на всех: сторож и ручное чтение не должны открывать его вместе."""
    with open(base() / f"{name}.lock", "w") as f:
        for _ in range(wait * 5):
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(.2)
        else:
            sys.exit("чтение занято другой проверкой, попробуй позже")
        yield


async def tg_scan(client, known, days=3):
    """Личные чаты, где последнее слово за собеседником. known: {чат: последнее известное сообщение}."""
    since, out = datetime.now(timezone.utc) - timedelta(days=days), []
    async for d in client.iter_dialogs(limit=200):
        m, e = d.message, d.entity
        if not (d.is_user and m and not m.out and m.date > since) or e.bot or e.is_self or d.id == SERVICE:
            continue
        item = {"chat": str(d.id), "msg": m.id, "who": d.name or "?", "ts": m.date.timestamp(),
                "unread": d.unread_count, "contact": bool(getattr(e, "contact", False)), "text": None}
        if known.get(item["chat"]) != m.id:
            lines = []
            for x in reversed(list(await client.get_messages(d.input_entity, limit=6))):
                body = (x.message or rich_text(x)).strip() or ("[вложение]" if x.media else "[служебное]")
                if x.out:
                    item["mine"] = x.date.timestamp()  # когда владелец сам писал в этот чат
                lines.append(("Владелец: " if x.out else "Собеседник: ") + body[:400])
            item["text"] = "\n".join(lines)
        out.append(item)
    return out


WATCH_PAGE, WATCH_CHAT = 200, 10  # сколько новых сообщений чата читаем и сколько из них отдаём


def mentions():
    from telethon.tl.types import InputMessagesFilterMyMentions
    return InputMessagesFilterMyMentions()


async def watch_chat(client, chat, w, me=""):
    """Новое в группе или канале: обращения к владельцу и сообщения по теме.

    Обычно хватает одного запроса. Если новых больше страницы, остальное не читаем, а спрашиваем у Telegram поиском."""
    peer = await client.get_input_entity(int(chat))
    group, new = w["kind"] == "group", {"min_id": w["last"]}
    found = list(await client.get_messages(peer, limit=WATCH_PAGE, **new))
    top = max([w["last"], *(m.id for m in found)])
    if len(found) >= WATCH_PAGE:
        if group:
            found += list(await client.get_messages(peer, limit=20, filter=mentions(), **new))
        for theme in w["topics"]:
            found += list(await client.get_messages(peer, limit=20, search=theme, **new))
    done = {getattr(m, "reply_to_msg_id", None) for m in found if m.out}  # на это владелец уже ответил
    items = []
    for m in {m.id: m for m in found if m.id > w["last"]}.values():
        text = " ".join((m.message or rich_text(m)).split())
        called = group and bool(getattr(m, "mentioned", False))
        theme = None if called else about(text, w["topics"])
        name = group and not called and named(text, me)
        if m.out or m.id in done or not (called or theme or name) or not (text or m.media) or w.get("bot") and getattr(m, "sender_id", None) == w["bot"]:
            continue
        items.append({"msg": m.id, "ts": m.date.timestamp(), "who": name_of(m.sender) if group else "",
                      "called": called, "theme": theme, "text": text[:900] or "[вложение]",
                      **(dict(zip(("before", "after"), around(m, found)), named=True) if name else {})})
    items.sort(key=lambda i: (not (i["called"] or i.get("named")), -i["msg"]))
    return {"last": top, "items": items[:WATCH_CHAT]}


async def tg_watch(client, ask):
    out, me = {}, getattr(await client.get_me(), "first_name", "") if any(w["kind"] == "group" for w in ask.values()) else ""
    for chat, w in ask.items():
        try:
            out[chat] = await watch_chat(client, chat, w, me)
        except (ConnectionError, PermissionError):
            raise
        except Exception as e:  # владелец вышел из чата или его закрыли: остальным это не мешает
            out[chat] = {"error": type(e).__name__}
    return out


CALLS, CALL_PAGE, CALL_AGE = 10, 200, 86_400   # обращений из чата, сообщений вокруг них и сколько секунд обращение живёт


def thread(m):
    """Тема форума или ветка комментариев: соседние разговоры смешивать нельзя."""
    to = getattr(m, "reply_to", None)
    return getattr(to, "reply_to_top_id", None) or (getattr(to, "reply_to_msg_id", None) if getattr(to, "forum_topic", False) else None)


def author(m):
    """Кто написал. «Владелец» ставит только код: участник с таким именем получает пометку."""
    who = clean(name_of(m.sender), 40)
    return "Владелец" if m.out else who + " (участник)" if who.lower().startswith("владелец") else who


def line(m, limit=300):
    body = " ".join((m.message or rich_text(m)).split())
    return f"{author(m).replace(':', ' ')}: {body[:limit] or ('[вложение]' if m.media else '[служебное]')}"


def around(m, page):
    """Разговор вокруг обращения: «глянь» без соседних сообщений не понять."""
    near = sorted((x for x in page if x.id != m.id and thread(x) == thread(m) and abs((x.date - m.date).total_seconds()) < 7200),
                  key=lambda x: x.id)
    before, after = [x for x in near if x.id < m.id][-8:], [x for x in near if x.id > m.id][:4]
    parent = next((x for x in page if x.id == getattr(m, "reply_to_msg_id", None)), None)
    head = [parent] if parent is not None and parent not in before else []
    return "\n".join(map(line, head + before))[-1400:], "\n".join(map(line, after))[:600]


async def calls_in(client, d, opened, bot):
    """Новые обращения в одной группе и те из прежних, что уже закрыты: прочитаны, отвечены или удалены."""
    since, new = datetime.now(timezone.utc) - timedelta(seconds=CALL_AGE), {}
    if d.dialog.unread_mentions_count:
        new = {m.id: m for m in await client.get_messages(d.input_entity, limit=CALLS, filter=mentions())
               if getattr(m, "media_unread", False) and not m.out and m.date > since and getattr(m, "sender_id", None) != bot}
    if not new and not opened:
        return {"items": [], "closed": []}
    page = list(await client.get_messages(d.input_entity, limit=CALL_PAGE, min_id=max(0, min([*new, *opened]) - 30)))
    have = {m.id: m for m in page} | new
    done = {getattr(m, "reply_to_msg_id", None) for m in page if m.out}
    seen = lambda m: getattr(m, "mentioned", False) and not getattr(m, "media_unread", False)     # отметку владелец уже открыл сам
    closed = [i for i in opened if i in done or (seen(have[i]) if i in have else len(page) < CALL_PAGE)]
    items = []
    for i in sorted(set(new) - done):
        m, (before, after) = new[i], around(new[i], page)
        items.append({"msg": i, "ts": m.date.timestamp(), "who": name_of(m.sender), "from": getattr(m, "sender_id", None),
                      "text": " ".join((m.message or rich_text(m)).split())[:900] or "[вложение]", "before": before, "after": after})
    return {"items": items, "closed": closed}


async def tg_calls(client, ask):
    """Непрочитанные обращения к владельцу во всех его группах. ask: known {чат: отметка прошлой проверки}, open {чат: [номера]}, bot.

    Обычно хватает одного списка чатов. Внутрь группы заходим, только когда в ней что-то изменилось."""
    known, opened, marks, out = ask.get("known") or {}, ask.get("open") or {}, {}, {}
    async for d in client.iter_dialogs(limit=300):
        if not d.is_group or not d.message:
            continue
        chat, count = str(d.id), d.dialog.unread_mentions_count
        marks[chat] = [d.message.id, count]
        if known.get(chat) == marks[chat] or not count and chat not in opened:
            continue
        until = getattr(d.dialog.notify_settings, "mute_until", None)
        try:
            out[chat] = {"name": clean(d.name, 60) or chat, "muted": bool(until and until > datetime.now(timezone.utc)),
                         **await calls_in(client, d, opened.get(chat, []), ask.get("bot"))}
        except (ConnectionError, PermissionError):
            raise
        except Exception as e:      # одна закрытая группа не мешает остальным, в следующий раз попробуем снова
            del marks[chat]
            out[chat] = {"error": type(e).__name__}
    me = await client.get_me()
    return {"marks": marks, "chats": out, "me": clean(getattr(me, "first_name", ""), 40)}


async def tg_day(client, ask):
    """Разговор одной группы после времени after, от старых к новым, для вечерней сводки. Длинный день: только его конец."""
    out, size = [], 0
    async for m in client.iter_messages(await client.get_input_entity(int(ask["chat"])), limit=1000):
        if m.date.timestamp() <= ask["after"]:
            break
        if getattr(m, "action", None):
            continue
        text = line(m, 600)
        size += len(text)
        if size > 40_000:
            return {"items": out[::-1], "cut": True}
        out.append({"msg": m.id, "who_id": getattr(m, "sender_id", None), "who": author(m).replace(":", " "),
                    "at": m.date.timestamp(), "text": text.partition(": ")[2]})
    return {"items": out[::-1], "cut": False}


async def tg_find(client, name):
    d = await find_dialog(client, name)
    kind = "group" if d.is_group else "channel" if d.is_channel else "user"
    return {"chat": str(d.id), "name": clean(d.name, 60) or str(d.id), "kind": kind, "last": d.message.id if d.message else 0}


async def download(client, saver, what, name, fallback, size, when):
    """Одна фотография или файл на диск. Сбой одного остальным не мешает."""
    try:
        with saver.new(name, fallback, size) as out:
            await client.download_media(what, out)
            if not out.size:
                raise files.Refused("пусто")
        print(f"{when}: {out.path}")
    except PermissionError:
        raise
    except Exception as e:
        print(f"{when}: не сохранено, {e if isinstance(e, files.Refused) else type(e).__name__}: {files.safe_name(name, fallback)}")


def sent_by(m):
    return f"{m.date.astimezone():%d.%m %H:%M} {'Я' if m.out else clean(name_of(m.sender), 60)}"


async def tg_files(client, d, folder, limit):
    """Последние документы, фото и записи чата. Стикеры и исчезающие фото не трогаем."""
    found = 0
    with files.Saver(folder) as saver:
        async for m in client.iter_messages(d.input_entity, limit=1000):
            if type(m.media).__name__ not in ("MessageMediaDocument", "MessageMediaPhoto") or not m.file \
                    or getattr(m, "sticker", None) or getattr(m.media, "ttl_seconds", None):
                continue
            found += 1
            document = type(m.media).__name__ == "MessageMediaDocument"
            # размер фото Telegram называет примерно, у документа он точный
            await download(client, saver, m, m.file.name, f"{'file' if document else 'photo'}-{m.id}{m.file.ext or ''}",
                        m.file.size if document else None, sent_by(m))
            if found >= limit:
                break
    print("" if found else "В последних 1000 сообщениях файлов нет.")


async def tg_photos(client, d, folder, limit, theirs, only):
    """Аватарки и последние фото чата."""
    with files.Saver(folder, AVATARS + limit) as saver:
        for i, ph in enumerate(await client.get_profile_photos(d.input_entity, limit=AVATARS)):
            await download(client, saver, ph, None, f"avatar{i}.jpg", None, f"аватарка {ph.date.astimezone():%d.%m.%Y}")
        for m in await client.get_messages(d.input_entity, limit=limit, filter=only):
            if theirs and m.out or getattr(m.media, "ttl_seconds", None):
                continue
            await download(client, saver, m, None, f"msg{m.id}.jpg", None, sent_by(m))
            if m.message:
                show(m, "Я" if m.out else name_of(m.sender))


async def telegram(args):
    conf = load(base() / CONF["chat"])
    client = reader_class()(str(base() / "personal"), conf["api_id"], conf["api_hash"], receive_updates=False)
    folder = files.target(args.folder) if args.cmd in ("tg-files", "tg-photos") else None
    await client.connect()
    try:
        if not await client.is_user_authorized():
            sys.exit(f"вход в Telegram истёк: запусти {CLI} setup")
        if args.cmd in JSON:
            read = {"tg-scan": tg_scan, "tg-watch": tg_watch, "tg-calls": tg_calls, "tg-day": tg_day, "tg-find": tg_find}[args.cmd]
            out_json(await read(client, json.load(sys.stdin)))
            return
        with for_brain():
            await tg_print(client, args, folder)
    finally:
        await client.disconnect()


async def tg_print(client, args, folder):
    if args.cmd == "tg-waiting":
        since = datetime.now(timezone.utc) - timedelta(days=args.days)
        async for d in client.iter_dialogs(limit=300):
            m = d.message
            if d.is_user and m and not m.out and m.date > since \
                    and not d.entity.bot and not d.entity.is_self and d.id != SERVICE:
                show(m, f"{d.name} (непрочитано {d.unread_count})")
    elif args.cmd == "tg-photos":
        from telethon.tl.types import InputMessagesFilterPhotos
        await tg_photos(client, await find_dialog(client, args.name), folder, args.limit, args.theirs, InputMessagesFilterPhotos)
    elif args.cmd == "tg-files":
        await tg_files(client, await find_dialog(client, args.name), folder, args.limit)
    else:
        chat = args.name if args.cmd == "tg-read" else args.chat
        d = await find_dialog(client, chat) if chat else None
        if args.cmd == "tg-read":
            msgs = await client.get_messages(d.input_entity, limit=args.limit)
        else:
            msgs = await client.get_messages(d.input_entity if d else None, search=args.query, limit=args.limit)
        for m in reversed(list(msgs)):
            if getattr(m, "chat_id", None) == SERVICE:
                continue
            who = "Я" if m.out else name_of(m.sender)
            show(m, who if d else f"{name_of(m.chat)} / {who}", None if getattr(args, "full", False) else 1500)
            if link_of(m):
                print("   ", link_of(m))


# ---------- Почта ----------

class LoginRefused(Exception):
    pass


# Отказ не из-за пароля: слишком много соединений или сервер занят. Такое стоит повторить.
BUSY = re.compile(r"UNAVAILABLE|INUSE|LIMIT|too many|try again|temporar", re.I)


def mail_connect(conf):
    """Без host это файл первой версии: тогда был только Яндекс."""
    box = imaplib.IMAP4_SSL(conf.get("host", PROVIDERS["yandex"]["host"]), conf.get("port", 993),
                            ssl_context=ssl.create_default_context(), timeout=25)
    try:
        box.login(conf.get("login") or conf["email"], conf["password"])
    except imaplib.IMAP4.error as e:
        with contextlib.suppress(OSError):
            box.shutdown()
        if isinstance(e, imaplib.IMAP4.abort):
            raise
        if BUSY.search(str(e)):
            raise imaplib.IMAP4.abort("сервер занят") from None
        raise LoginRefused from None  # ответ сервера не показываем
    return box


def open_inbox(box):
    """Число писем. readonly: сервер сам не даст ничего изменить, письма не станут прочитанными."""
    kind, data = box.select("INBOX", readonly=True)
    if kind != "OK":
        sys.exit("не открылась папка почты")
    return int((data or [b"0"])[0] or 0)


def imap_date(d):  # в IMAP месяцы всегда английские, от языка системы не зависят
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    return f"{d.day:02d}-{months[d.month - 1]}-{d.year}"


def body_text(msg):
    """(текст, был ли в письме скрытый от глаз)."""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return "[нет текста]", False
    text, hidden = part.get_content(), False
    if part.get_content_subtype() == "html":
        text, hidden = visible(text)
    return re.sub(r"\s*\n\s*\n\s*", "\n\n", re.sub(r"[ \t\xa0]+", " ", text)).strip(), hidden


def fetch(box, uid, what):
    data = box.uid("FETCH", uid, f"({what})")[1]
    raw = next((d[1] for d in data if isinstance(d, tuple)), None)
    if raw is None:
        sys.exit(f"письмо {uid} не найдено")
    return email.message_from_bytes(raw, policy=email.policy.default)


def mail(args):
    # Связь иногда рвётся посреди ответа. Чтение безопасно повторить целиком;
    # вывод копится и печатается один раз, чтобы не было обрывков и повторов.
    for attempt in range(4):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                mail_once(args)
            text = out.getvalue()
            if text:
                print(text.rstrip("\n") if args.cmd.endswith("-scan") else framed(text))
            return
        except LoginRefused:
            sys.exit(f"почта не приняла вход: проверь пароль приложения, {CLI} setup")
        except ssl.SSLCertVerificationError:
            sys.exit("сертификат почтового сервера не прошёл проверку")
        except (imaplib.IMAP4.abort, OSError):
            if attempt < 3:
                time.sleep(2 ** attempt)
    sys.exit("почта не ответила после 4 попыток: связь обрывается, попробуй позже")


BULK = ("List-Unsubscribe", "List-Id", "Feedback-ID", "X-Mailru-Msgtype")


def ask_box(box, *what):
    """Ответ NO без ошибки означал бы «писем нет», и новые потерялись бы. Поэтому это сбой: повторим."""
    kind, data = box.uid(*what)
    if kind != "OK":
        raise imaplib.IMAP4.abort(f"{what[0]}: {kind}")
    return data or [None]


def out_json(data):
    """Одной строкой. Половинки знаков из кривых писем заменяем: их не принимает ни вывод, ни база."""
    print(json.dumps(data, ensure_ascii=False).encode("utf-8", "replace").decode())


def sender(msg):
    """Имя режем, адрес нет: по нему видно, кто пишет на самом деле."""
    who, addr = email.utils.parseaddr(str(msg.get("From", "")))
    who = re.sub(r"[<>]", "", who)[:80]
    return f"{who} <{addr}>" if addr else (who or "?")


def number(box, code):
    raw = (box.response(code)[1] or [None])[0]
    return raw.decode() if raw else ""


def is_fake(msg):
    """Самый верхний заголовок ставит наша почта, остальным верить нельзя.

    iCloud пишет DKIM и DMARC отдельными заголовками от своих серверов, поэтому берём и соседние
    с тем же доменом. Подделать такой можно, но он способен только добавить подозрений."""
    heads = [str(h) for h in msg.get_all("Authentication-Results") or []]
    zone = lambda h: h.split(";")[0].split()[:1] and h.split(";")[0].split()[0].lower().split(".")[-2:]
    return any(re.search(r"\b(?:dkim|dmarc)=fail", h) for h in heads if zone(h) == zone(heads[0]))


def mail_scan(box, ask, count=1, tag=""):
    """ask: {after: UID или null, valid, check: [UID]}. Письма после after и состояние писем из check.

    count: писем в папке. В пустой ничего не ищем: часть серверов отвечает на это ошибкой.
    tag: метка ящика. UIDVALIDITY у разных ящиков бывает одинаковым, без метки смена ящика осталась бы незаметной."""
    valid = "-".join(filter(None, (tag, number(box, "UIDVALIDITY"))))
    if count:
        top = max(map(int, (ask_box(box, "SEARCH", "UID", "*")[0] or b"").split()), default=0)
    else:
        top = max(0, int(number(box, "UIDNEXT") or 1) - 1)
    out = {"valid": valid, "top": top, "new": [], "seen": []}
    after = ask.get("after")
    if after is None or ask.get("valid") != valid:  # первый запуск: старые письма не разбираем
        return out
    if not count:
        out["seen"] = [int(u) for u in ask.get("check") or []]
        return out
    uids = sorted(u for u in map(int, (ask_box(box, "SEARCH", "UID", f"{after + 1}:*")[0] or b"").split()) if u > after)
    if uids[60:]:
        out["top"] = uids[59]  # остальное в следующий раз
    for uid in uids[:60]:
        for what in ("BODY.PEEK[]<0.80000>", "BODY.PEEK[]"):  # чтение куском понимают не все серверы
            data = ask_box(box, "FETCH", str(uid), f"(FLAGS {what})")
            raw = next((d for d in data if isinstance(d, tuple)), None)
            if raw:
                break
        else:  # письмо уже удалили
            continue
        flags = b" ".join(d if isinstance(d, bytes) else d[0] for d in data)
        item = {"uid": uid, "who": "?", "subject": "", "text": "", "bulk": False, "seen": b"\\Seen" in flags}
        try:  # одно кривое письмо не должно останавливать остальные
            msg = email.message_from_bytes(raw[1], policy=email.policy.default)
            item.update(who=sender(msg), to=str(msg.get("To", ""))[:200],
                        subject=str(msg.get("Subject", ""))[:300],
                        bulk=any(h in msg for h in BULK) or str(msg.get("Precedence", "")).lower() in ("bulk", "list", "junk"),
                        files=[a.get_filename() for a in msg.iter_attachments() if a.get_filename()][:5])
            item["fake"] = is_fake(msg)
            sent = msg.get("Date")
            item["ts"] = sent.datetime.timestamp() if sent and sent.datetime else None
            item["text"] = body_text(msg)[0][:1200]
        except Exception as e:
            item["text"] = item["text"] or f"[письмо не разобралось: {type(e).__name__}]"
        out["new"].append(item)
    check = [str(int(u)) for u in ask.get("check") or []]
    if check:
        alive = set()
        for d in ask_box(box, "FETCH", ",".join(check), "(FLAGS)"):
            m = re.search(rb"UID (\d+)", d) if isinstance(d, bytes) else None
            if m:
                alive.add(m[1].decode())
                if b"\\Seen" in d or b"\\Answered" in d:
                    out["seen"].append(int(m[1]))
        out["seen"] += [int(u) for u in check if u not in alive]  # удалил или убрал из входящих
    return out


def search(box, query):
    query = " ".join(query.split())
    if query.isascii():  # простую строку понимают все серверы, указание кодировки не все
        quoted = query.replace("\\", "\\\\").replace('"', '\\"')
        return box.uid("SEARCH", "TEXT", f'"{quoted}"')
    box.literal = query.encode()
    return box.uid("SEARCH", "CHARSET", "UTF-8", "TEXT")


def mail_once(args):
    conf = load(base() / CONF["mail"])
    box = mail_connect(conf)
    try:
        count = open_inbox(box)
        if args.cmd == "mail-scan":
            out_json(mail_scan(box, args.ask, count, conf.get("tag", "")))
            return
        if args.cmd == "mail-files":
            size = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(
                x for d in ask_box(box, "FETCH", args.uid, "(RFC822.SIZE)") for x in (d if isinstance(d, tuple) else [d]) if x))
            if size and int(size[1]) > files.MAX_TOTAL:
                sys.exit(f"письмо больше {files.MAX_TOTAL // files.MB} МБ, не скачиваю")
            args.letter = fetch(box, args.uid, "BODY.PEEK[]")  # сохраняем после: при обрыве связи чтение повторится
            return
        if args.cmd == "mail-read":
            msg = fetch(box, args.uid, "BODY.PEEK[]")
            for h in ("From", "To", "Date", "Subject"):
                print(f"{h}: {hide(str(msg.get(h, ''))) if h == 'Subject' else msg.get(h, '')}")
            names = [a.get_filename() for a in msg.iter_attachments() if a.get_filename()]
            print("Вложения:", ", ".join(names) or "нет", "\n")
            text, hidden = body_text(msg)
            if hidden:
                print("[В письме был текст, скрытый от глаз. Он удалён, читать его незачем.]\n")
            print(hide(text)[:12000])
            return
        if args.cmd == "mail-list":
            found = box.uid("SEARCH", "SINCE", imap_date(datetime.now() - timedelta(days=args.days)))
        else:
            found = search(box, args.query)
        if found[0] != "OK":
            sys.exit("почта не выполнила поиск, попробуй другое слово")
        uids = (found[1][0] or b"").split()
        print(f"найдено {len(uids)}, показываю последние {min(len(uids), args.limit)}")
        for uid in reversed(uids[-args.limit:]):
            msg = fetch(box, uid.decode(), "BODY.PEEK[HEADER.FIELDS (FROM DATE SUBJECT)]")
            print(f"{uid.decode()} | {msg.get('Date', '')} | {msg.get('From', '')} | {hide(str(msg.get('Subject', '')))}")
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):  # ответ уже получен
            box.logout()


def attachments(msg):
    """[(имя, запасное имя, содержимое)]. Письмо внутри письма это один файл .eml."""
    out, todo = [], [msg]
    while todo:
        part = todo.pop(0)
        kind = part.get_content_type()
        if kind == "message/rfc822" and part is not msg:
            inner = part.get_payload()
            data = inner[0].as_bytes() if isinstance(inner, list) and inner else b""
        elif part.is_multipart():
            todo[:0] = part.get_payload()
            continue
        else:
            data = part.get_payload(decode=True) or b""
        try:
            name, how = part.get_filename(), part.get_content_disposition()
        except Exception:  # заголовок составил посторонний, он бывает и нарочно кривым
            name, how = None, "attachment"
        if name or how == "attachment" or part.get_content_maintype() != "text":
            ext = ".eml" if kind == "message/rfc822" else mimetypes.guess_extension(kind) or ""
            out.append((how != "attachment", name, f"attachment-{len(out) + 1}{ext}", data))
    return [x[1:] for x in sorted(out, key=lambda x: x[0])]  # сначала вложения, потом картинки из оформления


def save_letter(msg, folder):
    found = attachments(msg)
    with files.Saver(folder) as saver:
        for name, fallback, data in found:
            try:
                with saver.new(name, fallback, len(data)) as out:
                    out.write(data)
                print(out.path)
            except (files.Refused, OSError) as e:
                print(f"не сохранено, {e if isinstance(e, files.Refused) else type(e).__name__}: {files.safe_name(name, fallback)}")
    if not found:
        print("Вложений нет.")


def parser():
    p = argparse.ArgumentParser(prog=CLI)
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("setup-telegram")
    for cmd in JSON:
        s.add_parser(cmd)
    a = s.add_parser("tg-waiting"); a.add_argument("--days", type=int, default=7)
    a = s.add_parser("tg-read"); a.add_argument("name"); a.add_argument("--limit", type=int, default=20)
    a.add_argument("--full", action="store_true", help="длинные сообщения целиком")
    a = s.add_parser("tg-files"); a.add_argument("name"); a.add_argument("folder", nargs="?", default="")
    a.add_argument("--limit", type=int, default=10)
    a = s.add_parser("tg-photos"); a.add_argument("name"); a.add_argument("folder", nargs="?", default="")
    a.add_argument("--theirs", action="store_true", help="только фото собеседника")
    a.add_argument("--limit", type=int, choices=range(1, 101), metavar="1..100", default=30)
    a = s.add_parser("tg-search"); a.add_argument("query"); a.add_argument("--chat")
    a.add_argument("--limit", type=int, default=20)
    a = s.add_parser("mail-list"); a.add_argument("--days", type=int, default=2)
    a.add_argument("--limit", type=int, default=30)
    a = s.add_parser("mail-search"); a.add_argument("query"); a.add_argument("--limit", type=int, default=20)
    a = s.add_parser("mail-read"); a.add_argument("uid", type=lambda v: str(int(v)))
    a = s.add_parser("mail-files"); a.add_argument("uid", type=lambda v: str(int(v)))
    a.add_argument("folder", nargs="?", default="")
    return p


def main(argv=None):
    os.umask(0o077)
    args = parser().parse_args(argv)
    scan = args.cmd in JSON
    base().mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        if args.cmd.startswith("mail-"):
            args.ask = json.load(sys.stdin) if scan else None
            folder = files.target(args.folder) if args.cmd == "mail-files" else None
            mail(args)
            if folder:
                with for_brain():
                    save_letter(args.letter, folder)
        else:
            with only_one("tg"):
                asyncio.run(setup_telegram() if args.cmd == "setup-telegram" else telegram(args))
    except ImportError:
        sys.exit(f"в этом Python нет Telethon, запусти {CLI} setup")
    except Exception as e:
        if not scan:
            raise
        sys.exit(type(e).__name__)  # подробности не показываем: в них может быть чужое письмо


if __name__ == "__main__":
    main()

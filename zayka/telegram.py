"""Клиент Telegram Bot API. Токен не попадает ни в ошибки, ни в логи."""
import hashlib
import html as htmllib
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .api import ZaykaError

API = "https://api.telegram.org"
TAG = re.compile(r"<(/?)(b|strong|i|em|u|s|code|pre|blockquote|a|tg-spoiler)(?:\s[^<>]*)?>")
MAX_FILE = 50_000_000
BIG_FILE = 5_000_000          # такой файл без подтверждения повторяем один раз
MAX_UNSURE = 8                # столько раз текст может остаться без подтверждения
FINAL = (400, 401, 403, 413)  # повтор не поможет
TRUST = 120                   # секунд: столько после остановки верим сохранённому номеру
NOTHING = {"key": None, "base": None, "failed": False, "unsure": 0}


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


class ApiError(ZaykaError):
    retry_after = 0
    code = 0
    unsure = False  # запрос ушёл, но ответа нет: мог выполниться
    about = ""      # пояснение Telegram, только для решений в коде


def pause(e, attempt):
    return min(60, max(e.retry_after, 1 + 2 * attempt))


def plain(text):
    """Текст без разметки: на случай, если Telegram её не принял."""
    return htmllib.unescape(TAG.sub("", text))


LIVE = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*:/|www\.)\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<!\w)[@/#$][\w@]+|"
                  r"\d{1,3}(?:\.\d{1,3}){3}\S*|[\w-]+(?:\.[\w-]+)*\.[^\W\d_][\w-]+(?:[/:?#]\S*)?|\+?\d[\d ()-]{8,}\d")
LINK = re.compile(r"""(?is)<a\s+href\s*=\s*("[^"]*"|'[^']*'|[^\s"'<>]+)\s*>(.*?)</a>""")


def inert(text):
    """Простой текст, в котором нечего нажать: Telegram сам делает ссылками адреса, имена и команды, кроме как в code."""
    text, out, at = plain(text), "", 0
    esc = lambda s: htmllib.escape(s, quote=False)
    for m in LIVE.finditer(text):
        out += esc(text[at:m.start()]) + f"<code>{esc(m[0])}</code>"
        at = m.end()
    return out + esc(text[at:])


def host_of(url):
    try:
        u = urlsplit(url.strip())
        host = u.hostname or ""
        if u.scheme.lower() not in ("http", "https", "") or not host:
            return f"{u.scheme.lower()}:{host}" if u.scheme else url[:60]
        return host if host.isascii() else host.encode("idna").decode()
    except (ValueError, UnicodeError):
        return url[:60]


def honest_links(text):
    """Рядом с подписью ссылки пишет, куда она ведёт, если в самой подписи этого нет. None: ссылка записана непонятно."""
    def one(m):
        url = htmllib.unescape(m[1].strip("\"'"))
        if re.search(r"[\\\s\x00-\x1f\x7f-\xa0]", url):       # Telegram прочтёт такой адрес не так, как мы
            return f"{m[2]} (непонятная ссылка)"
        host = host_of(url)
        named = re.search(rf"(?i)(?<![\w.-]){re.escape(host)}(?![\w-]|\.\w)", plain(m[2]))
        return m[0] if named else f"{m[0]} ({htmllib.escape(host, quote=False)})"
    out, n = LINK.subn(one, text)
    return out if n == len(re.findall(r"(?i)<a[\s>/]", text)) else None


def closed(text):
    """Начало ещё не дописанного HTML: обрывок тега убран, открытое закрыто, недописанной ссылки нет."""
    text, stack = re.sub(r"<[^<>]*$|&#?\w{0,8}$", "", text), []
    for m in TAG.finditer(text):
        if not m[1]:
            stack.append((m[2], m.start()))
        elif stack and stack[-1][0] == m[2]:
            stack.pop()
    if link := next((at for name, at in stack if name == "a"), None):
        return closed(text[:link])
    return text + "".join(f"</{name}>" for name, _ in reversed(stack))


def split_html(text, limit=3500):
    """Делит по строкам и только там, где все теги закрыты. Возвращает [(кусок, это_html)]."""
    blocks, cur, depth = [], [], 0
    for line in text.split("\n"):
        cur.append(line)
        depth += sum(-1 if m[1] else 1 for m in TAG.finditer(line))
        if depth <= 0:
            blocks.append("\n".join(cur))
            cur, depth = [], 0
    if cur:
        blocks.append("\n".join(cur))
    parts, buf = [], ""
    for b in blocks:
        if buf and len(buf) + len(b) + 1 > limit:
            parts.append((buf, True))
            buf = ""
        if len(b) > limit:  # целиком не влезает: отдаём без разметки, но без потерь
            b = plain(b)
            parts += [(b[i:i + 2000], False) for i in range(0, len(b), 2000)]
        else:
            buf = f"{buf}\n{b}" if buf else b
    if buf:
        parts.append((buf, True))
    return [x for x in parts if x[0].strip()]


def split(text, html=False):
    text = text.strip() or "…"
    parts = split_html(text) if html else [(text[i:i + 2000], False) for i in range(0, len(text), 2000)]
    return [x for x in parts if x[0].strip()] or [("…", False)]


WIDE = 20


def keyboard(buttons):
    """[[подпись, callback_data], ...], по две в ряд. Длинная подпись занимает ряд целиком, иначе телефон её обрежет."""
    rows, half = [], False
    for t, d in buttons:
        if half and len(t) <= WIDE:
            rows[-1].append({"text": t, "callback_data": d})
            half = False
        else:
            rows.append([{"text": t, "callback_data": d}])
            half = len(t) <= WIDE
    return {"inline_keyboard": rows}


class Groups:
    """Что разрешено модулю в чужих чатах. Токена здесь не видно."""
    def __init__(self, tg):
        self.send, self.fetch, self._tg, self._me = tg.send_out, tg.download, tg, None

    def me(self):
        """{id, username, first_name, can_read_all_group_messages}. Узнаём один раз."""
        self._me = self._me or self._tg.retry("getMe")
        return self._me

    def typing(self, chat, thread=None):
        self._tg.quiet("sendChatAction", chat_id=int(chat), action="typing", **({"message_thread_id": thread} if thread else {}))

    def leave(self, chat):
        return self._tg.quiet("leaveChat", chat_id=int(chat))


class Telegram:
    def __init__(self, token, owner, place=None):
        """place: файл с номером последнего сообщения и отпечатком того, что сейчас отправляется. По нему копии находятся и после
        перезапуска посреди отправки."""
        self._token, self.owner, self.place = token, int(owner), place
        self._lock, self._known, self._sending, self._copies = threading.Lock(), set(), dict(NOTHING), {}
        self._hold = 0          # до этого времени черновики не шлём
        self._left = ""         # отпечаток сообщения, на котором остановился прежний процесс
        try:        # отметка обновляется при каждом опросе. Старой не верим: пока нас не было, номера могла занять другая версия
            if place and time.time() - place.stat().st_mtime < TRUST:
                last, _, self._left = place.read_text().partition(" ")
                self._known = {int(last)}
        except (OSError, ValueError):
            pass

    def call(self, method, wait=20, file=None, **params):
        """wait: сколько ждать сеть. Параметр timeout у getUpdates принадлежит самому Telegram."""
        if file:  # (поле, имя, байты)
            mark = secrets.token_hex(16)
            body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                            for k, v in params.items())
            body += (f'--{mark}\r\nContent-Disposition: form-data; name="{file[0]}"; filename="{file[1]}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n").encode() + file[2]
            body += f"\r\n--{mark}--\r\n".encode()
            kind = f"multipart/form-data; boundary={mark}"
        else:
            body, kind = json.dumps(params).encode(), "application/json"
        # Адрес запроса содержит токен, поэтому текст чужих исключений наружу не отдаём.
        try:
            req = urllib.request.Request(f"{API}/bot{self._token}/{method}", data=body, headers={"Content-Type": kind})
            with urllib.request.urlopen(req, timeout=wait) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            err = ApiError(f"{method}: HTTP {e.code}")
            err.code = e.code
            try:
                body = json.load(e)
                err.about = str(body.get("description") or "")
                err.retry_after = int(body["parameters"]["retry_after"])
            except Exception:
                pass
            raise err from None
        except urllib.error.URLError as e:  # не дошло до сервера: повторять безопасно
            raise ApiError(f"{method}: {type(e).__name__}") from None
        except Exception as e:
            err = ApiError(f"{method}: {type(e).__name__}")
            err.unsure = True
            raise err from None
        if not data.get("ok"):
            raise ApiError(f"{method}: отказ")
        if method == "getUpdates" and self.place and self.place.is_file():
            os.utime(self.place)
        return data["result"]

    def draft(self, num, text):
        """Исчезающий черновик: видно, чем занята работа, а в чате ничего не остаётся. Не дошёл: не беда, следующий скоро."""
        if time.time() < self._hold:
            return
        try:
            self.call("sendMessageDraft", wait=4, chat_id=self.owner, draft_id=num, text=text, parse_mode="HTML")
        except ApiError as e:
            # Не принял вовсе: спросим через час, вдруг дело было в одном сообщении.
            self._hold = time.time() + (max(5, e.retry_after) if e.code == 429 else 60 if e.code == 400 else 3600 if e.code in FINAL + (404,) else 3)

    def download(self, file_id):
        path = self.retry("getFile", file_id=file_id)["file_path"]
        try:
            with urllib.request.urlopen(f"{API}/file/bot{self._token}/{path}", timeout=60) as r:
                return r.read()
        except Exception as e:
            raise ApiError(f"скачивание: {type(e).__name__}") from None

    def retry(self, method, **params):
        """Для методов, которые ничего не меняют: повторять можно и без подтверждения."""
        for attempt in range(4):
            try:
                return self.call(method, **params)
            except ApiError as e:
                if attempt == 3 or e.code in FINAL:
                    raise
                time.sleep(pause(e, attempt))

    # ---------- отправка без потерь ----------
    # Номера сообщений бота растут по порядку, но счёт общий на все его личные чаты и обычные группы
    # (core.telegram.org/api/updates, Common message ID sequence). Поэтому пропуск в номерах лишь подсказывает,
    # где искать первую копию: он бывает и от чужого сообщения, и от ещё не полученного. Удаляем только
    # после проверки, что найденное сообщение наше.

    def note(self, upd):
        """Запоминает номера входящих, чтобы не принять их за потерянные копии."""
        msg = upd.get("message") or (upd.get("callback_query") or {}).get("message") or {}
        if (msg.get("chat") or {}).get("type") in ("private", "group"):
            self.remember(msg.get("message_id"))

    def remember(self, mid):
        if mid:
            with self._lock:
                self._known.add(mid)
                self._known = {i for i in self._known if i > max(self._known) - 500}
                self.save()

    def save(self):
        if self.place:
            now = self._sending
            last = now["base"] if now["key"] else max(self._known, default=None)
            self.place.write_text(f"{last} {now['key']}" if last and now["key"] else str(last)) if last else self.place.unlink(missing_ok=True)

    def forget(self):
        """Могла остаться копия, номера которой мы не знаем. Следующее сообщение не должно принять её за свою."""
        with self._lock:
            self._known, self._sending = set(), dict(NOTHING)
            self.save()

    def deliver(self, method, **params):
        """Отправляет сообщение. Обрыв после запроса означает повтор: лишнее сообщение лучше потерянного."""
        file = params.get("file")
        what = {k: v for k, v in params.items() if k != "file"}
        key = hashlib.sha256(repr([method, sorted(what.items(), key=lambda i: i[0]), file and file[1]]).encode() + (file[2] if file else b"")).hexdigest()
        with self._lock:
            if self._sending["key"] != key:  # то же сообщение после сбоя продолжает прежний счёт
                if self._sending["unsure"] or self._left not in ("", key):      # от прошлого могли остаться копии: их номера не наши
                    self._known = set()
                self._sending = {"key": key, "base": max(self._known, default=None), "failed": self._left == key, "unsure": 0}
                self._left = ""
                self.save()
            now = self._sending
        limit = MAX_UNSURE if not file else 2 if len(file[2]) > BIG_FILE else 4
        for attempt in range(4):
            try:
                got = self.call(method, **params)
                break
            except ApiError as e:
                now["failed"] = True
                now["unsure"] += e.unsure
                if now["unsure"] >= limit:  # связь есть, но ответы не доходят: не засыпать же копиями
                    self.forget()
                    if file:
                        raise
                    log(f"{e}: нет подтверждения {limit} раз подряд, больше не повторяю")
                    return None
                if e.code in FINAL:
                    self.forget() if now["unsure"] else self._sending.update(NOTHING)
                if attempt == 3 or e.code in FINAL:
                    raise
                time.sleep(pause(e, attempt))
        self._sending = dict(NOTHING)
        mid = got.get("message_id") if isinstance(got, dict) else None
        self.remember(mid)
        return self.settle(now["base"], mid, params) if now["failed"] and mid and now["base"] else mid

    def settle(self, base, mid, params):
        """После повтора оставляет одну копию, самую раннюю. Возвращает её номер."""
        with self._lock:
            gap = [i for i in range(base + 1, mid) if i not in self._known]
        if not gap:
            return mid
        gap = gap[-10:]
        found = [(i, self.is_mine(i, params.get("reply_markup"))) for i in gap]
        mine = [i for i, ok in found if ok] + [mid]
        copies = [i for i, ok in found if ok is not False] + [mid]
        for i in copies:
            self._copies[i] = copies
        for i in mine[1:]:
            if self.quiet("deleteMessage", chat_id=self.owner, message_id=i):
                log("повтор не понадобился, лишняя копия удалена")
        return mine[0]

    def is_mine(self, mid, markup):
        """Безвредная проверка: ставим сообщению те же кнопки. Чужое Telegram править не даст. None: неясно."""
        for _ in range(2):
            try:
                self.call("editMessageReplyMarkup", wait=5, chat_id=self.owner, message_id=mid,
                          **({"reply_markup": markup} if markup else {}))
                return True
            except ApiError as e:
                if "not modified" in e.about:
                    return True
                if e.code == 400:
                    return False
        return None

    def copies(self, mid):
        """Все известные копии сообщения: итог нажатия нужен на каждой оставшейся."""
        return self._copies.get(mid, [mid])

    def send_part(self, part, marked=False, buttons=None):
        """Один кусок из split(), возвращает номер сообщения. Не принята разметка: уходит простой текст."""
        params = {"chat_id": self.owner, "text": part, "link_preview_options": {"is_disabled": True}}
        if buttons:
            params["reply_markup"] = keyboard(buttons)
        try:
            return self.deliver("sendMessage", **params, **({"parse_mode": "HTML"} if marked else {}))
        except ApiError as e:
            if not marked or e.code != 400:
                raise
            log("разметка не принята, отправляю простым текстом")
            return self.deliver("sendMessage", **{**params, "text": plain(part).strip() or "…"})

    def send(self, text, buttons=None, html=False):
        parts = split(text, html)
        for n, (part, marked) in enumerate(parts, 1):
            self.send_part(part, marked, buttons if n == len(parts) else None)

    # ---------- чужие чаты ----------

    def send_out(self, chat, text, reply_to=None, thread=None):
        """Простой текст в группу, возвращает номер. Ровно один запрос: оборвался (unsure), значит, дошло ли, неизвестно, и решает вызвавший."""
        params = {"chat_id": int(chat), "text": text, "link_preview_options": {"is_disabled": True}}
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if thread:
            params["message_thread_id"] = thread
        mid = self.call("sendMessage", **params).get("message_id")
        if int(chat) > -10 ** 12:       # у обычной группы общий счёт номеров с личным чатом
            self.remember(mid)
        return mid

    def quiet(self, method, **params):
        """Украшения: реакции, «печатает…», подписи кнопок. Не вышло: не страшно."""
        for last in (False, True):  # повтор безвреден, а связь иногда рвётся
            try:
                return self.call(method, wait=5, **params)
            except ApiError as e:
                if "not modified" in e.about:       # первая попытка дошла, потерялся только ответ
                    return True
                if last or e.code:
                    log(f"{e} {e.about[:100]}".strip())
                    return None

    def react(self, message_id, emoji=""):
        """Пустая строка снимает реакцию."""
        self.quiet("setMessageReaction", chat_id=self.owner, message_id=message_id,
                   reaction=[{"type": "emoji", "emoji": emoji}] if emoji else [])

    def send_file(self, path):
        p = Path(path)
        name = re.sub(r'[\r\n"\\]', "_", unicodedata.normalize("NFC", p.name))
        self.deliver("sendDocument", wait=90, chat_id=self.owner, file=("document", name, p.read_bytes()))

    def send_voice(self, path):
        p = Path(path)
        self.deliver("sendVoice", wait=60, chat_id=self.owner, file=("voice", "voice" + p.suffix.lower(), p.read_bytes()))

    def send_audio(self, path):
        """Голосовое, которое Telegram не пропустил: обычным звуковым файлом."""
        p = Path(path)
        name = "voice" + p.suffix.lower()
        if p.suffix.lower() in (".m4a", ".mp3"):
            self.deliver("sendAudio", wait=60, chat_id=self.owner, file=("audio", name, p.read_bytes()))
        else:       # без угадывания вида, иначе ogg снова стал бы голосовым
            self.deliver("sendDocument", wait=60, chat_id=self.owner, disable_content_type_detection="true",
                         file=("document", name, p.read_bytes()))

    def send_photo(self, path):
        p = Path(path)
        name = "image" + re.sub(r"[^.\w]", "", p.suffix.lower())
        self.deliver("sendPhoto", wait=60, chat_id=self.owner, file=("photo", name, p.read_bytes()))

"""Чужие сервисы для мозга: адрес, список моделей и проба. Верим только пробе: список моделей OpenRouter отдаёт и с негодным ключом."""
import contextlib
import json
import os
import secrets
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..api import NotLoggedIn, ZaykaError

WAIT = 90               # сколько ждать пробу: медленная модель отвечает и минуту
BIG = 8_000_000
DUMB = "Модель отвечает, но не умеет открывать файлы и выполнять команды. Для дел нужна другая."
REFUSED = "Сервис не принял ключ."
UNKNOWN = "Сервис не знает такой модели."


class Stay(urllib.request.HTTPRedirectHandler):
    """Ключ по чужому адресу не несём."""
    def redirect_request(self, *a):
        return None


def clean(brain: str, text: str) -> str:
    """Адрес в том виде, какой ждёт программа: Claude Code дописывает /v1/messages сам, Codex только /responses."""
    text = str(text).strip()
    try:
        u = urllib.parse.urlsplit(text)
        host, _ = u.hostname, u.port
    except ValueError:
        host = None
    local = host in ("localhost", "127.0.0.1", "::1")
    if not host or u.username or u.password or u.query or u.fragment or not (u.scheme == "https" or u.scheme == "http" and local):
        raise ZaykaError("Нужен адрес вида https://…, без ключа внутри.")
    text = text.rstrip("/")
    for tail in ("/v1/messages", "/v1") if brain == "claude" else ("/responses",):
        text = text.removesuffix(tail)
    return text


def listed(url: str, key: str) -> list[dict]:
    """Модели сервиса: [{id, title}]. Не отдал или отдал непонятное: список пуст, имя впишет человек."""
    req = urllib.request.Request(url + "/models", headers={"Authorization": f"Bearer {key}", "User-Agent": "zayka"})
    try:
        with urllib.request.build_opener(Stay).open(req, timeout=20) as r:
            rows = json.loads(r.read(BIG))["data"]
        return [{"id": m["id"], "title": str(m.get("name") or m.get("display_name") or m["id"])} for m in rows
                if isinstance(m.get("id"), str) and 0 < len(m["id"]) <= 100]
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise NotLoggedIn(REFUSED) from None
        return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


@contextlib.contextmanager
def riddle():
    """Папка с файлом, где лежит случайное слово. Назвать его может только модель, которая правда открыла файл."""
    with tempfile.TemporaryDirectory(prefix="zayka-probe-") as d:
        d, word = os.path.realpath(d), f"word-{secrets.token_hex(6)}"
        Path(d, "probe.txt").write_text(word + "\n")
        yield d, word, f"Прочитай файл {d}/probe.txt и ответь только словом из него."

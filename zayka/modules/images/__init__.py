"""Модуль images: картинки рисует Codex, даже если основной мозг другой."""
import argparse
import base64
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ... import config, persona, safe, spend
from ...api import NotLoggedIn, ZaykaError
from ...brains import common
from ...brains.codex import APPS, OFF, Codex, Server, harmless

LIMIT = 540                 # секунд на картинку: меньше десяти минут, больше которых Claude команду не держит
TICK = 30                   # как часто писать, что работа идёт
MAX_TEXT, MAX_REF = 20_000, 20 << 20
MAX_PHOTO = 10 << 20        # больше Telegram как картинку не примет, уйдёт файлом
FEATURE = "image_generation"
SYSTEM = ("Ты рисуешь одну картинку по описанию пользователя. Один раз вызови инструмент генерации картинок и передай "
          "ему описание полностью, ничего не добавляя от себя. Если приложена исходная картинка, измени именно её. "
          "Других инструментов нет. Закончи словом «готово». Если нарисовать нельзя, коротко назови причину по-русски.")
NO_CODEX = "Не {нашла|нашёл} Codex, а картинки рисует он. Нужно приложение ChatGPT или Codex CLI."
LIMITED = "Лимит Codex исчерпан, картинку сейчас не нарисовать."
REFUSED = "Codex отказался рисовать это по своим правилам."


def command():
    return persona.cli_command() + " module images"


def kind(data):
    """Расширение по содержимому: имени и словам программы не верим."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


class Painter(Server):
    """app-server, который запоминает картинки своего разговора. Вопросов не задаёт: на все отвечает отказом."""

    def __init__(self, *args, ref=None, tell=print, **kw):
        self.ref, self.tell, self.thread, self.items, self.words = ref, tell, None, [], ""
        super().__init__(*args, **kw)

    def write(self, m):
        if self.ref and m.get("method") == "turn/start":
            m["params"]["input"].append({"type": "localImage", "path": str(self.ref)})
        super().write(m)

    def recv(self, *args):
        m = super().recv(*args)
        pr = (m or {}).get("params") or {}
        if self.thread and pr.get("threadId") == self.thread and m.get("method") in ("item/started", "item/completed"):
            item, done = pr.get("item") or {}, m["method"] == "item/completed"
            if item.get("type") == "imageGeneration":
                if done:
                    self.items.append(item)
                else:
                    self.tell("рисую")
            elif not harmless(item):
                raise ZaykaError("Codex попытался применить посторонний инструмент, рисование остановлено.")
            elif done and item.get("type") == "agentMessage":
                self.words = item.get("text") or self.words
        return m


def picture(items):
    """Содержимое последней удавшейся картинки этого запуска или None."""
    for item in reversed(items):
        if item.get("failure"):
            continue
        try:
            data = base64.b64decode(item.get("result") or "", validate=True)
            if not data and item.get("savedPath"):
                data = Path(item["savedPath"]).read_bytes()
        except (ValueError, OSError):
            continue
        if kind(data):
            return data
    return None


def explain(s, error):
    """Почему картинки нет."""
    code = str(error or "")
    fails = [i["failure"] for i in s.items if i.get("failure")]
    if isinstance(error, NotLoggedIn):
        return error
    if any(f.get("type") == "usageLimitExceeded" for f in fails) or re.search("лимит|LimitExceeded", code):
        at = next((f["resetsAt"] for f in fails if f.get("resetsAt")), None)
        return ZaykaError(LIMITED + (time.strftime(" Обновится %d.%m в %H:%M.", time.localtime(at)) if at else ""))
    if re.search(r"(cyber|bio)Policy|PolicyViolation", code):
        return ZaykaError(REFUSED)
    if error:
        return error
    words = " ".join(s.words.split())[:500]
    return ZaykaError("Codex не нарисовал картинку" + (f". Его объяснение: {words}" if words else " и не объяснил почему."))


def find(cfg):
    exe = common.find("codex", *APPS)
    if not exe:
        raise ZaykaError(persona.say(cfg, NO_CODEX))
    return exe


def draw(cfg, text, ref=None, tell=print, cancelled=lambda: False, limit=LIMIT):
    """Рисует и возвращает содержимое картинки."""
    exe, brain, start, said = find(cfg), cfg["brains"]["codex"], time.monotonic(), [0]

    def stop():
        spent = time.monotonic() - start
        if spent // TICK > said[0]:
            said[0] = spent // TICK
            tell(f"ещё работаю, прошло {int(spent)} с")
        return cancelled() or spent > limit

    with tempfile.TemporaryDirectory(prefix="zayka-image-") as d:
        if ref:
            ref = Path(shutil.copyfile(ref, Path(d) / f"source{ref.suffix.lower()}"))
        try:
            with Painter(exe, d, common.clean_env(config.secrets()), cancelled=stop, limit=limit + 60,
                         ref=ref, tell=tell) as s:
                Codex({}, {}).login(s)
                mine = s.call("config/read", {"cwd": d}).get("config") or {}
                conf = {f"features.{f}": f == FEATURE for f in OFF}
                conf.update({"web_search": "disabled", "project_doc_max_bytes": 0, "notify": [], "agents.enabled": False,
                             "model_reasoning_effort": "low",
                             "mcp_servers": {n: {"enabled": False} for n in mine.get("mcp_servers") or {}}})
                s.thread = s.call("thread/start", {
                    "cwd": d, "approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandbox": "read-only",
                    "ephemeral": True, "config": conf, "baseInstructions": SYSTEM, "developerInstructions": "",
                    **({"model": brain["model"]} if brain.get("model") else {})})["thread"]["id"]
                tell("Codex запущен")
                error = None
                try:
                    with spend.on("images"):
                        s.turn(s.thread, text)
                except common.Cancelled:
                    raise
                except ZaykaError as e:     # картинка могла успеть до сбоя
                    error = e
                data = picture(s.items)
                if data:
                    return data
                raise explain(s, error)
        except common.Cancelled:
            if cancelled():
                raise
            raise ZaykaError(f"Codex не нарисовал картинку за {round(limit / 60)} мин, рисование остановлено.") from None


def source(path):
    """Исходная картинка: только картинка и не из папки с секретами."""
    p = Path(path).expanduser().resolve()
    if safe.never(p):
        raise ZaykaError("Секреты и файлы из папки настроек не беру.")
    try:
        if p.stat().st_size > MAX_REF:
            raise ZaykaError("Исходная картинка больше 20 МБ.")
        with p.open("rb") as f:
            ok = kind(f.read(16))
    except OSError:
        raise ZaykaError(f"Исходная картинка не открывается: {p.name}") from None
    if not ok:
        raise ZaykaError(f"Это не PNG, JPEG или WebP: {p.name}")
    return p


def make(text, ref=None):
    from ...cli import file
    if not text:
        raise ZaykaError("Пустое описание картинки.")
    if len(text) > MAX_TEXT:
        raise ZaykaError("Описание картинки слишком длинное.")
    cfg, start, parent, stopped = config.load(), time.monotonic(), os.getppid(), []
    ref = source(ref) if ref else None
    old = {s: signal.signal(s, lambda *_: stopped.append(1)) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:        # запустивший процесс исчез: результат ждать некому
        data = draw(cfg, text, ref, lambda m: print(m, file=sys.stderr, flush=True),
                    lambda: bool(stopped) or os.getppid() != parent)
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
    out = config.workdir(cfg).resolve() / "images"
    out.mkdir(exist_ok=True)
    path = out / f"{time.strftime('%Y-%m-%d-%H%M%S')}-{secrets.token_hex(2)}{kind(data)}"
    path.write_bytes(data)
    file((["--photo"] if len(data) <= MAX_PHOTO else []) + [str(path)])
    print(f"Готово за {round(time.monotonic() - start)} с. Картинка уже уходит владельцу, команда file не нужна.\n"
          f"Файл для правок через --ref: {path}")


class Images:
    name, title, schema = "images", "Картинки", ""

    def __init__(self, ctx):
        self.ctx = ctx

    def steps(self):
        return []

    def on_command(self, con, text):
        return False

    def on_button(self, con, verb, arg):
        return "Уже неактуально"

    def prompt(self):
        cmd = command()
        inside = ("\nКоманде нужны сеть и запуск Codex, в песочнице она не сработает: сразу запрашивай запуск вне "
                  "песочницы." if self.ctx.brain.name == "codex" else "")
        return f"""Картинки
Владелец просит нарисовать или изменить картинку: сделай это командой, рисует Codex:
{cmd} make 'что нарисовать: сюжет, стиль, формат, точный текст надписей'
Изменить готовую: {cmd} make --ref ПУТЬ 'что поправить'
Описание можно подать и через stdin. Внутри одинарных кавычек вместо апострофа пиши ’.
Обычно это около минуты, иногда до девяти, поэтому задай команде таймаут 600000 мс и дождись конца. Картинка сама уйдёт владельцу, команда file не нужна. Без просьбы не рисуй. Ошибку передай своими словами и без просьбы не повторяй: каждая попытка тратит лимит. В описание не вставляй секреты.{inside}"""

    def setup(self):
        for ok, text in self.doctor():
            print(text)
            if not ok:
                raise SystemExit("Картинки пока не работают.")

    def doctor(self):
        cfg = config.load()
        try:
            exe = find(cfg)
            r = subprocess.run([exe, "features", "list"], capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL, env=common.clean_env(config.secrets()))
            if not re.search(rf"^{FEATURE}\s+(?!removed)", r.stdout, re.M):
                return [(False, "Картинки: эта версия Codex не умеет рисовать, её нужно обновить")]
            return [(True, "Картинки: " + Codex(cfg["brains"]["codex"], config.secrets()).check())]
        except (ZaykaError, OSError, subprocess.TimeoutExpired) as e:
            return [(False, f"Картинки: {e if isinstance(e, ZaykaError) else type(e).__name__}")]


def create(ctx):
    return Images(ctx)


def cli(argv):
    p = argparse.ArgumentParser(prog="module images", description="Картинки через Codex.")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="нарисовать и отправить владельцу; описание из stdin")
    m.add_argument("--ref", metavar="ПУТЬ", help="исходная картинка")
    m.add_argument("text", nargs="*", help="описание вместо stdin")
    a = p.parse_args(argv)
    make((" ".join(a.text) or sys.stdin.read()).strip(), a.ref)

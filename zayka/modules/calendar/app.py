"""Программа «Зайка Календарь»: собрать на этом Mac и попросить об одном действии.

Доступ к календарю macOS даёт программе, а не Python, поэтому она отдельная и лежит вне версий кода. Доступ держится на
BUNDLE и строке подписи SIGN: сменить их значит заставить каждого человека разрешать всё заново."""
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import plistlib
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ... import config
from ...api import ZaykaError
from ...install import paths

NAME, BUNDLE = "Зайка Календарь", "zayka.calendar"
SIGN = f'-r=designated => identifier "{BUNDLE}"'
SOURCE = Path(__file__).with_name("main.swift")
PLIST = {"CFBundleIdentifier": BUNDLE, "CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": "calendar",
         "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1", "LSMinimumSystemVersion": "14.0", "LSUIElement": True,
         "NSCalendarsFullAccessUsageDescription": "Чтобы помощник мог смотреть твой календарь и ставить в него события."}
WAIT = 25           # секунд на одно действие
WAIT_OWNER = 170    # и на окно, где человек даёт доступ
NOT_STARTED = 5     # open сообщил об ошибке: он ошибается и сам, поэтому ответ всё равно немного ждём
NO_TOOLS = "Для календаря нужны бесплатные инструменты Apple. Открой Терминал, выполни xcode-select --install и повтори."
NO_ACCESS = (f"Не вижу календарь. Открой Системные настройки → Конфиденциальность и безопасность → Календари и дай «{NAME}» "
             "полный доступ.")
TEXTS = {"access": NO_ACCESS, "missing": "Этого события в календаре уже нет.",
         "calendar": "Календаря, в который надо записать, сейчас не видно. Возможно, его учётная запись отключена.",
         "create": "Не получилось создать отдельный календарь рядом с основным."}


class Refused(ZaykaError):
    """Программа ответила отказом: в календаре точно ничего не изменилось."""
    def __init__(self, code, data):
        super().__init__(TEXTS.get(code, "Календарь не смог это сделать."))
        self.code, self.data = code, data


class Unsure(ZaykaError):
    """Ответа нет или он негодный: действие могло и выполниться. Повторять вслепую нельзя."""


def folder():
    return paths.prefix().expanduser().absolute() / "calendar"


def bundle():
    return folder() / f"{NAME}.app"


def fingerprint():
    return hashlib.sha256(SOURCE.read_bytes() + repr((sorted(PLIST.items()), SIGN)).encode()).hexdigest()


def ready():
    try:
        return (folder() / "source").read_text() == fingerprint() and (bundle() / "Contents/MacOS/calendar").is_file()
    except OSError:
        return False


@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def run(*cmd):
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ZaykaError(f"Программа календаря не собралась: {type(e).__name__}. {NO_TOOLS}") from None
    if r.returncode:
        raise ZaykaError(f"Программа календаря не собралась ({Path(cmd[0]).name}). Если инструменты Apple уже стоят, открой Xcode "
                         f"или обнови их. {NO_TOOLS}")


def make(app, *more):
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(PLIST))
    run("/usr/bin/swiftc", "-O", *more, str(SOURCE), "-o", str(app / "Contents/MacOS/calendar"))


def carried():
    """Готовая программа из приложения для Mac, если она собрана из этого же исходника."""
    box = paths.packed("calendar")
    try:
        return box / bundle().name if box and (box / "source").read_text() == fingerprint() else None
    except OSError:
        return None


def build():
    """Берёт готовую или собирает, только если исходник изменился. Прежняя программа остаётся, пока новая не готова."""
    if ready():
        return
    got = carried()
    # Без инструментов /usr/bin/swiftc лишь открыл бы окно установки, поэтому сначала спрашиваем о них.
    try:
        tools = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        tools = False
    if not got and (not tools or not os.access("/usr/bin/swiftc", os.X_OK)):
        raise ZaykaError(NO_TOOLS)
    with locked(folder() / "build.lock"):
        if ready():
            return
        tmp = Path(tempfile.mkdtemp(dir=folder(), prefix=".build-"))
        try:
            app = tmp / bundle().name
            if got:
                shutil.copytree(got, app, symlinks=True)
            else:
                make(app)
                run("/usr/bin/codesign", "--force", "--sign", "-", "--identifier", BUNDLE, SIGN, str(app))
            (folder() / "source").unlink(missing_ok=True)
            if bundle().exists():
                os.replace(bundle(), tmp / "old")
            os.replace(app, bundle())
            (folder() / "source").write_text(fingerprint())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def launch(ask, answer):
    """Через LaunchServices: тогда доступ спрашивают у программы, а не у того, кто её запустил. True: open не жаловался."""
    try:
        return subprocess.run(["/usr/bin/open", "-g", "-n", str(bundle()), "--args", str(ask), str(answer)], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=WAIT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def call(op, **data):
    """Одно действие. Ждём файл с ответом, а не код выхода: open на быстрой программе ошибается."""
    build()
    io, wait = config.home().expanduser().absolute() / "calendar", WAIT_OWNER if op == "request" else WAIT
    io.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=io, prefix="ask-", ignore_cleanup_errors=True) as d:     # права 700; нет папки, нет и запроса
        nonce, ask, answer = secrets.token_hex(16), Path(d) / "ask.json", Path(d) / "answer.json"
        until = time.time() + wait
        config.write_private(ask, json.dumps({**data, "op": op, "nonce": nonce, "until": until}, ensure_ascii=False))
        end = until + 1 if launch(ask, answer) else min(until, time.time() + NOT_STARTED)
        while not answer.exists() and time.time() < end:
            time.sleep(.05)
        try:
            got = json.loads(answer.read_text())
        except (OSError, ValueError):
            got = None
    if not isinstance(got, dict) or got.get("nonce") != nonce:
        raise Unsure("Программа календаря не ответила как надо.")
    if "error" in got:
        raise Refused(str(got["error"]), got)
    return got


def status():
    return call("status").get("access")


def available():
    """Предлагать ли модуль при установке."""
    return platform.system() == "Darwin" and int((platform.mac_ver()[0] or "0").split(".")[0]) >= 14

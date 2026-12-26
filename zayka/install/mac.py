"""Приложение для Mac: предложить тем, у кого его нет, и тихо скачать новую версию тем, у кого есть.

Приложение идёт следом за ядром: не новее его, поэтому отдельно о нём не спрашиваем. Скачанное берём, только если оно подписано
нашим сертификатом и проверено Apple. Заменяет себя само приложение (Swap.swift): чужой программе macOS менять его не даёт.
"""
import contextlib
import os
import platform
import plistlib
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from .. import news, persona, store
from ..api import ZaykaError
from . import paths, update

NAME, ID, TEAM = "Зайка.app", "zayka.app", "VS55MFB6KS"
SIGNED = f'=anchor apple generic and identifier "{ID}" and certificate leaf[subject.OU] = "{TEAM}" and notarized'
EVERY, AGAIN = 86_400, 3600
MOST = 600 * 2**20
SYSTEM = 26                 # с какой macOS работает
PLACES = (Path("/Applications"), Path.home() / "Applications")
TEXTS = {
    "offer": ("<b>У меня появилось приложение для Mac</b>\nВ нём видно память, дела и настройки, а ещё со мной можно говорить голосом. "
              "Всё, что я помню, останется на месте. Переписка здесь тоже продолжит работать.\n\nПоставить?",
              "<b>I now have a Mac app</b>\nIt shows my memory, tasks and settings, and lets you talk to me by voice. Everything I remember stays. "
              "This chat keeps working too.\n\nInstall it?"),
    "yes": ("Поставить", "Install"), "no": ("Не надо", "No thanks"),
    "going": ("Скачиваю", "Downloading"), "fine": ("Хорошо. Скачать можно и потом, на GitHub", "OK. You can get it later on GitHub"),
    "done": ("<b>Приложение готово</b>\nЛежит в «Программах» и уже открывается на Mac. Обновляться будет само, вместе со мной.",
             "<b>The app is ready</b>\nIt is in Applications and is opening on your Mac. It will update by itself, together with me."),
    "failed": ("<b>Поставить приложение не вышло</b>\n{why}", "<b>Could not install the app</b>\n{why}"), "retry": ("Ещё раз", "Try again"),
}


def t(cfg, key, **kw):
    return persona.pick(cfg, TEXTS[key], **kw)


def fits():
    return platform.machine() == "arm64" and int((platform.mac_ver()[0] or "0").split(".")[0]) >= SYSTEM


def about(app):
    """Версия, если это и правда наше приложение."""
    try:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""
    return info.get("CFBundleShortVersionString", "") if info.get("CFBundleIdentifier") == ID else ""


def here():
    """Поставленное приложение или None."""
    return next((p / NAME for p in PLACES if about(p / NAME)), None)


def ready():
    """Скачанное и проверенное, ждёт замены."""
    return paths.prefix() / "app" / NAME


def newer(a, b):
    return update.key(a) > update.key(b)


def run(*args, **kw):
    return subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=300, **kw)


def genuine(app, version):
    if about(app) != version or run("/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", SIGNED, str(app)).returncode:
        raise ZaykaError("Подпись приложения не сошлась, поэтому ставить его не буду." if about(app) == version else "В выпуске лежит другая версия.")


def download(url, to):
    if not url.startswith(update.source().removesuffix(".git").rstrip("/") + "/releases/download/"):
        raise ZaykaError("Приложение лежит не там, где должно.")
    size = 0
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "zayka"}), timeout=60) as r, open(to, "wb") as f:
        while part := r.read(2**20):
            size += len(part)
            if size > MOST:
                raise ZaykaError("Файл приложения слишком большой.")
            f.write(part)


def fetch(pack):
    """Скачать, проверить и положить в ready(). Недокачанное там никогда не окажется."""
    root = ready().parent
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob(".new-*"):     # осталось от прошлого обрыва
        shutil.rmtree(old, ignore_errors=True)
    tmp = Path(tempfile.mkdtemp(dir=root, prefix=".new-"))
    disk = tmp / "disk"
    try:
        download(pack["url"], tmp / "a.dmg")
        disk.mkdir()
        if run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(disk), str(tmp / "a.dmg")).returncode:
            raise ZaykaError("Скачанный файл не открылся.")
        try:
            genuine(disk / NAME, pack["version"])
            if run("/usr/bin/ditto", str(disk / NAME), str(tmp / NAME)).returncode:
                raise ZaykaError("На диске не хватило места.")
        finally:
            run("/usr/bin/hdiutil", "detach", "-force", str(disk))
        genuine(tmp / NAME, pack["version"])
        shutil.rmtree(ready(), ignore_errors=True)
        os.replace(tmp / NAME, ready())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ZaykaError("Не получилось скачать. Проверь интернет и место на диске.") from e
    finally:
        if not os.path.ismount(disk):
            shutil.rmtree(tmp, ignore_errors=True)


def put():
    """Первая установка: на пустое место, чужого не трогаем."""
    for place in PLACES:
        with contextlib.suppress(OSError):
            place.mkdir(exist_ok=True)
            if (place / NAME).exists():
                raise ZaykaError("В «Программах» уже лежит что-то с таким именем.")
            tmp = Path(tempfile.mkdtemp(dir=place, prefix=".zayka-"))
            try:
                if run("/usr/bin/ditto", str(ready()), str(tmp / NAME)).returncode:
                    raise ZaykaError("На диске не хватило места.")
                os.rename(tmp / NAME, place / NAME)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(ready(), ignore_errors=True)
            run("/usr/bin/open", str(place / NAME))
            return
    raise ZaykaError("Нет доступа к папке «Программы».")


def pack_of(con, core):
    """Приложение не новее ядра."""
    pack = store.get(con, "app:out") or {}
    return pack if pack.get("url") and not newer(pack["version"], core) else None


def step(con, cfg):
    root = news.running()
    if not root or not fits():
        return
    now, core = time.time(), paths.version(root)
    if now >= store.get(con, "app:next", 0) or store.get(con, "app:core") != core:     # раз в день и сразу после обновления ядра
        said = news.told(update.source())
        with con:
            store.put(con, "app:next", now + (EVERY if said else AGAIN))
            store.put(con, "app:core", core)
            if said:
                store.put(con, "app:out", news.package(said))
    app, pack = here(), pack_of(con, core)
    if app:
        if ready().exists() and not newer(about(ready()), about(app)):      # уже поставлено
            shutil.rmtree(ready(), ignore_errors=True)
        if pack and newer(pack["version"], about(app)) and about(ready()) != pack["version"] and now >= store.get(con, "app:rest", 0):
            with con:
                store.put(con, "app:rest", now + AGAIN * 6)
            fetch(pack)
        return
    if not pack:
        return
    if store.get(con, "app:want"):
        with con:
            store.put(con, "app:want", False)
        try:
            if about(ready()) != pack["version"]:
                fetch(pack)
            put()
        except ZaykaError as e:
            with con:
                store.notify(con, t(cfg, "failed", why=str(e)), [[t(cfg, "retry"), "u:app:yes"], [t(cfg, "no"), "u:app:no"]], html=True)
        else:
            with con:
                store.notify(con, t(cfg, "done"), html=True)
    elif not store.get(con, "app:offered") and not news.quiet(now) and not store.get(con, "hello"):
        with con:
            store.put(con, "app:offered", True)
            store.notify(con, t(cfg, "offer"), [[t(cfg, "yes"), "u:app:yes"], [t(cfg, "no"), "u:app:no"]], html=True)


def press(con, cfg, answer):
    """Внутри транзакции ядра."""
    if answer == "yes" and not here():
        store.put(con, "app:want", True)
        return t(cfg, "going")
    return t(cfg, "fine") if answer == "no" else None


def waiting(app):
    """Готовая замена новее открытого приложения."""
    v = about(ready())
    return {"version": v, "path": str(ready())} if v and newer(v, app) else None

"""Где лежит код и как понять, что запущена служба."""
import fcntl
import os
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path


def prefix() -> Path:
    return Path(os.environ.get("ZAYKA_PREFIX") or Path.home() / ".local/share/zayka")


def current() -> Path:
    return prefix() / "current"


def installed():
    """Папка включённой версии или None."""
    return current().resolve() if (current() / "zayka/__init__.py").exists() else None


def packed(name):
    """Что приложение для Mac приносит рядом со своим Python: сначала копия, с которой работаем, потом само приложение."""
    from . import mac
    app = mac.here()
    places = [Path(sys.executable).parents[1], *([app / "Contents/Resources/python"] if app else [])]
    return next((p / name for p in places if (p / name).exists()), None)


def version(root) -> str:
    """Версия из файла. Код при этом не выполняется."""
    try:
        m = re.search(r'^__version__ = "([^"]+)"', (Path(root) / "zayka/__init__.py").read_text(), re.M)
    except OSError:
        return ""
    return m[1] if m else ""


def python() -> str:
    """Python, выбранный при установке."""
    try:
        got = (prefix() / "python").read_text().strip()
    except OSError:
        got = ""
    return got if got and os.access(got, os.X_OK) else sys.executable


def link(target: Path) -> None:
    """Переключить current одним неделимым действием: промежуточного состояния нет."""
    d = tempfile.mkdtemp(dir=prefix(), prefix=".link-")
    try:
        os.symlink(target, f"{d}/current")
        os.replace(f"{d}/current", current())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def locked(path) -> bool:
    """Держит ли кто-то flock. Только смотрим: сами замок не берём, поэтому запуску не мешаем."""
    try:
        with open(path) as f:
            ask = struct.pack("qqihh", 0, 0, 0, fcntl.F_RDLCK, 0)
            return struct.unpack("qqihh", fcntl.fcntl(f, fcntl.F_GETLK, ask))[3] != fcntl.F_UNLCK
    except FileNotFoundError:
        return False

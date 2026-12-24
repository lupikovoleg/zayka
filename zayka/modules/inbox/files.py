"""Сохранение файлов от посторонних: только внутрь рабочей папки, без права запуска и с отметкой карантина macOS.

Файлы не открываем и не распаковываем. Имя выбирает отправитель, поэтому верить ему нельзя."""
import contextlib
import ctypes
import os
import re
import sys
import time
import unicodedata
import uuid
from pathlib import Path

from ... import config

MB = 1 << 20
MAX_FILE, MAX_TOTAL, MAX_COUNT = 50 * MB, 200 * MB, 20
# Такие файлы Claude Code и Codex сами читают как указания владельца.
ORDERS = re.compile(r"(?i)(?:claude|agents|gemini|memory|skill)\b.*\.md$")


class Refused(Exception):
    """Причина, по которой файл не сохранён. Её можно показать."""


def safe_name(raw, fallback):
    """Обычное имя без путей, невидимых знаков и всего, что оболочка поняла бы по-своему."""
    def one(text):
        text = unicodedata.normalize("NFC", str(text or ""))
        text = "".join(" " if c.isspace() else c for c in text if c.isspace() or unicodedata.category(c)[0] != "C")
        text = re.sub(r"[^\w .,()+@№-]", "_", text)
        text = " ".join(re.sub(r"\.{2,}", ".", text).split()).strip(" .")
        return re.sub(r"^[-_ .]+", "", text)
    name = one(raw) or one(fallback) or "file"
    stem, dot, ext = name.rpartition(".")
    if not dot or not re.fullmatch(r"\w{1,10}", ext):
        stem, ext = name, ""
    name = stem[:80].rstrip(" .") + (f".{ext}" if ext else "")      # 80 букв: с запасом меньше 255 байт
    return f"file-{name}" if ORDERS.match(name) else name


def target(folder=""):
    """Папка для файлов, готовая к записи. Только внутри рабочей и не скрытая."""
    top = config.workdir(config.load()).resolve()
    path = (top / Path(folder or "files").expanduser()).resolve()
    if not path.is_relative_to(top) or path.is_relative_to(config.home().resolve()) \
            or any(p.startswith(".") for p in path.relative_to(top).parts):
        sys.exit(f"папка должна быть внутри рабочей: {top}")
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as e:
        sys.exit(f"папка не создаётся: {type(e).__name__}")
    return path


def quarantine(fd):
    """Отметка «скачано из сети»: перед первым открытием macOS предупредит и проверит файл."""
    if sys.platform != "darwin":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.fsetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    value = f"0081;{int(time.time()):08x};Zayka;{str(uuid.uuid4()).upper()}".encode()
    if libc.fsetxattr(fd, b"com.apple.quarantine", value, len(value), 0, 0):
        raise Refused("не ставится отметка карантина")


class Limited:
    """Файл на запись, который не вырастет больше положенного, что бы ни обещал отправитель."""

    def __init__(self, f, limit, path):
        self.f, self.limit, self.path, self.size = f, limit, path, 0

    def write(self, data):
        self.size += len(data)
        if self.size > self.limit:
            raise Refused(too_big())
        return self.f.write(data)

    def tell(self):
        return self.size

    def flush(self):
        self.f.flush()


def too_big():
    return f"больше {MAX_FILE // MB} МБ или исчерпан общий предел {MAX_TOTAL // MB} МБ"


class Saver:
    def __init__(self, folder, most=0):
        self.folder, self.left, self.count, self.most = folder, MAX_TOTAL, 0, most or MAX_COUNT
        self.dir = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.dir)

    def create(self, name):
        """Только новый файл: чужое вложение не заменит то, что уже лежит, и не пройдёт по ссылке."""
        stem, ext = os.path.splitext(name)
        for n in range(1, 1000):
            now = name if n == 1 else f"{stem} ({n}){ext}"
            try:
                return now, os.open(now, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.dir)
            except FileExistsError:
                continue
        raise Refused("слишком много файлов с таким именем")

    @contextlib.contextmanager
    def new(self, raw, fallback, size=None):
        """Даёт Limited. size: обещанный размер. При любом сбое недописанный файл удаляется."""
        if self.count >= self.most:
            raise Refused(f"за раз сохраняю не больше {self.most} файлов")
        limit = min(MAX_FILE, self.left)
        if size and size > limit:
            raise Refused(too_big())
        name, fd = self.create(safe_name(raw, fallback))
        try:
            with os.fdopen(fd, "wb") as f:
                quarantine(f.fileno())
                out = Limited(f, limit, self.folder / name)
                yield out
            if size and out.size != size:
                raise Refused("скачался не целиком")
        except BaseException:
            os.unlink(name, dir_fd=self.dir)
            raise
        self.count += 1
        self.left -= out.size

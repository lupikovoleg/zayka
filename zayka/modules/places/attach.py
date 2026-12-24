"""Чужое вложение превращается в картинку или текст для think. Без базы и сети.

Файл прислал посторонний. Вид определяем только по содержимому, имени не верим: ни в команду, ни в путь оно не попадает.
Картинки, PDF и Word открывают программы macOS в песочнице: читать можно системные библиотеки и свою временную папку,
писать только в неё, сети и других программ нет, системная служба одна, для HEIC. Память, время и размер вывода ограничены."""
import ctypes
import io
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from ... import voice

MAX = 20_000_000
CHARS = 12_000                      # больше в think не отдаём
SIDE, HEAVY = 1568, 3_500_000       # до такого размера картинку модель берёт как есть
PIXELS = 64_000_000                 # снимок 48 Мп проходит, бомба нет
UNPACKED, ENTRIES = 60_000_000, 2000        # что может оказаться внутри docx и odt
MEMORY, SECONDS, OUTPUT = 1_000_000_000, 20, 40_000_000     # пределы одной программы

SIPS, TEXTUTIL, OSASCRIPT = "/usr/bin/sips", "/usr/bin/textutil", "/usr/bin/osascript"
PROFILE = """(version 1)(deny default)
(allow process-exec (literal (param "EXE")))
(allow sysctl-read)(allow file-read-metadata)
(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom") (literal (param "EXE"))
  (subpath "/System/Library") (subpath "/System/Volumes/Preboot/Cryptexes") (subpath "/System/Cryptexes") (subpath "/usr/lib")
  (subpath "/usr/share") (subpath "/Library/Apple") (subpath "/Library/Fonts") (subpath "/private/var/db/dyld")
  (subpath "/private/var/db/timezone"))
(allow file-write* (literal "/dev/null"))
(allow file-read* file-write* (subpath (param "DIR")))"""
# HEIC разбирает отдельная служба macOS, у неё своя песочница. Без этих двух строк sips молча отдаёт чёрную картинку.
DECODER = """(allow mach-lookup (xpc-service-name "com.apple.coremedia.videodecoder"))
(allow iokit-open (iokit-user-client-class "IOSurfaceRootUserClient"))"""
LIMITS = 'ulimit -c 0 && ulimit -t "$1" && ulimit -f "$2" || exit 99; shift 2; exec "$@"'
PDF = """function run(a) {
  ObjC.import('PDFKit');
  var d = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(a[0])), s = '', most = Number(a[1]);
  if (d.isNil()) return 'bad';
  if (d.isLocked) return 'locked';
  for (var i = 0; i < d.pageCount && s.length <= most; i++) {
    var t = d.pageAtIndex(i).string;
    if (!t.isNil()) s += ObjC.unwrap(t).slice(0, most + 1).trim() + '\\n\\n';
  }
  return 'text' + s;
}"""


class Problem(Exception):
    """Фраза для человека в группе."""


OTHER = "Такой файл мне не открыть. Подойдут картинка, голосовое, текст, PDF или Word."
BROKEN = "Файл не открылся: похоже, он повреждён."
BIG = "Файл слишком большой, мой предел 20 МБ."
LOCKED = "Файл под паролем, его не открыть."
ZIP = "Архивы я не открываю. Пришлите нужный файл отдельно."
VIDEO = "Видео я не смотрю. Пришлите снимок экрана или голосовое."
TABLE = "Таблицы Excel я не открываю. Пришлите в CSV или снимком экрана."
SLIDES = "Презентации я не открываю. Пришлите в PDF."
PICTURE = "Картинка не открылась. Пришлите её в JPEG или PNG."


def read(kind, name, data, cfg) -> dict:
    """Один ключ из трёх: image (bytes), text (с cut, если обрезан) или problem (фраза человеку). kind: photo, voice или file.
    name есть в договоре, но это чужие слова, и здесь они не нужны."""
    try:
        if not data:
            raise Problem("Файл пустой.")
        if len(data) > MAX:
            raise Problem(BIG)
        what = "sound" if kind == "voice" else sniff(data)
        if kind == "photo" and what not in IMAGES:
            raise Problem(PICTURE)
        if what in IMAGES:
            return {"image": picture(data, what, kind == "photo")}
        return cut({"sound": lambda: speech(data, cfg), "pdf": lambda: pdf(data), "text": lambda: decode(data)}.get(
            what, lambda: word(data, what))())
    except Problem as e:
        return {"problem": str(e)}
    except Exception:       # разбираем чужое: любой сбой означает одно, а подробности группе не нужны
        return {"problem": BROKEN}


def cut(text):
    text = re.sub(r"\r\n?|[\f\v\u2028\u2029]", "\n", text)
    text = re.sub(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ud800-\udfff]", "", text).strip()
    if not text:
        raise Problem("В файле нет текста.")
    return {"text": text[:CHARS].rstrip(), "cut": True} if len(text) > CHARS else {"text": text}


# ---------- вид по содержимому ----------

IMAGES = ("png", "jpeg", "gif", "webp", "heic")
HEIC = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif")


def sniff(data):
    """Вид файла или Problem, если такое не берём."""
    head, brand = data[:16], data[8:12]
    for start, what in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif"), (b"{\\rtf", "rtf"),
                        (b"OggS", "sound"), (b"ID3", "sound"), (b"fLaC", "sound"), (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (b"\xd0\xcf\x11\xe0", "ole")):
        if head.startswith(start):
            return {"zip": zipped, "ole": old}.get(what, lambda _: what)(data)
    if head[:4] == b"RIFF":
        if brand in (b"WEBP", b"WAVE"):
            return "webp" if brand == b"WEBP" else "sound"
        raise Problem(VIDEO)
    if head[4:8] == b"ftyp":
        if brand in HEIC:
            return "heic"
        if brand in (b"M4A ", b"M4B "):
            return "sound"
        raise Problem(VIDEO)
    if head[:4] == b"\x1aE\xdf\xa3":
        raise Problem(VIDEO)
    if head.startswith((b"Rar!", b"7z\xbc\xaf", b"\x1f\x8b", b"BZh", b"\xfd7zXZ", b"(\xb5/\xfd")) or data[257:262] == b"ustar":
        raise Problem(ZIP)
    if data[:1024].lstrip(b"\xef\xbb\xbf \t\r\n\0").startswith(b"%PDF-"):
        return "pdf"
    if head[:1] == b"\xff" and head[1] in (0xfb, 0xf3, 0xf2, 0xfa):     # mp3 без заголовка. FF FE: это UTF-16
        return "sound"
    return "text"


def zipped(data):
    """docx и odt тоже архивы. Размерам в оглавлении не верим: распаковываем вхолостую и считаем."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = z.infolist()
            names = {f.filename for f in files}
            if "xl/workbook.xml" in names or "xl/workbook.bin" in names:
                raise Problem(TABLE)
            if "ppt/presentation.xml" in names:
                raise Problem(SLIDES)
            if "word/document.xml" in names:
                what = "docx"
            elif "mimetype" in names and "content.xml" in names:
                with z.open("mimetype") as f:
                    mime = f.read(100)
                if b"spreadsheet" in mime:
                    raise Problem(TABLE)
                if b"opendocument.text" not in mime:
                    raise Problem(OTHER)
                what = "odt"
            else:
                raise Problem(ZIP)
            if any(f.flag_bits & 1 for f in files):
                raise Problem(LOCKED)
            left = UNPACKED
            if len(files) > ENTRIES or sum(f.file_size for f in files) > left:
                raise Problem("Внутри документа слишком много всего, такой я не открываю.")
            for f in files:
                with z.open(f) as src:
                    while chunk := src.read(1 << 16):
                        left -= len(chunk)
                        if left < 0:
                            raise Problem("Внутри документа слишком много всего, такой я не открываю.")
            return what
    except (zipfile.BadZipFile, NotImplementedError, EOFError):
        raise Problem(BROKEN) from None


def old(data):
    """Старые файлы Office различаются только именами потоков внутри."""
    has = lambda name: name.encode("utf-16-le") in data
    if has("EncryptedPackage"):
        raise Problem(LOCKED)
    if has("WordDocument"):
        return "doc"
    raise Problem(TABLE if has("Workbook") else SLIDES if has("PowerPoint Document") else OTHER)


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", "replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1251")
            except UnicodeDecodeError:
                raise Problem(OTHER) from None
            # В cp1251 читается почти любой мусор. Русский текст узнаём по тому, что вне ASCII там в основном буквы.
            strange = re.findall(r"[^\x00-\x7f]", text)
            if sum(bool(re.match(r"[А-Яа-яЁёІіЇїЄєҐґЎў«»—–…№“”„’\xa0]", c)) for c in strange) < .9 * len(strange):
                raise Problem(OTHER) from None
    if "\0" in text or len(re.findall(r"[\x01-\x08\x0e-\x1a\x1c-\x1f\ufffd]", text)) > len(text) / 200:
        raise Problem(OTHER)
    return text


# ---------- песочница ----------

def footprint(pid):
    """Память процесса в байтах, 0: не узнать. Свой предел памяти macOS процессу поставить не даёт, поэтому смотрим сами."""
    buf = (ctypes.c_uint64 * 64)()
    ok = ctypes.CDLL(None).proc_pid_rusage(pid, 2, ctypes.byref(buf)) == 0
    return buf[9] if ok else 0      # rusage_info_v2: 16 байт номера, затем восьмым ri_phys_footprint


def run(exe, args, folder, seconds=SECONDS, memory=MEMORY, more=""):
    """Вывод программы в песочнице. Problem, если она не справилась. folder: её временная папка, других она не видит.
    more: добавка к профилю."""
    folder = os.path.realpath(folder)
    env = {"PATH": "/usr/bin:/bin", "HOME": folder, "CFFIXED_USER_HOME": folder, "TMPDIR": folder, "LANG": "en_US.UTF-8"}
    cmd = ["/bin/sh", "-c", LIMITS, "sh", str(seconds), str(OUTPUT // 512), "/usr/bin/sandbox-exec", "-D", f"EXE={exe}", "-D", f"DIR={folder}",
           "-p", PROFILE + more, exe, *args]
    with tempfile.TemporaryFile() as out:       # не в folder: туда пишет чужой разбор
        p = subprocess.Popen(cmd, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
        end = time.monotonic() + seconds
        try:
            while True:
                try:
                    p.wait(.02)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > end or footprint(p.pid) > memory:
                        raise Problem("Файл слишком тяжёлый, разобрать его не вышло.") from None
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)    # порождать процессы профиль не даёт, он здесь один
                p.wait()
        if p.returncode:
            raise Problem(BROKEN)
        out.seek(0)
        return out.read(OUTPUT).decode("utf-8", "replace")


def take(path):
    """Файл, который сделала программа в песочнице. Вместо него могла появиться ссылка на личный файл: такое не читаем."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > OUTPUT:
            raise Problem(BROKEN)
        return f.read()


# ---------- разбор ----------

def picture(data, what, sent):
    """sent: фото, которое Telegram уже пересжал сам. Небольшое отдаём как есть, остальное перекодируем."""
    with tempfile.TemporaryDirectory(prefix="zayka-attach-") as d:
        src, plain, out = (str(Path(d) / n) for n in ("in", "plain.bmp", "out"))
        Path(src).write_bytes(data)
        try:
            size = [int(x) for x in re.findall(r"^ *pixel(?:Width|Height): (\d+)$", run(SIPS, ["-g", "pixelWidth", "-g", "pixelHeight", src], d), re.M)]
            if len(size) != 2 or min(size) < 1:
                raise Problem(PICTURE)
            if size[0] * size[1] > PIXELS:
                raise Problem("Картинка слишком большая. Пришлите поменьше.")
            if sent and what in ("jpeg", "png", "webp") and max(size) <= SIDE and len(data) <= HEAVY:
                return data
            # Через BMP: снимок поворачивается как надо, а место съёмки и прочие скрытые данные пропадают.
            run(SIPS, ["-s", "format", "bmp", *(["-Z", str(SIDE)] if max(size) > SIDE else []), src, "--out", plain], d,
                more=DECODER if what == "heic" else "")
            if what == "heic" and len(set(take(plain)[200:])) < 3:      # служба не ответила, картинка вышла пустой
                raise Problem(PICTURE)
            for form in (["jpeg"] if what in ("jpeg", "heic") else ["png", "jpeg"]):
                run(SIPS, ["-s", "format", form, plain, "--out", out], d)
                if len(got := take(out)) <= HEAVY:
                    return got
        except (Problem, OSError) as e:
            raise Problem(PICTURE if str(e) == BROKEN or isinstance(e, OSError) else str(e)) from None
    raise Problem(PICTURE)


def pdf(data):
    with tempfile.TemporaryDirectory(prefix="zayka-attach-") as d:
        (Path(d) / "in.pdf").write_bytes(data)
        got = run(OSASCRIPT, ["-l", "JavaScript", "-e", PDF, os.path.join(os.path.realpath(d), "in.pdf"), str(CHARS)], d)
    if got.strip() == "locked":
        raise Problem(LOCKED)
    if not got.startswith("text"):
        raise Problem(BROKEN)
    if not got[4:].strip():
        raise Problem("В этом PDF нет текста, похоже на скан. Пришлите нужную страницу картинкой.")
    return got[4:]


def word(data, what):
    """what: docx, doc, rtf или odt."""
    with tempfile.TemporaryDirectory(prefix="zayka-attach-") as d:
        (Path(d) / "in").write_bytes(data)
        return run(TEXTUTIL, ["-convert", "txt", "-format", what, "-encoding", "UTF-8", "-stdout", "in"], d)


def speech(data, cfg):
    """Подсказку распознаванию убираем: в ней личные слова владельца, а она иногда попадает в текст."""
    try:
        text = voice.transcribe(data, {**cfg, "voice": {**(cfg.get("voice") or {}), "hint": ""}})
    except subprocess.TimeoutExpired:
        raise Problem("Запись слишком длинная.") from None
    except Exception:       # например, нет whisper: чего не хватает, посторонним знать незачем
        raise Problem("Запись распознать не вышло. Напишите, пожалуйста, текстом.") from None
    if not text.strip():
        raise Problem("Речи в записи не слышно.")
    return text

"""Чтение журналов Claude Code и Codex. Только чтение, построчно, без загрузки файла в память."""
import json
import os
import re
import shutil
import stat
import subprocess
import time
from collections import namedtuple
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    from compression import zstd  # Python 3.14+
except ImportError:
    zstd = None

from .redact import redact

MAX_LINE = 16 << 20   # длиннее бывают только вложенные картинки
HEAD = 60             # столько строк хватает на папку и первую реплику
TAIL = 64 << 10       # название Claude дописывает в конец
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
SERVICE = ("<environment_context", "<user_instructions", "<permissions", "<turn_aborted", "<local-command", "<command-",
           "<task-notification", "<bash-", "<INSTRUCTIONS", "# AGENTS.md instructions", "<recommended_plugins",
           "<skill", "<app-context", "<subagent_notification")
REMINDER = re.compile(r"<system-reminder[^>]*>.*?</system-reminder[^>]*>", re.S)

File = namedtuple("File", "mtime source id path root aux")   # aux: журнал субагента
Message = namedtuple("Message", "line role time text")       # role: человек, ответ, действие, сводка
Info = namedtuple("Info", "title folder aux")


class Unreadable(Exception):
    pass


# ---------- поиск файлов ----------

def files(roots):
    """Все журналы, свежие первыми. Ссылки не открываем вовсе: за ними может быть что угодно."""
    out = []
    for source, root in roots.items():
        root = os.path.realpath(os.path.expanduser(root))
        stack = [(root, 0)]
        while stack:
            folder, depth = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append((e.path, depth + 1))
                        continue
                    if not e.name.endswith((".jsonl", ".jsonl.zst")) or not e.is_file(follow_symlinks=False):
                        continue
                    stem, st = e.name.removesuffix(".zst").removesuffix(".jsonl"), e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if source == "codex":
                    m = UUID.search(stem)
                    stem = m[0] if m else stem
                out.append(File(st.st_mtime, source, stem, e.path, root, source == "claude" and depth != 1))
    out.sort(key=lambda f: (-f.mtime, f.path))
    return out


def resolve(all_files, ident):
    """id только сравнивается с найденными файлами, путь из него не строится."""
    source, _, name = ident.partition(":")
    if not name:
        source, name = "", ident
    if len(name) < 8:
        return []
    same = [f for f in all_files if f.id == name and source in ("", f.source)]
    if same:
        return same[:1]  # свежий из одноимённых
    found = {}
    for f in all_files:
        if f.id.startswith(name) and source in ("", f.source):
            found.setdefault((f.source, f.id), f)
    return list(found.values())


# ---------- чтение ----------

def zstd_exe():
    return shutil.which("zstd", path=os.pathsep.join((os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin")))


def can_unpack():
    return bool(zstd or zstd_exe())


@contextmanager
def opened(f):
    """Файл открывается только внутри своей папки и только обычный."""
    if not os.path.realpath(f.path).startswith(f.root + os.sep):
        raise Unreadable("файл вне папки диалогов")
    raw = open(os.open(f.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=1 << 20)
    proc = None
    try:
        if not stat.S_ISREG(os.fstat(raw.fileno()).st_mode):
            raise Unreadable("не обычный файл")
        if not f.path.endswith(".zst"):
            yield raw
        elif zstd:
            with zstd.open(raw) as z:
                yield z
        elif exe := zstd_exe():
            proc = subprocess.Popen([exe, "-dcq"], stdin=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            yield proc.stdout
            if proc.stdout.read(1) == b"" and proc.wait():
                raise Unreadable("архив повреждён")
        else:
            raise Unreadable("нечем распаковать .zst")
    finally:
        if proc:
            proc.kill()
            proc.stdout.close()
            proc.wait()
        raw.close()


def lines(stream, stats):
    """(номер, строка). Слишком длинные пропускаются кусками, не занимая память."""
    n = 0
    try:
        while line := stream.readline(MAX_LINE):
            n += 1
            if len(line) == MAX_LINE and not line.endswith(b"\n"):
                stats["long"] += 1
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE)
                continue
            yield n, line
    except Exception as e:  # оборванный или битый архив: прочитанное остаётся
        if not isinstance(e, (EOFError, OSError, ValueError)) and type(e).__name__ != "ZstdError":
            raise
        stats["broken"] += 1


def counters():
    return {"bad": 0, "long": 0, "broken": 0}


def when(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError, OverflowError):
        return ""


def texts(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)
                     and b.get("type") in ("text", "input_text", "output_text"))


def action(name, args):
    """Вызов инструмента одной строкой: у команд важна сама команда."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            pass
    if isinstance(args, dict):
        args = next((args[k] for k in ("command", "cmd", "file_path", "path", "url", "query", "pattern", "description")
                     if args.get(k)), args)
    body = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    body = " ".join(redact(body[:20000]).split())
    return f"{name or 'инструмент'}: {body[:160]}{'…' if len(body) > 160 else ''}"


def parse(source, o):
    """Запись журнала -> [(роль, текст)]. Незнакомое даёт пустой список."""
    if not isinstance(o, dict):
        return []
    if source == "codex":
        p = o["payload"] if isinstance(o.get("payload"), dict) else o  # старые журналы без обёртки
        kind = p.get("type")
        if kind == "message" and o.get("type") in ("response_item", "message"):
            role, out = p.get("role"), [("", texts(p.get("content")))]
        elif kind in ("function_call", "custom_tool_call", "local_shell_call", "web_search_call"):
            return [("действие", action(p.get("name") or kind, p.get("arguments") or p.get("input") or p.get("action") or ""))]
        else:
            return []
    else:
        role, m = o.get("type"), o.get("message")
        if role not in ("user", "assistant") or not isinstance(m, dict) or o.get("isMeta"):
            return []
        content = m.get("content")
        out = [("", texts(content))]
        if isinstance(content, list):
            out += [("действие", action(b.get("name"), b.get("input"))) for b in content
                    if isinstance(b, dict) and b.get("type") == "tool_use"]
        if o.get("isCompactSummary"):
            role = "summary"
    label = {"user": "человек", "assistant": "ответ", "summary": "сводка"}.get(role)
    if not label:
        return []
    result = []
    for kind, text in out:
        if not kind:
            text = REMINDER.sub("", text).strip()
            if not text or (role == "user" and text.startswith(SERVICE)):
                continue
        result.append((kind or label, text))
    return result


def load_line(line, stats):
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        stats["bad"] += bool(line.strip())
        return None


def messages(f, stats, start=1):
    with opened(f) as s:
        for n, line in lines(s, stats):
            if n < start:
                continue
            o = load_line(line, stats)
            for role, text in parse(f.source, o) if o is not None else ():
                yield Message(n, role, when(o.get("timestamp")), text)


def info(f, names=None):
    """Название, папка и признак субагента по началу и концу файла."""
    stats, title, folder, aux = counters(), "", "", f.aux
    try:
        with opened(f) as s:
            for n, line in lines(s, stats):
                o = load_line(line, stats)
                if isinstance(o, dict):
                    p = o.get("payload") if isinstance(o.get("payload"), dict) else o
                    folder = folder or (p["cwd"] if isinstance(p.get("cwd"), str) else "")
                    aux = aux or is_aux(o)
                    if not title:
                        title = next((t for r, t in parse(f.source, o) if r == "человек"), "")
                if n >= HEAD or (title and folder):
                    break
            if f.source == "claude" and not f.path.endswith(".zst"):
                s.seek(max(0, os.fstat(s.fileno()).st_size - TAIL))
                for line in reversed(s.read(TAIL).splitlines()):
                    if b'Title"' in line and isinstance(o := load_line(line, stats), dict):
                        got = o.get("customTitle") or o.get("aiTitle")
                        if isinstance(got, str) and got:
                            title = got
                            break
    except (OSError, Unreadable):
        pass
    return Info(short((names or {}).get(f.id) or title or "без названия", 80), redact(folder), aux)


def is_aux(o):
    """Codex хранит субагентов и проверяющих вперемешку с диалогами человека."""
    p = o.get("payload")
    if o.get("type") != "session_meta" or not isinstance(p, dict):
        return False
    return (isinstance(p.get("source"), dict) and "subagent" in p["source"]) or p.get("thread_source") in (
        "subagent", "guardian_review")


def codex_names(root):
    """Названия, которые показывает Codex: файл лежит рядом с папкой sessions."""
    out, path = {}, Path(os.path.expanduser(root)).resolve().parent / "session_index.jsonl"
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            for _, line in lines(f, counters()):
                o = load_line(line, counters())
                if isinstance(o, dict) and isinstance(o.get("thread_name"), str):
                    out[o.get("id")] = o["thread_name"]
    except OSError:
        pass
    return out


def short(text, limit):
    text = " ".join(redact(text[:200_000]).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---------- поиск текста ----------

def sieve(query):
    """Быстрый отсев строк до разбора JSON: самое длинное слово. Для кириллицы без первой буквы и в двух
    регистрах, поэтому «сЛоВо» с регистром вперемешку не найдётся."""
    word = max(re.findall(r"\w+", query), key=len, default="").lower()
    if word.isascii():
        word = word.encode()
        return lambda line: word in line.lower()
    low, up = word[1:].encode(), word[1:].upper().encode()
    escaped = f"\\u{ord(next(c for c in word if not c.isascii())):04x}"[:4].encode()
    return lambda line: low in line or up in line or escaped in line


def scan(job):
    """Работа для отдельного процесса. -> (файл, находки, счётчики, состояние)"""
    f, query, deadline, everything, per_file = job
    stats, hits = counters(), []
    if time.time() > deadline:
        return f, hits, stats, "late"
    maybe, needle, roles = sieve(query), query.lower(), ((b'"user"', b'"assistant"') if f.source == "claude"
                                                         else (b'"message"',))
    try:
        with opened(f) as s:
            for n, line in lines(s, stats):
                if n % 200 == 0 and time.time() > deadline:
                    return f, hits, stats, "late"
                if n == 1 and f.source == "codex" and not everything and is_aux(load_line(line, stats) or {}):
                    return f, hits, stats, "aux"
                if not any(r in line for r in roles) or not maybe(line):
                    continue
                o = load_line(line, stats)
                for role, text in parse(f.source, o) if o is not None else ():
                    if role == "действие" or needle not in text.lower():
                        continue
                    text = " ".join(redact(text).split())  # ищем и в скрытом виде, чтобы не подтверждать секреты
                    at = text.lower().find(" ".join(needle.split()))
                    if at >= 0:
                        a, b = max(0, at - 80), at + len(needle) + 120
                        cut = ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")
                        hits.append(Message(n, role, when(o.get("timestamp")), cut))
                        if len(hits) >= per_file:
                            return f, hits, stats, "ok"
    except (OSError, Unreadable):
        return f, hits, stats, "error"
    return f, hits, stats, "ok"


def search(found, query, *, seconds, everything, per_file=2, workers=None):
    """Результаты scan по порядку, свежие первыми. Песочница может запретить процессы: тогда по одному."""
    deadline = time.time() + seconds
    jobs = [(f, query, deadline, everything, per_file) for f in found if everything or not f.aux]
    done, workers = 0, workers or min(8, os.cpu_count() or 1)
    if workers > 1 and len(jobs) > 50:
        pool = None
        try:
            pool = ProcessPoolExecutor(workers)
            for r in pool.map(scan, jobs, chunksize=4):
                done += 1
                yield r
            return
        except (OSError, BrokenProcessPool, NotImplementedError):
            pass
        finally:
            if pool:
                pool.shutdown(cancel_futures=True)
    yield from map(scan, jobs[done:])

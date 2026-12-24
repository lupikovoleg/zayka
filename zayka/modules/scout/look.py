"""Что стоит в диалогах Claude Code и Codex. Обычный код, без ИИ: читается только конец изменившихся журналов."""
import os
import re
import time
from collections import namedtuple
from datetime import datetime

from ..history import reader
from ..history.redact import redact
from ..inbox.text import hide
from . import net

TAIL = 512 << 10        # хватает на последние реплики
TAIL_MAX = 8 << 20      # если конец занят выводом инструментов
ERROR, QUESTION, STUCK, STEP = "error", "question", "stuck", "step"
LABEL = {ERROR: "работа оборвалась ошибкой или лимитом", QUESTION: "помощник задал вопрос, ответа нет",
         STUCK: "работа остановилась посередине", STEP: "договорились о следующем шаге или сроке, дальше тишина",
         "git": "в проекте лежат несохранённые изменения"}

# fp меняется, когда в диалоге появляется новая реплика, и не меняется от служебных записей.
# sites: {адрес: [назвал владелец, раз в командах, раз всего]}.
Look = namedtuple("Look", "kind at fp folder replies own sites")

ASKS = re.compile(r"\?[\s»”\")\]*_`.…]*$")
POLITE = re.compile(r"что-(?:нибудь|то) ещ[её]|(?:чем|что) ещ[её]|ещ[её] (?:чем|что)|anything else|something else", re.I)
NEXT = re.compile(
    r"следующ\w+ шаг|дальше (?:нужно|надо|можно|сдела|остал)|остал[оа]сь|завтра|послезавтра|на следующей неделе|напомни|"
    r"\b(?:до|к|в|во) (?:понедельник|вторник|сред[уые]|четверг|пятниц|суббот|воскресень)|"
    r"\bдо \d{1,2}[ .](?:\d|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)|когда (?:будешь|будет) готов|жду (?:от тебя|твоего|файл|доступ)|"
    r"next steps?\b|remaining|tomorrow|next week|let me know when|once you|when you.re ready|\bby (?:mon|tues|wednes|thurs|fri|satur|sun)day", re.I)
STOPPED = "[Request interrupted"
ASK_TOOLS = ("AskUserQuestion", "ExitPlanMode")


def stamp(o):
    try:
        return datetime.fromisoformat(o["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError, OverflowError, TypeError):
        return 0


def mask(text):
    """Секреты прячем до обрезки: от половины ключа правило не сработает."""
    return hide(redact(text[:200_000]))


def tail(f, size):
    """(записи конца журнала, весь ли файл прочитан)"""
    stats, out = reader.counters(), []
    with reader.opened(f) as s:
        start = max(0, os.fstat(s.fileno()).st_size - size)
        s.seek(start)
        if start:
            s.readline(reader.MAX_LINE)  # обрывок строки
        for _, line in reader.lines(s, stats):
            o = reader.load_line(line, stats)
            if isinstance(o, dict):
                out.append(o)
    return out, not start


def claude(o):
    """Запись Claude Code -> [(событие, текст)]."""
    m = o.get("message") if isinstance(o.get("message"), dict) else {}
    if o.get("isApiErrorMessage"):
        return [(ERROR, reader.texts(m.get("content")))]
    if o.get("type") == "system" and o.get("subtype") == "api_error":
        return [(ERROR, "сбой связи с сервером")]
    out = []
    content = m.get("content") if isinstance(m.get("content"), list) else []
    for role, text in reader.parse("claude", o):
        if role == "человек":
            out.append(("stop" if text.startswith(STOPPED) else "human", text))
        elif role == "ответ":
            out.append(("reply", text))
        elif role == "действие":
            out.append((QUESTION if text.startswith(ASK_TOOLS) else "work", text))
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        out.insert(0, ("work", ""))
    return out


def codex(o):
    p = o["payload"] if isinstance(o.get("payload"), dict) else o
    if o.get("type") == "event_msg":
        kind = p.get("type")
        if kind in ("error", "stream_error"):
            return [(ERROR, str(p.get("message") or "")[:2000])]
        if kind == "turn_aborted":
            return [("stop", "")] if p.get("reason") in (None, "interrupted", "replaced", "review_ended") else [(ERROR, str(p["reason"])[:100])]
        return [("end", "")] if kind == "task_complete" else []
    return [({"человек": "human", "ответ": "reply", "действие": "work"}[r], t) for r, t in reader.parse("codex", o) if r != "сводка"]


def asks(text):
    """Вопрос в последних строках ответа. Вежливое «что-нибудь ещё?» не считается."""
    for line in [x for x in text.splitlines() if x.strip()][-3:]:
        if ASKS.search(line) and not POLITE.search(line):
            return True
    return False


def headless(o):
    """Запуски без человека: сам помощник, его разборы и чужие скрипты."""
    p = o["payload"] if o.get("type") == "session_meta" and isinstance(o.get("payload"), dict) else {}
    return str(o.get("entrypoint") or "").startswith("sdk") or p.get("source") == "exec" or str(p.get("originator") or "").startswith("zayka")


def look(f):
    """Состояние диалога. None: не читается или это не разговор с человеком."""
    size = TAIL
    try:
        while True:
            records, whole = tail(f, size)
            got = review(f, records)
            if got.own or whole or size >= TAIL_MAX or got.replies and any(r == "human" for r, _ in got.replies):
                break
            size *= 4
        if not whole and f.source == "codex":  # кто начал диалог, написано в первой строке
            with reader.opened(f) as s:
                first = reader.load_line(s.readline(reader.MAX_LINE), reader.counters())
            if isinstance(first, dict) and (reader.is_aux(first) or headless(first)):
                got = got._replace(own=True)
    except (OSError, reader.Unreadable):
        return None
    return got


def review(f, records):
    event, text, at, folder, replies, own, asked, sites = "", "", 0, "", [], False, "", {}
    for o in records:
        own = own or headless(o) or reader.is_aux(o)
        if o.get("isSidechain"):
            continue
        p = o["payload"] if isinstance(o.get("payload"), dict) else o
        if isinstance(p.get("cwd"), str):
            folder = p["cwd"]
        for kind, body in (codex if f.source == "codex" else claude)(o):
            at = stamp(o) or at
            if kind == "end":  # ход закончен; ошибку и вопрос он не отменяет
                if event == "work":
                    event, text = ("reply", asked) if asked else (STUCK, "")
                continue
            event, text = kind, body
            found, owner, command = net.mentions(kind, body)
            for target in found if owner or command or kind == "reply" else ():
                n = sites.setdefault(target, [0, 0, 0])
                n[0], n[1], n[2] = n[0] + owner, n[1] + command, n[2] + 1
            if kind in ("human", "reply", ERROR, QUESTION) and body:
                replies.append((kind, body))
            asked = body if kind == "reply" else "" if kind == "human" else asked
    kind = {ERROR: ERROR, QUESTION: QUESTION, "human": STUCK, "work": STUCK, STUCK: STUCK}.get(event, "")
    if event == "reply":
        kind = QUESTION if asks(text) else STEP if NEXT.search(text[-1500:]) else ""
    return Look(kind, at, f"{int(at * 1000)}:{kind}", folder, replies, own, sites)


WHO = {"human": "Владелец", "reply": "Помощник", QUESTION: "Помощник спросил", ERROR: "Ошибка"}


def excerpt(replies, count=6, each=600, last=1200):
    """Последние реплики без секретов. У последней важен конец: там вопрос или договорённость."""
    out, picked = [], replies[-count:]
    for i, (who, text) in enumerate(picked):
        text = " ".join(mask(text).split())
        limit = last if i == len(picked) - 1 else each
        if len(text) > limit:
            text = "…" + text[-limit:] if who != "human" else text[:limit] + "…"
        out.append(f"{WHO[who]}: {text}")
    return "\n".join(out)


def around(replies, host, count=2, size=240):
    """Где в разговоре назван сайт: пара коротких кусков без секретов."""
    out = []
    for who, text in reversed(replies):
        text = " ".join(mask(text).split())
        at = text.lower().find(host)
        if at >= 0:
            out.append(f"{WHO[who]}: {text[max(0, at - size // 2):at + size // 2]}")
        if len(out) >= count:
            break
    return out


def inside(folder, places):
    """Лежит ли папка внутри одной из перечисленных."""
    if not folder:
        return False
    path = os.path.realpath(folder)
    return any(path == p or path.startswith(p + os.sep) for p in places)


def recent(roots, since, now=None, active=600):
    """Журналы, которые менялись после since и сейчас не пишутся. Архивы закончены, их не открываем."""
    now = now or time.time()
    return [f for f in reader.files(roots) if not f.aux and not f.path.endswith(".zst") and since < f.mtime < now - active]

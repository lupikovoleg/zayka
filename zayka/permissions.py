"""Разрешения кнопками в Telegram. Молчание, ошибка и перезапуск означают отказ."""
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sys
import time
import unicodedata
from pathlib import Path

from . import config, persona, store
from .api import PermissionAsk

WAIT = 3500       # сколько ждать кнопку, секунд; таймаут хука Claude должен быть больше
ALIVE = 15        # спрашивающий молчит дольше: его уже нет, кнопка не действует
POLL = .5
MORE = 3000       # подробности длиннее уходят файлом
KEEP = 7 * 86400  # столько лежат подробности заданных вопросов
BRIDGE = "bridge:"  # ход моста из Claude Desktop: не связан с ходом мозга, конца не имеет
BLANK = set("\u115f\u1160\u2800\u3164\uffa0\u034f\u180b\u180c\u180d")


def free(con, who):
    """Владелец сам включил «никогда не спрашивать». Одной строки в настройках мало: отметку в базе ставит только его кнопка."""
    return who in ("telegram", "plaud", "button", "mixed", "plaud-part") and config.load()["permissions"].get("level") == "free" and store.get(con, "free") is True


def visible(text):
    """Невидимые символы показываем кодами, чтобы ими нельзя было спрятать часть команды."""
    def one(c):
        if c in "\n\t ":
            return c
        hidden = (unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs") or c in BLANK
                  or 0xFE00 <= ord(c) <= 0xFE0F or 0xE0100 <= ord(c) <= 0xE01EF)
        return (f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}") if hidden else c
    return "".join(map(one, text))


def soft(text, n=3000):
    """Чужие слова внутри сообщения с html=True. Сначала обрезаем, потом экранируем: иначе разрезали бы &amp;."""
    text = str(text)
    return html.escape(text if len(text) <= n else text[:n - 1] + "…", quote=False)


def esc(text, n=3000):
    """То же для вопросов о разрешении: ещё и невидимое показано кодами. В обычном сообщении это портило бы смайлы."""
    return soft(visible(str(text)), n)


def line(text, n=300):
    """esc одной строкой."""
    return esc(" ".join(str(text).split()), n)


def place(folder):
    """Папка так, как её назвал бы человек."""
    cfg, path = config.load(), os.path.realpath(os.path.expanduser(str(folder)))
    for key, known in (("in_work", config.workdir(cfg)), ("in_desktop", "~/Desktop"), ("in_downloads", "~/Downloads"),
                       ("in_documents", "~/Documents"), ("in_home", "~")):
        if path == os.path.realpath(os.path.expanduser(str(known))):
            return persona.t(cfg, key)
    return persona.t(cfg, "in_folder", name=os.path.basename(path) or path)


def facts(req):
    """То, что нельзя доверить пересказу: кому, какой текст, какой файл. Чего не разобрали, того здесь нет."""
    cfg, inp = config.load(), req.get("tool_input") or {}
    t, out, known = lambda key: persona.t(cfg, key), [], {}
    if isinstance(inp.get("command"), str):
        m = re.search(r"module\s+desktop\s+send\b(?:\s+--to\s+('[^']*'|\"[^\"]*\"|\S+))?[^\n]*?(?:<<'(\w+)'\n(.*)\n\2\s*)?$", inp["command"], re.S)
        if m:
            out = [(t("fact_session"), (m[1] or "").strip("'\""))] * bool(m[1]) + [(t("fact_text"), m[3])] * bool(m[3])
        return tuple(out)
    path = inp.get("file_path") or inp.get("notebook_path")
    if isinstance(path, str):
        return ((t("fact_file"), f"{os.path.basename(path)}, {place(os.path.dirname(path) or '.')}"),)
    for key, names in (("fact_to", ("to", "recipient", "recipients", "chat", "email")), ("fact_session", ("session_id",)),
                       ("fact_subject", ("subject",)), ("fact_text", ("message", "text", "body"))):
        for name in names:
            v = inp.get(name)
            v = ", ".join(v) if isinstance(v, list) and all(isinstance(x, str) for x in v) else v
            if isinstance(v, str) and v:
                out.append((t(key), titles().get(v, v)))
                break
    return tuple(out)


def titles():
    """Названия сессий Claude Desktop, если мост их уже узнал."""
    con = store.connect()
    try:
        return store.get(con, "desktop_titles", {})
    finally:
        con.close()


def render(ask, turn="", offer=""):
    """Вопрос для обычного человека: что произойдёт и почему спрашиваем. Команды и код только в «Подробнее»."""
    cfg = config.load()
    t = lambda key, **kw: persona.t(cfg, key, **kw)
    out = []
    if turn.startswith(BRIDGE):
        name = titles().get(turn.removeprefix(BRIDGE))
        out.append(f"<i>{t('perm_bridge', place=line(f'«{name}»' if name else place(ask.cwd or '~'), 150))}</i>")
    said = line(ask.what, 300) or (f"{t('perm_says')} {line(ask.why, 300)}" if ask.why else t("perm_unknown"))
    out.append(f"<b>{said}</b>")
    left = 1500
    for name, value in ask.facts:
        shown = visible(str(value))[:left]
        left -= len(shown)
        out.append(f"{name}: " + (f"<blockquote>{html.escape(shown, quote=False)}{'…' * (len(shown) < len(visible(str(value))))}</blockquote>"
                                  if len(shown) > 80 or "\n" in shown else html.escape(shown, quote=False)))
    return "\n".join(out) + f"\n\n<b>{t('perm_why')}</b> {line(ask.doubt, 200) or t('perm_unchecked')}" + f"\n\n{offer}" * bool(offer)


# ---------- подробности ----------

def folder():
    """Лежат в папке настроек: мозг туда не пишет, поэтому владелец прочтёт ровно то, что будет сделано."""
    return config.home() / "asks"


def attached(nonce):
    return folder() / nonce / "Подробности.txt"


def keep_details(nonce, text):
    for old in folder().iterdir() if folder().is_dir() else ():
        if time.time() - old.stat().st_mtime > KEEP:
            shutil.rmtree(old, ignore_errors=True)
    config.write_private(attached(nonce), visible(text) + "\n")


def is_details(path):
    p = Path(path)
    return p == attached(p.parent.name).resolve() and re.fullmatch(r"[0-9a-f]{24}", p.parent.name) is not None


def send_details(con, nonce):
    """Кнопка «Подробнее»: внутри транзакции ядра. Сам вопрос остаётся живым."""
    if not re.fullmatch(r"[0-9a-f]{24}", nonce) or not attached(nonce).is_file():
        return False
    text = attached(nonce).read_text().rstrip("\n")
    if len(text) <= MORE:
        store.notify(con, f"<pre>{html.escape(text, quote=False)}</pre>", html=True)
    else:
        con.execute("INSERT INTO files(path,photo) VALUES(?,0)", (str(attached(nonce).resolve()),))
    return True


def buttons(cfg, nonce, yes="perm_yes", no="perm_no", series=False):
    return [[persona.t(cfg, yes), f"pyes:{nonce}"], [persona.t(cfg, no), f"pno:{nonce}"],
            *[[persona.t(cfg, "perm_series"), f"pall:{nonce}"]] * series, [persona.t(cfg, "perm_more"), f"pinfo:{nonce}"]]


def request(con, ask: PermissionAsk, turn: str, wait=None) -> str:
    """Блокирует до ответа владельца: "yes", "no" или "expired"."""
    try:
        return _request(con, ask, turn, WAIT if wait is None else wait)
    except Exception as e:
        print(f"разрешение: {type(e).__name__}, отказываю", file=sys.stderr, flush=True)
        if con.in_transaction:
            con.rollback()
        return "no"


def _request(con, ask, turn, wait):
    cfg, start, nonce = config.load(), time.time(), secrets.token_hex(12)
    key, folder = ask.key or nonce, None
    from . import grants
    if ask.act and not con.execute("SELECT 1 FROM perms WHERE turn=? AND key=?", (turn, key)).fetchone():
        try:
            if grants.covered(con, turn, ask):
                return "yes"
            folder = grants.scope(con, turn, ask)
        except (OSError, ValueError, RuntimeError):     # странный путь: обычный вопрос
            folder = None
    text = render(ask, turn, grants.words(ask, turn, folder) if folder is not None else "")
    con.execute("BEGIN IMMEDIATE")
    changes = con.total_changes
    with con:
        # Ход мозга уже закончен или остановлен. У моста хода в базе нет, его сверять не с чем.
        if not turn or not turn.startswith(BRIDGE) and not store.alive(con, turn):
            return "expired"
        # Спросивший умер, не дождавшись: его вопрос закрыт, новый зададим заметным сообщением.
        con.execute("UPDATE perms SET state='expired' WHERE turn=? AND key=? AND state='open' AND alive<=?",
                    (turn, key, start - ALIVE))
        dead = con.total_changes != changes
        row = not dead and con.execute("SELECT nonce FROM perms WHERE turn=? AND key=? ORDER BY rowid DESC",
                                       (turn, key)).fetchone()
        if row:  # то же действие: ждём ответа на уже заданный вопрос
            nonce = row[0]
        else:
            keep_details(nonce, f"{persona.t(cfg, 'perm_where', cwd=ask.cwd or '?')}\n\n{ask.body}")
            con.execute("INSERT INTO perms VALUES(?,?,?,'open',?)", (nonce, turn, key, start))
            grants.offer(con, nonce, turn, ask, folder)
            store.notify(con, text, buttons(cfg, nonce, series=folder is not None), html=True)
    while True:
        with con:
            con.execute("UPDATE perms SET alive=? WHERE nonce=? AND state='open'", (time.time(), nonce))
            if time.time() - start >= wait and con.execute(
                    "UPDATE perms SET state='expired' WHERE nonce=? AND state='open'", (nonce,)).rowcount \
                    and not turn.startswith(BRIDGE):    # там могли ответить и в окне Claude, а мы об этом не узнаём
                store.notify(con, persona.t(cfg, "perm_expired", what=line(ask.what or ask.why or ask.tool, 300)), html=True)
            state = con.execute("SELECT state FROM perms WHERE nonce=?", (nonce,)).fetchone()[0]
        if state != "open":
            return state if state in ("yes", "no") else "expired"
        time.sleep(POLL)


def press(con, verb, nonce):
    """Нажатие кнопки внутри транзакции вызывающего. False: вопрос уже закрыт. Строка: разрешено всё это дело."""
    if not con.execute("UPDATE perms SET state=? WHERE nonce=? AND state='open' AND alive>?",
                       ("no" if verb == "pno" else "yes", nonce, time.time() - ALIVE)).rowcount:
        return False
    from . import grants
    if verb == "pno":
        grants.refused(con, nonce, con.execute("SELECT turn FROM perms WHERE nonce=?", (nonce,)).fetchone()[0])
    return grants.press(con, nonce) if verb == "pall" else True


def over(con, turn=None, kind=None):
    """Конец разрешений «в этом деле»: у одного хода, а без него у всех."""
    con.execute("UPDATE grants SET state='over', body='' WHERE state!='over' AND (? IS NULL OR turn=?) AND (? IS NULL OR kind=?)",
                (turn, turn, kind, kind))


def cancel(con, turn=None):
    """Закрывает отказом открытые вопросы этого хода, а без хода вообще все, вместе с мостом."""
    con.execute("UPDATE perms SET state='expired' WHERE state='open' AND (? IS NULL OR turn=?)", (turn, turn))
    over(con, turn)


def is_open(con, nonce):
    return bool(con.execute("SELECT 1 FROM perms WHERE nonce=? AND state='open'", (nonce,)).fetchone())


# ---------- хук Claude Code ----------

def hook_key(con, turn, req):
    """Дубль того же вопроса не задаётся, но уже разрешённое действие второй раз спрашивается заново.
    Отказ помнится до конца хода. У моста конца хода нет, поэтому и отказ действует на один вызов."""
    if req.get("tool_use_id"):
        return str(req["tool_use_id"])
    raw = json.dumps([req.get("tool_name"), req.get("cwd"), req.get("tool_input")], sort_keys=True)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    n = con.execute("SELECT count(*) FROM perms WHERE turn=? AND key LIKE ? AND (state='yes' OR ? AND state!='open')",
                    (turn, digest + "%", turn.startswith(BRIDGE))).fetchone()[0]
    return f"{digest}:{n}"


def hook_turn(req, env):
    """Ход из окружения или пустая строка. ZAYKA_TURN важнее: мозг не может выдать себя за мост."""
    if "ZAYKA_TURN" in env:
        turn = env["ZAYKA_TURN"]
        return "" if turn.startswith(BRIDGE) else turn
    session = req.get("session_id")
    if (env.get("ZAYKA_BRIDGE") == "1" and config.load()["modules"].get("desktop", {}).get("enabled") is True
            and isinstance(session, str) and re.fullmatch(r"[\w-]{1,100}", session)):
        return BRIDGE + session
    return ""


def describe(req):
    """(что будет сделано целиком, пояснение мозга). Прочие поля видны всегда: иначе в них можно было бы спрятаться."""
    tool, inp = req["tool_name"], req.get("tool_input") or {}
    rest, why = dict(inp), ""
    if isinstance(inp.get("command"), str):
        body, why = rest.pop("command"), str(rest.pop("description", "") or "")
    elif tool == "Write" and isinstance(inp.get("content"), str):
        body = f"Записать {rest.pop('file_path', '?')}\n\n{rest.pop('content')}"
    elif tool == "Edit" and isinstance(inp.get("new_string"), str):
        body = f"Изменить {rest.pop('file_path', '?')}\n\nБыло:\n{rest.pop('old_string', '')}\n\nСтанет:\n{rest.pop('new_string')}"
    else:
        return json.dumps(inp, ensure_ascii=False, indent=1), ""
    return body + (f"\n\n{json.dumps(rest, ensure_ascii=False, indent=1)}" if rest else ""), why


def alone(why, _what="", silent=""):
    """Отказ вместо вопроса: режим без вопросов, а действие мог подсказать чужой текст. silent: проверка сломалась, никто никого не подозревает."""
    return {"behavior": "deny", "message": persona.t(config.load(), "hook_down") if silent else persona.t(config.load(), "hook_alone", why=why)}


def decide(req, turn, words=None, fixed=True):
    """words: (почему, что произойдёт, риск) от судьи, fixed: вопроса требует код. Без них спросим его сами: решение уже принято, нужны только слова."""
    deny = lambda key: {"behavior": "deny", "message": persona.t(config.load(), key)}
    if not turn:
        return deny("hook_error")
    if req["tool_name"] in ("AskUserQuestion", "ExitPlanMode"):
        return deny("hook_question")
    from . import grants
    body, why = describe(req)
    con = store.connect()
    try:
        if turn.startswith(BRIDGE) and req["tool_name"] in ("mcp__ccd_session_mgmt__send_message", "SendMessage"):
            from .modules import desktop
            con.executescript(desktop.SCHEMA)
            if desktop.approved(con, req.get("tool_input") or {}):
                return {"behavior": "allow"}
        cwd = str(req.get("cwd") or "")
        if words is None:
            from .brains import allow, common, judge
            fixed = allow.verdict(req, common.source(turn), store.seen(con, turn)) in ("ask", "deny")
            act = grants.act(req["tool_name"], req.get("tool_input") or {}, cwd, fixed)
            free = turn.startswith(BRIDGE) and grants.free(act, cwd)
            bridge = turn.startswith(BRIDGE)
            got, *words = judge.settle(turn, "" if bridge else common.source(turn), req["tool_name"], body, cwd, not free, why)
            if not bridge and got != "ask":
                return {"behavior": "allow"} if got == "safe" else alone(*words)
            if free and got == "safe" and grants.passed(con, turn, words[1]):
                return {"behavior": "allow"}
        act = grants.act(req["tool_name"], req.get("tool_input") or {}, cwd, fixed)
        answer = request(con, PermissionAsk(req["tool_name"], body, why, cwd, hook_key(con, turn, req), words[1], words[0], act, words[2], facts(req)), turn)
    finally:
        con.close()
    return {"behavior": "allow"} if answer == "yes" else deny("hook_no" if answer == "no" else "hook_expired")


def hook_main():
    try:
        req = json.load(sys.stdin)
        decision = decide(req, hook_turn(req, os.environ))
    except BaseException as e:
        print(f"permission-hook: {type(e).__name__}", file=sys.stderr)
        decision = {"behavior": "deny", "message": "Permission check failed. Do not do this."}
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}), flush=True)

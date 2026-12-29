"""Общее для мозгов: чистое окружение, запуск и остановка вместе со всеми потомками."""
from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import config, persona, safe, store
from ..api import ZaykaError
from ..install import paths as code

TURN_LIMIT = 4 * 3600   # секунд работы на ход, если в настройках не задано иначе; ожидание владельца сюда не входит
QUIET = 600          # предел вышел: обрываем, только если столько секунд никто из процессов хода не работал
POLL = 0.2           # как часто смотреть на отмену
LOOK = 5             # как часто проверять, не ждёт ли хук владельца


def session_lost(text: str) -> ZaykaError:
    """Разговор не открылся, ход не начинался: ядро само повторит команду в новом."""
    e = ZaykaError(text)
    e.session_lost = True
    return e


# Слово команды без единой подстановки: в кавычках или из безобидных знаков.
WORD = r"""(?:'[^']*'|"[^"$`\\]*"|(?:~/)?[\w./:@%+,-]+)"""
# Команды Зайки, о которых не нужно спрашивать: точные подкоманды, а не первые слова. Они читают то, что владелец сам
# включил, или обращаются только к нему. Команды модуля действуют, лишь пока модуль включён. У «чтения» прав больше
# нет ни у кого: ходу сторожа доступны только они, без записи и без вопросов владельцу.
READ = {"history": "list|search|read", "memory": "list|read|search|self$", "scout": "show|list|task list|watch list|watch show|level$",
        "plaud": "list|search|read", "inbox": "tg-waiting|tg-read|tg-search|mail-list|mail-search|mail-read|signal|watch list|debts list$",
        "calendar": "list|find", "places": "list|show|log|facts$"}
WRITE = {"inbox": "draft|debts done|debts later", "memory": "save|tidy|self", "desktop": "status|result|cancel", "images": "make",
         # Сами решают, хватит ли слов владельца, а всё остальное показывают ему карточкой с кнопкой.
         "places": "manner|about|project|digest|draft|pause|resume|leave|forget"}
# Скачивают чужие файлы или меняют дела сторожа, поэтому только в ходе самого владельца. Дела проверяют это ещё раз
# сами (owner_only), а о каждом новом владельцу приходит сообщение с отменой.
OWNER = {"inbox": "tg-files|tg-photos|mail-files|watch add|watch remove|calls loud|debts add|debts edit|debts drop",
         "scout": "task add|task remove|task pause|task resume|watch add|watch remove"}
OWNERS = ("telegram", "plaud")
PART = "plaud-part"     # команда из середины записи: её мог сказать посторонний, поэтому всё, кроме чтения, с кнопкой


SHORT = "zayka"     # так команда называется внутри хода


def launcher() -> Path:
    """Папка с короткой командой для PATH хода: длинную мозг прячет в переменную, и её уже не проверить.
    Лежит в папке настроек: мозг туда не пишет."""
    path = config.home().expanduser().absolute() / "bin" / SHORT
    text = f'#!/bin/sh\nexec {persona.cli_command()} "$@"\n'
    if not path.is_file() or path.read_text() != text or not os.access(path, os.X_OK):
        config.write_private(path, text)
        path.chmod(0o700)
    return path.parent


def turn_env(env: dict, turn: str) -> dict:
    return {**env, "ZAYKA_TURN": turn, "PATH": f"{launcher()}:{env.get('PATH', '/usr/bin:/bin')}"}


def ours(cwd: str) -> bool:
    """Слово zayka запустит именно нас: в PATH нет чужой программы с этим именем, в каком бы порядке он ни оказался."""
    try:
        mine = {os.path.realpath(p) for p in (launcher() / SHORT, code.prefix() / "bin" / SHORT)}
        found = [os.path.join(cwd or "/", d, SHORT) for d in os.environ.get("PATH", "").split(":")]
        return all(os.path.realpath(p) in mine for p in found if os.path.isfile(p))
    except OSError:
        return False


def unwrap(command: str) -> str:
    """Codex показывает команду вместе с оболочкой, которую запускает сам. Снимаем её, только если внешняя запись
    побуквенно равна shlex.join: в двойных кавычках внешняя оболочка раскрыла бы $(...) раньше внутренней."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return command
    if len(parts) == 3 and parts[0] in ("/bin/zsh", "/bin/bash", "/bin/sh") and parts[1] in ("-lc", "-c") \
            and command == shlex.join(parts):
        return parts[2]
    return command


def source(turn: str) -> str:
    """Чей это ход: владельца, модуля или сторожа. "mixed": в нём есть чужой пересланный текст. "": такого хода нет."""
    if not turn:
        return ""
    con = store.connect()
    try:
        row = con.execute("SELECT CASE WHEN mixed AND source NOT IN ('scout','plaud-part') THEN 'mixed' ELSE source END "
                          "FROM inbox WHERE turn=? AND status='running'", (turn,)).fetchone()
        return row[0] if row else ""
    finally:
        con.close()


def owner_only(con) -> None:
    """Менять дела и наблюдения может только владелец: не ход сторожа, не ход с чужим текстом, не обрывок записи.
    Свой ход команда узнаёт из окружения. Не узнала, а какой-то ход сейчас идёт: на всякий случай тоже отказ."""
    turn = os.environ.get("ZAYKA_TURN", "")
    if source(turn) not in OWNERS and (turn or con.execute("SELECT 1 FROM inbox WHERE status='running'").fetchone()):
        sys.exit("Сейчас нельзя: менять дела и наблюдения можно только по прямой просьбе владельца.")


def own(command: str, codex: bool = False, cwd: str = "", who: str = "") -> bool:
    """Ровно одна безобидная команда Зайки. who: источник хода из inbox."""
    args = words_of(command, codex, cwd)
    return bool(args) and permitted(args, cwd, who)


def words_of(command: str, codex: bool = False, cwd: str = "") -> list | None:
    """Слова команды Зайки, если в строке ровно одна она, без подстановок и перенаправлений.
    Обёртка оболочки допустима только от Codex: у Claude строку целиком раскрывает его собственная оболочка."""
    if codex:
        command = unwrap(command)
    # Текст можно подать так: <<'МЕТКА'. С меткой в кавычках оболочка ничего в нём не раскрывает,
    # но он обязан кончаться вместе с командой: после первой строки с меткой снова идут команды.
    head, _, rest = command.partition("\n")
    doc = re.fullmatch(r"(.*\S) ?<<'(\w+)'", head)
    if doc:
        lines = rest.removesuffix("\n").split("\n")
        if doc[2] not in lines or lines.index(doc[2]) != len(lines) - 1:
            return None
        command = doc[1]
    name = next((n for n in (persona.cli_command(), SHORT) if re.fullmatch(re.escape(n) + f"(?: {WORD})+", command)), None)
    try:
        return shlex.split(command[len(name):]) if name and (name != SHORT or ours(cwd)) else None
    except ValueError:
        return None


def permitted(args: list, cwd: str, who: str) -> bool:
    try:
        cfg = config.load()
        on = lambda n: n not in cfg["extensions"] and cfg["modules"].get(n, {}).get("enabled") is True
        return allowed(args, cfg, on, cwd, who)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False


def banned(command: str, who: str) -> bool:
    """По чужому тексту нельзя даже с кнопкой: задача мосту, правка календаря, свой код и умения. Команды проверят это ещё раз сами."""
    code = re.search(f"(?:{re.escape(persona.cli_command())}|(?<![\\w./-])zayka)" + r"\s+['\"]?(?:self\b(?!\s*$)|extension\b(?!['\"]?\s+list))", command)
    if who in ("mixed", PART) and re.search(r"module\s+calendar\s+(?:change|remove|undo)\b", command):
        return True
    return who == "mixed" and bool(re.search(r"module\s+desktop\s+send", command)) or who in ("mixed", PART, "scout") and bool(code)


HARD = re.compile(r"module\s+\S+\s+(?:setup|send|forget|import|level|next|claim|done|fail|seen|(?:task|watch)\s+(?:add|remove))|--rul|"
                  r"(?:zayka['\"]?|\$\{?=?\w+\}?)\s+['\"]?(?:setup|service|update|migrate|permission-hook|run|app)\b")
PART_HARD = re.compile(r"module\s+\S+\s+(?:save|self\s+\S|make|cancel|tg-files|tg-photos|mail-files|task\s+(?:pause|resume))|remind\s+cancel|\s(?:file|forwarded)\b")


def mine(command: str, who: str = "") -> bool:
    """Команда Зайки, которую разрешает только владелец. Свой код и умения сюда не входят: они спрашивают сами."""
    rest = command.replace(persona.cli_command(), "")
    called = rest != command or re.search(r"(?<![\w./-])zayka\s|-m\s+zayka\b|module\s+desktop\s+send", rest)
    return bool(called and (HARD.search(command) or who == PART and PART_HARD.search(command)))


def code_dirs() -> list[str]:
    """Папка с установленными версиями: менять её может только сама установка."""
    d = code.prefix().expanduser().absolute()
    return sorted({str(d), str(d.resolve())})


def allowed(args: list, cfg: dict, on, cwd: str, who: str) -> bool:
    """Решаем по словам после снятия кавычек: "--rule" в кавычках остаётся тем же ключом."""
    cmd, rest = args[0], args[1:]
    guard = who == "scout"
    if cmd == "forwarded":
        return not guard and who != PART and (not rest or len(rest) == 1 and rest[0].isdigit())
    if cmd == "remind":
        return bool(rest) and (not guard or rest == ["list"]) and (who != PART or rest[0] != "cancel")
    if cmd == "routine":        # чьё это дело, команда проверит и сама
        return rest == ["list"] or bool(rest) and who in OWNERS
    if cmd == "say":
        return not guard
    if cmd == "tell":           # передаёт дословно сообщение самого владельца, и только из разговора рядом
        return not rest and who in ("telegram", "mixed")
    if cmd == "file":
        paths = [a for a in rest if a != "--photo"]
        return not guard and who != PART and bool(paths) and all(safe.free(p, cwd, cfg) for p in paths)
    if cmd == "self":           # install и back тоже спросят сами
        return not rest or who in OWNERS and (rest in (["start"], ["check"], ["back"], ["back", "official"]) or rest[0] == "install")
    if cmd == "extension":      # включение и удаление спросят владельца сами, а set примет только объявленное умением
        return rest == ["list"] or who in OWNERS and (len(rest) == 2 and rest[0] in ("new", "check", "install", "disable", "remove")
                                                      or len(rest) == 4 and rest[0] == "set")
    if cmd != "module" or len(rest) < 2 or not on(rest[0]):
        return False
    name, tail = rest[0], rest[1:]

    def listed(table):
        for one in table.get(name, "").split("|"):
            words = one.rstrip("$").split()
            if words and tail[:len(words)] == words and (not one.endswith("$") or len(tail) == len(words)):
                return True
        return False
    if listed(READ):
        return True
    if name == "calendar" and who and not guard:    # о чужих событиях спросит сама, а не владельцу урежет и ещё раз проверит
        return tail[0] == "add" or who in OWNERS and tail[0] in ("change", "remove", "undo")
    if guard or who == PART:
        return False
    if name == "inbox" and tail[:2] == ["calls", "quiet"]:
        return who in (*OWNERS, "mixed")
    if listed(OWNER):
        return who in OWNERS
    if not listed(WRITE):
        return False
    keys = [a for a in tail[1:] if a.startswith("-")]
    if name == "inbox" and tail[0] == "debts":
        return who in (*OWNERS, "mixed") and not keys
    if name == "inbox":         # только карточка с кнопкой. Кому писать, выбирает владелец; в ходе с чужим текстом лишь ответ туда, откуда он пришёл
        return bool(keys) and all(k in ("--signal", "--again", "--reply") or k == "--to" and who in OWNERS for k in keys)
    if name == "memory":        # правило поведения и любой незнакомый ключ: только с вопросом
        return not keys and (tail[0] == "tidy" or who in OWNERS)
    if name == "places":
        return all(k in ("--signal", "--off") for k in keys)
    if name == "images":        # картинка для правки только из рабочей папки
        for n, a in enumerate(tail):
            if a == "--ref" and (n + 1 >= len(tail) or not safe.free(tail[n + 1], cwd, cfg)) \
                    or a.startswith("--ref=") and not safe.free(a[6:], cwd, cfg):
                return False
        return all(k == "--ref" or k.startswith("--ref=") for k in keys)
    return True


# Программы, которые только читают и не умеют ни писать, ни запускать другие.
READERS = set("ls cat head tail wc grep egrep fgrep /usr/bin/grep /usr/bin/egrep /usr/bin/fgrep pwd stat file du df uname whoami basename dirname cut tr echo cmp cksum "
              "md5 shasum nl date diff id true".split())
# Ещё несколько, но только в читающем виде: иначе на каждую ждали бы судью.
CAREFUL = {"sed": r"-n '?[\d,$]+p(;[\d,$]+p)*'?( [^-].*)?", "git": r"(-C \S+ )?(status|log|diff|show)( (?!--(output|ext|textconv|open)|-O).*)?",
           "find": r"(?!.*-(exec|ok|delete|fprint|fls)).*"}
SEARCH = {"grep", "egrep", "fgrep", "zgrep", "rg", "ag", "ack"}


def parts(command: str, *, for_scripts: bool = False) -> list[list[str]] | None:
    """Простые команды, соединённые | && || ; или новой строкой. None: есть что-то, чего мы не разбираем."""
    clean, quote, i, command = "", "", 0, command.strip()
    while i < len(command):
        c = command[i]
        if quote:
            if c == quote:
                quote = ""
            elif for_scripts and c == "$" and command[i + 1:i + 2] == '"':
                pass    # конец шаблона grep, подстановки нет
            elif quote == '"' and c in "$`\\":
                return None
        elif skip := re.compile(r"2>/dev/null(?=[\s|&;]|$)|2>&1(?=[\s|&;]|$)").match(command, i):
            i = skip.end()
            continue
        elif c in "'\"":
            quote = c
        elif c == "\n":         # то же, что «;», а пустая строка ничего не значит
            ends = (";", "&&", "|") if for_scripts else (";",)
            c = " " if clean[-200:].rstrip().endswith(ends) else " ; "
        elif c in "$`\\!\r{}()<>#^[]" or command.startswith("**", i) or c == "~" and command[i + 1:i + 2] not in ("", "/", " ") \
                or c == "=" and (not clean or clean[-1] in " \t|&;"):
            return None
        clean += c
        i += 1
    try:
        lex = shlex.shlex(clean, posix=True, punctuation_chars="|&;")
        lex.whitespace_split, lex.commenters = True, ""
        words = list(lex)
    except ValueError:
        return None
    out = [[]]
    for w in words:
        if w in ("|", "&&", "||", ";"):
            out.append([])
        elif w and set(w) <= set("|&;"):
            return None
        else:
            out[-1].append(w)
    if words[-1:] == [";"]:
        out.pop()
    return out if all(out) else None


def paths(cmd: list[str], cwd: str) -> list[Path]:
    """Во что могут превратиться слова команды: пути, маски, значения ключей."""
    out = []
    for word in cmd[1:]:
        for w in {word, word.partition("=")[2], word.rpartition(":")[2], word[2:] if word[:1] == "-" else ""} - {""}:
            p = os.path.join(cwd or "/", os.path.expanduser(w))
            out += map(Path, glob.glob(p, include_hidden=True)) if re.search(r"[*?\[]", w) else [Path(p)]
            if re.search(r"[*?\[]", w) and len(out) > 5000:
                raise ValueError("слишком много файлов")
    return out


def secret(p: Path) -> bool:
    """Явный файл с ключами. Одному имени не верим: слово secret в поиске ещё не файл."""
    return safe.hidden(p) and (safe.locked(p) or os.path.lexists(p))


def reading(command: str, cwd: str, codex: bool = False, who: str = "", wide: bool = False) -> bool | None:
    """True: только чтение и без секретов. None: назван файл с ключами, нужен вопрос. False: прочее, решит судья.
    wide: читать можно и вне рабочей папки. Команды самой Зайки в цепочке проверяются так же, как поодиночке."""
    text = unwrap(command) if codex else command
    cmds, cli = parts(text), shlex.split(persona.cli_command())
    try:
        from .judge import words
        got = list(words(text, cwd))        # с путями и от папок, куда переходит cd
        if any(secret(p) for p in [*(p for _, p in got), *paths(["", *(w for w, _ in got)], cwd)]):
            return None
        if not cmds:
            return False
        ok, moved = True, False
        for cmd in cmds:
            name = os.path.basename(cmd[0])
            found = paths(cmd, cwd)
            head = len(cli) if cmd[:len(cli)] == cli else int(cmd[0] == SHORT and ours(cwd))
            if head:
                # После cd относительный путь в «file» значил бы уже другой файл.
                ok = ok and len(cmd) > head and permitted(cmd[head:], cwd, who) and not (moved and cmd[head] in ("file", "module"))
                continue
            moved = moved or name in ("cd", "pushd", "env")
            if any(secret(p) for p in found):
                return None
            if any(safe.hidden(p) and (moved or p.name[:1] == ".") for p in found):
                ok = False
            deep = name in SEARCH and (name in ("rg", "ag", "ack") or any(
                re.match(r"-[a-zA-Z]*[rR]|--(?:rec|deref|dir)", w) for w in cmd[1:]))
            dirs = {str(p) for p in found if p.is_dir()}
            # Папку поиска узнаём только в простой записи «grep -rn образец папка», иначе считаем, что ищут во всей текущей.
            told = [w for w in cmd[1:] if w[:1] != "-"]
            if len(told) < 2 or not dirs or any(w[:1] == "-" and not re.fullmatch(r"-[rRnilHhwFEo]+", w) for w in cmd[1:]):
                dirs.add(cwd or "/")
            if deep and (moved or any(map(safe.has_secret, dirs))):
                ok = False      # ключи есть почти в каждом проекте: о широком поиске решает судья
            careful = CAREFUL.get(cmd[0])
            ok = ok and (cmd[0] in READERS or cmd[0] == "cd" and len(cmd) == 2 or bool(careful) and bool(re.fullmatch(careful, " ".join(cmd[1:]), re.S)))
            if not wide:
                ok = ok and not moved
                path_like = [p for w, p in ((w, Path(cwd or "/", os.path.expanduser(w.partition("=")[2] or w))) for w in cmd[1:])
                             if "/" in w or w.startswith("~") or w == ".." or os.path.lexists(p)]
                ok = ok and safe.free(cwd or "/") and all(safe.free(p) for p in [*path_like, *(
                    p for p in found if os.path.lexists(p) and p != Path("/"))])
            if name == "date" and any(not w.startswith(("+", "-u", "-j")) for w in cmd[1:]) \
                    or name == "file" and any(re.match(r"-[a-zA-Z]*C|--compile", w) for w in cmd[1:]):
                ok = False
    except (OSError, ValueError, RuntimeError):     # слишком много файлов, странный путь
        return False
    return ok


KEEPS = re.compile(r"\bmemory['\"]?\s+['\"]?(?:save\b|self\b['\"]?\s+\S)")


def foreign_note(turn: str, command: str) -> bool:
    """Запись в память, когда в разговоре уже есть чужое: письма, чаты, сайты. Останется она навсегда, а метка разговора нет, поэтому такую сверяет
    судья со словами владельца."""
    if not turn or not KEEPS.search(command):
        return False
    con = store.connect()
    try:
        return source(turn) not in OWNERS or store.seen(con, turn) or store.web(con, turn)
    finally:
        con.close()


def bash(command: str, cwd: str, who: str, codex: bool = False) -> str:
    """Быстрое решение о команде, одно для обоих мозгов: "allow", "deny", "ask" или "judge"."""
    if banned(command, who):
        return "deny"
    if own(command, codex, cwd, who):
        return "allow"
    looks = reading(command, cwd, codex, who, wide=who not in ("scout", PART))
    if looks:
        return "allow"
    return "ask" if looks is None or mine(command, who) else "judge"


def write(path: str, cwd: str, who: str) -> str:
    """То же о записи в файл."""
    p = safe.real(path, cwd or None)
    if any(safe.inside(p, d) for d in code_dirs()):
        return "deny"
    if who == PART or safe.hidden(path) or safe.hidden(p):
        return "ask"
    return "allow" if who not in ("scout", "") and safe.plain(path, cwd or None) else "judge"


def turn_limit() -> float:
    try:
        return max(60, float(config.load()["limits"]["turn_hours"]) * 3600)
    except (OSError, ValueError, KeyError, TypeError):
        return TURN_LIMIT


class Cancelled(ZaykaError):
    def __init__(self):
        super().__init__("Остановлено.")


def find(name: str, *places) -> str | None:
    """Сначала PATH, потом обычные места: у launchd PATH короткий."""
    got = shutil.which(name)
    if got:
        return os.path.abspath(got)
    return next((str(p) for p in map(Path, places) if p.is_file() and os.access(p, os.X_OK)), None)


def clean_env(secrets: dict) -> dict:
    """Окружение без секретов Зайки и без чужих настроек Claude: в том числе от окна, из которого её запустили."""
    hidden = {str(v) for k, v in secrets.items() if v and k != "OWNER_ID"}
    env = {k: v for k, v in os.environ.items()
           if (k == "ZAYKA_PREFIX" or not k.startswith(("ANTHROPIC_", "CLAUDE", "TELEGRAM_", "GATEWAY_", "ZAYKA_")))
           and k not in secrets and not any(h in v for h in hidden)}
    env["ZAYKA_HOME"] = str(config.home().expanduser().absolute())
    return env


def secret_dirs() -> list[str]:
    """Папки с секретами: своя и прежнего бота, если он был."""
    old = Path.home() / ".config/plaud-bot"
    dirs = [config.home().expanduser().absolute()] + [old] * old.is_dir()
    return sorted({str(q) for p in dirs for q in (p, p.resolve())})


def _ps() -> dict:
    """pid -> (ppid, pgid, время старта, команда)."""
    try:
        out = subprocess.run(["/bin/ps", "-axww", "-o", "pid=,ppid=,pgid=,lstart=,command="], capture_output=True,
                             text=True, errors="replace", timeout=5, env={"LC_ALL": "C"}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    table = {}
    for line in out.splitlines():
        f = line.split(None, 8)
        if len(f) == 9:
            table[int(f[0])] = (int(f[1]), int(f[2]), " ".join(f[3:8]), f[8])
    return table


def tree(roots, table: dict | None = None) -> dict:
    """Процессы roots и все их потомки: команды Claude и Codex живут в собственных группах."""
    table, seen, todo = _ps() if table is None else table, {}, list(roots)
    kids: dict[int, list[int]] = {}
    for pid, row in table.items():
        kids.setdefault(row[0], []).append(pid)
    while todo:
        pid = todo.pop()
        if pid in table and pid not in seen:
            seen[pid] = table[pid]
            todo += kids.get(pid, [])
    return seen


class Patience:
    """Предел хода. С alive=True работающую команду не обрывает: монтаж или сборка идут и дольше."""
    def __init__(self, limit: float, pid: int = 0, alive: bool = False):
        self.limit, self.pid, self.alive, self.seen = limit, pid, alive, None

    def work(self) -> float:
        """Процессорное время всего хода в секундах."""
        try:
            out = subprocess.run(["/bin/ps", "-o", "time=", "-p", ",".join(map(str, tree([self.pid])))], capture_output=True, text=True,
                                 timeout=5, env={"LC_ALL": "C"}).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
        return sum(sum(float(x) * 60 ** n for n, x in enumerate(reversed(t.replace("-", ":").split(":")))) for t in out.split())

    def over(self, spent: float) -> bool:
        if spent <= self.limit or not self.alive:
            return spent > self.limit
        now = time.monotonic()
        if self.seen and now - self.seen[0] < QUIET:
            return False
        before, self.seen = self.seen, (now, self.work())
        return bool(before) and self.seen[1] - before[1] < 1


def _send(pid: int, sig: int, group=False) -> None:
    try:
        (os.killpg if group else os.kill)(pid, sig)
    except OSError:
        pass


def spawn(cmd: list[str], cwd, env: dict, stderr=subprocess.PIPE) -> subprocess.Popen:
    try:
        return subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                text=True, encoding="utf-8", errors="replace", start_new_session=True)
    except OSError as e:
        raise ZaykaError(f"Не запустить {Path(cmd[0]).name}: {type(e).__name__}") from None


def stop(p: subprocess.Popen, known: dict | None = None, grace: float = 1.5) -> None:
    """Завершить процесс со всеми потомками: сначала вежливо, потом наверняка."""
    alive = p.poll() is None
    old = {**(known or {}), **(tree([p.pid]) if alive else {})}
    if alive:
        _send(p.pid, signal.SIGTERM, group=True)
    for pid in old:
        if pid != p.pid:
            _send(pid, signal.SIGTERM)
    try:
        p.wait(grace if alive else 0)
    except subprocess.TimeoutExpired:
        pass
    # После смерти родителя потомок переходит к launchd, поэтому ищем и по старому списку. Время старта
    # отличает его от постороннего процесса, получившего тот же номер.
    now = _ps()
    left = tree([pid for pid, row in old.items() if pid in now and now[pid][2] == row[2]], now)
    for pid in left:
        _send(pid, signal.SIGKILL)
    if p.poll() is None:
        _send(p.pid, signal.SIGKILL, group=True)
        p.wait()
    try:
        p.stdin.close()         # stdout закрывает тот, кто его читает
    except (OSError, ValueError):
        pass


def communicate(p: subprocess.Popen, text: str, cancelled, limit: float, waiting=None, alive=False, line=None) -> tuple[str, str]:
    """Отдать text в stdin, собрать вывод. waiting(): правда, пока ждём человека, это время не считается.
    line(строка): вывод разбирается по мере поступления, а сохраняется только то, на что он вернул правду."""
    got: dict[str, list[str]] = {"out": [], "err": []}

    def write():
        try:
            p.stdin.write(text)
            p.stdin.close()
        except (OSError, ValueError):
            pass

    def read(name, stream):
        try:
            if line and name == "out":
                for one in stream:
                    if line(one):
                        got[name].append(one)
            while chunk := stream.read(65536):
                got[name].append(chunk)
        except (OSError, ValueError):
            pass
        stream.close()
    threads = [threading.Thread(target=write, daemon=True)] + [
        threading.Thread(target=read, args=a, daemon=True) for a in (("out", p.stdout), ("err", p.stderr))]
    patience = Patience(limit, p.pid, alive)
    last = looked = time.monotonic()
    spent = 0.0
    try:
        for t in threads:
            t.start()
        while True:
            try:
                p.wait(POLL)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancelled():
                raise Cancelled
            now = time.monotonic()
            if waiting and now - looked >= LOOK:
                looked = now
                if waiting():
                    last = now      # отрезок с последнего взгляда был ожиданием
                else:
                    spent, last = spent + now - last, now
            elif not waiting:
                spent, last = spent + now - last, now
            if patience.over(spent):
                raise ZaykaError("Мозг не ответил вовремя, ход остановлен.")
        for t in threads[1:]:
            t.join(2)               # фоновая команда может держать вывод открытым
    finally:
        stop(p)
    return "".join(got["out"]), "".join(got["err"])

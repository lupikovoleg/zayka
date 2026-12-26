"""Claude Code: один процесс `claude -p` на ход."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from ..api import Limit, NotLoggedIn, Result, ZaykaError
from .. import config, persona, spend, store
from . import common, links

HOOK_TIMEOUT = 3720      # владелец отвечает до часа, хук должен дождаться
GAP = "\u200b"           # невидимый пробел
CLAUDES = [Path.home() / ".local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
ROOT = Path(__file__).resolve().parents[2]


def python(*args: str) -> str:
    """Хуки работают в папке, куда пишет сам Claude. -P не даёт подложить туда свой пакет zayka или json.py."""
    return shlex.join(["/usr/bin/env", f"PYTHONPATH={ROOT}", sys.executable, "-P", "-m", *args])


def hook_command() -> str:
    return python("zayka", "permission-hook")


@contextlib.contextmanager
def private(text: str):
    """Временный файл с правами 600."""
    with tempfile.NamedTemporaryFile("w", prefix="zayka-system-", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        yield f.name


def tokens(d: dict) -> int:
    return sum(v for k, v in (d.get("usage") or {}).items() if k.endswith("_tokens") and isinstance(v, int))


def parts(u: dict) -> dict:
    """Расход словами API. Чтение из кеша отдельно: оно во много раз дешевле."""
    return {"input": u.get("input_tokens"), "cache_write": u.get("cache_creation_input_tokens"), "cache_read": u.get("cache_read_input_tokens"), "output": u.get("output_tokens")}


LIST = 20           # сколько ждать список моделей: старый Claude Code на такой вопрос молчит
ALIASES = ("opus", "sonnet", "haiku")
STREAM = ["--output-format", "stream-json", "--verbose", "--include-partial-messages"]
FULL = 400_000      # чуть раньше этого размера Claude сожмёт разговор сам, даже посреди работы. Обычно раньше успевает уборка в паузе


def media(image: bytes) -> str:
    """Вид картинки по первым байтам: словам отправителя не верим."""
    for start, what in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"), (b"GIF89a", "gif")):
        if image.startswith(start):
            return f"image/{what}"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    raise ZaykaError("Такую картинку мозг не возьмёт: нужна PNG, JPEG, WEBP или GIF.")


class Watch:
    """Поток событий хода: чем занят, что уже написано и сколько занимает разговор."""
    def __init__(self, progress=None):
        self.progress, self.text, self.context, self.compacted = progress or (lambda *a: None), "", 0, False
        self.end, self.calls, self.now = None, {}, ""       # итог хода; {номер ответа: (модель, расход)}, если итога не будет

    def __call__(self, line: str) -> bool:
        """Правда, если строка нужна и после хода."""
        try:
            d = json.loads(line)
        except ValueError:
            return True
        if not isinstance(d, dict) or d.get("type") in (None, "result"):
            self.end = d if isinstance(d, dict) else self.end
            return True
        try:
            self.count(d)
            if not d.get("parent_tool_use_id"):      # помощники внутри хода говорят не с владельцем
                self.see(d)
        except (AttributeError, KeyError, TypeError):
            pass
        return False

    def count(self, d: dict):
        """Ход могут остановить до итога, а токены уже потрачены."""
        e = d.get("event") or {}
        if e.get("type") == "message_delta" and self.now in self.calls:
            self.calls[self.now][1].update({k: v for k, v in (e.get("usage") or {}).items() if v})
        m = e.get("message") if e.get("type") == "message_start" else d.get("message") if d["type"] == "assistant" else None
        if m and m.get("id") and isinstance(m.get("usage"), dict):
            self.calls.setdefault(m["id"], (m.get("model") or "", dict(m["usage"])))
            if e:
                self.now = m["id"]

    def see(self, d: dict):
        if d["type"] == "stream_event":
            e = d["event"]
            if e["type"] == "message_start":
                self.text = ""
            elif e["type"] == "content_block_delta" and e["delta"].get("type") == "text_delta":
                self.text += e["delta"]["text"]
                self.progress("", "", self.text)
        elif d["type"] == "assistant":
            u = d["message"].get("usage") or {}
            self.context = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
            for b in d["message"].get("content") or []:
                if b.get("type") == "tool_use":
                    self.progress(b["name"], str((b.get("input") or {}).get("description") or ""), "")
        elif d["type"] == "system" and d.get("subtype") == "compact_boundary":
            self.compacted = True


def ending(out: str) -> dict | None:
    """Итог хода: последняя строка вывода, а у ответа без потока он весь."""
    for line in reversed(out.strip().splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            return d
    return None


def gone(session_id: str, out: str, err: str) -> bool:
    """Claude ищет разговор до запроса к модели. Эта ошибка без единого обращения к модели значит, что ход не начинался."""
    say, d = f"No conversation found with session ID: {session_id}", ending(out)
    return err.strip() == say and (not out.strip() or bool(d) and d.get("num_turns") == 0 and d.get("errors") == [say])


class Claude:
    name = "claude"

    def __init__(self, cfg: dict, secrets: dict):
        self.cfg, self.secrets = cfg, secrets
        self.auth = cfg.get("auth") or "login"
        if self.auth not in ("login", "api_key", "gateway"):
            raise ZaykaError("Claude: auth может быть login, api_key или gateway.")

    def exe(self) -> str:
        got = common.find("claude", *CLAUDES)
        if not got:
            raise ZaykaError("Claude Code не найден. Его нужно установить.")
        return got

    def env(self) -> dict:
        env = common.clean_env(self.secrets)
        # Без ограничения повторов Claude с неверным ключом долго молчит.
        env.update(CLAUDE_CODE_MAX_RETRIES="2", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   CLAUDE_CODE_SUBPROCESS_ENV_SCRUB="1")     # ключ и токен шлюза не доходят до команд
        if self.auth == "api_key":
            env["ANTHROPIC_API_KEY"] = self.secret("ANTHROPIC_API_KEY")
        elif self.auth == "gateway":
            env.update(ANTHROPIC_BASE_URL=self.secret("GATEWAY_URL"), ANTHROPIC_AUTH_TOKEN=self.secret("GATEWAY_TOKEN"))
            if "/" in (own := self.cfg.get("model") or ""):     # имя чужого каталога: коротких имён Claude там может не быть
                env.update({f"ANTHROPIC_DEFAULT_{a.upper()}_MODEL": own for a in ALIASES})
        return env

    def secret(self, name: str) -> str:
        if not self.secrets.get(name):
            raise NotLoggedIn(f"Claude: не задан {name}.")
        return self.secrets[name]

    def command(self, model: str | None, how=("--output-format", "json")) -> list[str]:
        return [self.exe(), "-p", *how] + (["--model", model] if model else [])

    def run(self, text, session_id, *, system, workdir, ask, cancelled, turn="", progress=None) -> Result:
        """ask не нужен: о разрешениях спрашивает хук, отдельным процессом и через базу. Ход он узнаёт из окружения."""
        system, watch = system.replace(persona.cli_command(), common.SHORT), Watch(progress)
        if session_id and not self.knows(session_id, system):
            text = persona.t(config.load(), "system_news", body=system) + "\n\n" + text
        out, err, p = self.go(text, session_id, system, workdir, cancelled, turn, watch)
        if session_id and p.returncode and gone(session_id, out, err):
            raise common.session_lost("Claude: прошлый разговор не найден. Начните новый: /new")
        got = self.parse(p, out, err)
        got.context = watch.context
        self.knows(got.session_id, system, True)
        return got

    def compact(self, session_id, *, system, workdir, cancelled, keep) -> Result:
        """Штатное /compact на копии разговора. Прав у этого хода нет: его номера нет в базе, а инструменты сжатию не нужны."""
        watch = Watch()
        out, err, p = self.go("/compact " + " ".join(keep.split()), session_id, system.replace(persona.cli_command(), common.SHORT), workdir,
                              cancelled, "", watch, ["--fork-session"], 240)
        got = self.parse(p, out, err)
        if not watch.compacted or not got.session_id or got.session_id == session_id:
            raise ZaykaError("Claude: разговор не сжался.")
        return got

    @staticmethod
    def knows(session_id, system, now=False) -> bool:
        """Claude запоминает инструкции в начале разговора и новых сам не замечает. Зато одинаковое начало запроса он берёт из кеша,
        а не читает разговор заново. Поэтому об изменениях говорим один раз, сообщением. now: только что узнал."""
        mark, con = hashlib.sha256(system.encode()).hexdigest(), store.connect()
        try:
            told = store.get(con, "told:claude", {})
            if now and session_id and told.get(session_id) != mark:
                with con:
                    store.put(con, "told:claude", dict([*((k, v) for k, v in told.items() if k != session_id), (session_id, mark)][-20:]))
            return told.get(session_id) == mark
        finally:
            con.close()

    def go(self, text, session_id, system, workdir, cancelled, turn, watch, more=(), limit=0):
        """Один запуск claude -p. Возвращает (итог, ошибки, процесс)."""
        env = common.turn_env(self.env(), turn or uuid.uuid4().hex)
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(FULL)
        sources, mcp = self.cfg.get("setting_sources") or "", bool(self.cfg.get("mcp"))
        settings = {
            "hooks": {
                "PermissionRequest": [{"hooks": [
                    {"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]}],
                # Код 2 запрещает действие: сломанный хук не должен молча пропускать всё подряд.
                "PreToolUse": [{"hooks": [{"type": "command", "command": python("zayka.brains.allow") + " || exit 2",
                                           "timeout": HOOK_TIMEOUT}]}],
                # Поправка, которая пришла после последнего действия. Сбой здесь работу не держит.
                "Stop": [{"hooks": [{"type": "command", "command": python("zayka.brains.allow") + " || true", "timeout": 60}]}]},
            # Read действует и на cat, grep, ls в Bash, Edit на любую запись
            "permissions": {"deny": [f"{tool}(/{d}/**)" for d in common.secret_dirs() for tool in ("Read", "Edit")]
                            + [f"Edit(/{d}/**)" for d in common.code_dirs()]}}
        cmd = self.command(self.cfg.get("model"), STREAM) + (["--effort", self.cfg["effort"]] if self.cfg.get("effort") else []) + ["--permission-mode", "manual", "--setting-sources", sources,
                                "--settings", json.dumps(settings, ensure_ascii=False), *more]
        if not mcp:
            cmd.append("--strict-mcp-config")
        if session_id:
            cmd += ["--resume", session_id]

        def waiting():
            return any("permission-hook" in row[3] or "zayka.brains.allow" in row[3]
                       for pid, row in common.tree([p.pid]).items() if pid != p.pid)
        with private(system) as path:       # аргументы видны всем программам этого компьютера, файл нет
            p = common.spawn(cmd + ["--append-system-prompt-file", path], workdir, env)
            try:
                return *common.communicate(p, text, cancelled, limit or common.turn_limit(), waiting, alive=not limit, line=watch), p
            finally:
                self.paid(watch.end, watch, bool(session_id))

    def paid(self, d: dict | None, watch=None, resumed=False):
        """Записать расход одного запуска. modelUsage у продолженного разговора включает всё прошлое, поэтому складывать его нельзя."""
        d, used = d or {}, {}
        rows = d.get("model_usage_since_last_result") or (not resumed and d.get("modelUsage")) or {}
        if isinstance(rows, dict):
            for m, u in rows.items():
                known = self.auth == "api_key" and u.get("costBasis") in ("list", "managed")
                used[m] = {"input": u.get("inputTokens"), "cache_write": u.get("cacheCreationInputTokens"), "cache_read": u.get("cacheReadInputTokens"),
                           "output": u.get("outputTokens"), "usd": u.get("costUSD") if known else None}
        if not used:
            calls = list(watch.calls.values()) if watch else []
            whole = parts(d.get("usage") or {})
            if any(whole.values()):
                calls = [(calls[-1][0] if calls else self.cfg.get("model") or "", d["usage"])]
            for m, u in calls:
                have = used.setdefault(m, dict.fromkeys(spend.KINDS, 0))
                for k, v in parts(u).items():
                    have[k] += v or 0
        spend.add(self.name, self.auth, used, bool(d) and not d.get("is_error"))

    def think(self, text, *, system, timeout=180, images=()) -> Result:
        # Claude Code сам вставляет в запрос файл, названный как @путь, даже без инструментов: проверено.
        # Чужое письмо так прочитало бы любой файл, поэтому после каждой @ ставим невидимый пробел.
        text = text.replace("@", "@" + GAP)
        env, how, watch = self.env(), (), None
        if images:      # картинки идут прямо в запросе. Вывод тогда бывает только потоком, итог в нём отдельной строкой
            how, watch = (("--input-format", "stream-json", "--output-format", "stream-json", "--verbose"),), Watch()
            text = json.dumps({"type": "user", "message": {"role": "user", "content": [
                *({"type": "image", "source": {"type": "base64", "media_type": media(i), "data": base64.b64encode(i).decode()}} for i in images),
                {"type": "text", "text": text}]}}, ensure_ascii=False) + "\n"
        with tempfile.TemporaryDirectory(prefix="zayka-think-") as d, private(system) as path:
            p = common.spawn(self.command(self.cfg.get("think_model") or self.cfg.get("model"), *how) + [
                "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
                "--no-session-persistence", "--system-prompt-file", path], d, env)
            out, err = common.communicate(p, text, lambda: False, timeout, line=watch)
            self.paid(ending(out))
            got = self.parse(p, out, err)
        return Result(got.text.replace("@" + GAP, "@"), None, got.tokens)

    def parse(self, p, out: str, err: str) -> Result:
        """В ошибку попадают только служебные коды: в тексте может оказаться что угодно."""
        d = ending(out)
        if d is None:
            if "unknown option" in err:
                raise ZaykaError("Claude Code устарел, его нужно обновить: claude update")
            raise ZaykaError(f"Claude: непонятный ответ, код выхода {p.returncode}.")
        if p.returncode or d.get("is_error"):
            status, kind = d.get("api_error_status"), d.get("api_error_type") or d.get("api_error")
            if status == 401 or kind in ("no_credential", "authentication_error"):
                raise NotLoggedIn({"login": "Claude Code не вошёл в аккаунт. В терминале: claude auth login",
                                   "api_key": "Claude не принял ключ API.",
                                   "gateway": links.REFUSED}[self.auth])
            codes = [str(c) for c in (status, kind, d.get("terminal_reason"), d.get("subtype"))
                     if c and c != "success" and re.fullmatch(r"\w{1,50}", str(c))]
            if status == 404 and self.auth == "gateway":
                raise ZaykaError(links.UNKNOWN)
            if status == 429 or kind == "rate_limit_error":
                raise Limit(f"У Claude кончился лимит, или он просит подождать ({', '.join(codes)}).")
            raise ZaykaError(f"Claude: ошибка ({', '.join(codes) or f'код выхода {p.returncode}'}).")
        if not isinstance(d.get("result"), str):
            raise ZaykaError("Claude: в ответе нет текста.")
        return Result(d["result"], d.get("session_id"), tokens(d))

    def models(self) -> dict:
        """Какие модели есть и какая работает, когда своей не выбрали. Запроса к модели при этом нет.
        Способ в документации Claude Code не описан, поэтому при любом сбое остаются короткие имена."""
        rows, more, bare = [], [], Claude({**self.cfg, "model": ""}, self.secrets)
        if self.auth == "gateway":
            more = links.listed(self.secret("GATEWAY_URL") + "/v1", self.secret("GATEWAY_TOKEN"))
        with contextlib.suppress(ZaykaError, OSError, ValueError, KeyError, TypeError, AttributeError), tempfile.TemporaryDirectory(prefix="zayka-models-") as d:
            p = common.spawn(self.command(None, ("--input-format", "stream-json", "--output-format", "stream-json", "--verbose")) + [
                "--no-session-persistence", "--setting-sources", self.cfg.get("setting_sources") or "", "--strict-mcp-config"], d, bare.env(), subprocess.DEVNULL)
            late = threading.Timer(LIST, common.stop, [p])
            late.start()
            try:
                p.stdin.write(json.dumps({"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}}) + "\n")
                p.stdin.flush()
                for line in p.stdout:
                    m = json.loads(line)
                    if m.get("type") == "control_response":
                        rows = [{"id": str(r["value"]), "title": str(r.get("displayName") or r["value"]), "real": str(r.get("resolvedModel") or "")}
                                for r in m["response"]["response"]["models"]]
                        break
            finally:
                late.cancel()
                common.stop(p)
        if any("/" in m["id"] for m in more):      # каталог чужих имён: короткие имена Claude сервис может не знать
            return {"now": "", "models": [{**m, "real": ""} for m in more]}
        now = next((r["real"] for r in rows if r["id"] == "default"), "")
        rows = [r for r in rows if r["id"] != "default"] or [{"id": a, "title": a.capitalize(), "real": ""} for a in ALIASES]
        have = {r["id"] for r in rows}
        return {"now": now, "models": rows + [{**m, "real": ""} for m in more if m["id"] not in have]}

    def probe(self, model: str | None = None) -> None:
        """Настоящий короткий ход: принял ли сервис ключ, есть ли модель и умеет ли она открывать файлы. Кроме этой папки ей ничего не видно."""
        with links.riddle() as (d, word, ask):
            p = common.spawn(self.command(model or self.cfg.get("model")) + [
                "--tools", "Read", "--permission-mode", "dontAsk", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
                "--no-session-persistence", "--max-turns", "3"], d, {**self.env(), "CLAUDE_CODE_MAX_RETRIES": "0"})
            out, err = common.communicate(p, ask, lambda: False, links.WAIT)
            with spend.on("setup"):
                self.paid(ending(out))
            got = self.parse(p, out, err)
        if word not in got.text:
            raise ZaykaError(links.DUMB)

    def check(self) -> str:
        exe, env = self.exe(), self.env()
        if self.auth != "login":
            what = "ключ API" if self.auth == "api_key" else "шлюз"
            return f"Claude Code: {what} задан, проверится первым ответом"
        try:
            r = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=30, env=env,
                               stdin=subprocess.DEVNULL)
            d = json.loads(r.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise ZaykaError(f"Claude: состояние входа не узнать ({type(e).__name__}).") from None
        if not isinstance(d, dict) or not d.get("loggedIn"):
            raise NotLoggedIn("Claude Code не вошёл в аккаунт. В терминале: claude auth login")
        return "Claude Code: вход выполнен"

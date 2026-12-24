"""Claude Code: один процесс `claude -p` на ход."""
from __future__ import annotations

import contextlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from ..api import NotLoggedIn, Result, ZaykaError
from .. import persona
from . import common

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
        return env

    def secret(self, name: str) -> str:
        if not self.secrets.get(name):
            raise NotLoggedIn(f"Claude: не задан {name}.")
        return self.secrets[name]

    def command(self, model: str | None) -> list[str]:
        return [self.exe(), "-p", "--output-format", "json"] + (["--model", model] if model else [])

    def run(self, text, session_id, *, system, workdir, ask, cancelled, turn="") -> Result:
        """ask не нужен: о разрешениях спрашивает хук, отдельным процессом и через базу. Ход он узнаёт из окружения."""
        env = common.turn_env(self.env(), turn or uuid.uuid4().hex)
        system = system.replace(persona.cli_command(), common.SHORT)
        sources, mcp = self.cfg.get("setting_sources") or "", bool(self.cfg.get("mcp"))
        settings = {
            "hooks": {
                "PermissionRequest": [{"hooks": [
                    {"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]}],
                # Код 2 запрещает действие: сломанный хук не должен молча пропускать всё подряд.
                "PreToolUse": [{"hooks": [{"type": "command", "command": python("zayka.brains.allow") + " || exit 2",
                                           "timeout": HOOK_TIMEOUT}]}]},
            # Read действует и на cat, grep, ls в Bash, Edit на любую запись
            "permissions": {"deny": [f"{tool}(/{d}/**)" for d in common.secret_dirs() for tool in ("Read", "Edit")]
                            + [f"Edit(/{d}/**)" for d in common.code_dirs()]}}
        cmd = self.command(self.cfg.get("model")) + (["--effort", self.cfg["effort"]] if self.cfg.get("effort") else []) + ["--permission-mode", "manual", "--setting-sources", sources,
                                "--settings", json.dumps(settings, ensure_ascii=False),
                                # иначе в продолженном разговоре навсегда остаётся system первого хода
                                "--system-prompt-snapshot", "off"]
        if not mcp:
            cmd.append("--strict-mcp-config")
        if session_id:
            cmd += ["--resume", session_id]

        def waiting():
            return any("permission-hook" in row[3] or "zayka.brains.allow" in row[3]
                       for pid, row in common.tree([p.pid]).items() if pid != p.pid)
        with private(system) as path:       # аргументы видны всем программам этого компьютера, файл нет
            p = common.spawn(cmd + ["--append-system-prompt-file", path], workdir, env)
            out, err = common.communicate(p, text, cancelled, common.turn_limit(), waiting, alive=True)
        # Claude ищет разговор до запроса к модели: пустой вывод и эта ошибка значат, что ход не начинался.
        if session_id and p.returncode and not out.strip() and \
                err.strip() == f"No conversation found with session ID: {session_id}":
            raise common.session_lost("Claude: прошлый разговор не найден. Начните новый: /new")
        return self.parse(p, out, err)

    def think(self, text, *, system, timeout=180) -> Result:
        # Claude Code сам вставляет в запрос файл, названный как @путь, даже без инструментов: проверено.
        # Чужое письмо так прочитало бы любой файл, поэтому после каждой @ ставим невидимый пробел.
        text = text.replace("@", "@" + GAP)
        env = self.env()
        with tempfile.TemporaryDirectory(prefix="zayka-think-") as d, private(system) as path:
            p = common.spawn(self.command(self.cfg.get("think_model") or self.cfg.get("model")) + [
                "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
                "--no-session-persistence", "--system-prompt-file", path], d, env)
            got = self.parse(p, *common.communicate(p, text, lambda: False, timeout))
        return Result(got.text.replace("@" + GAP, "@"), None, got.tokens)

    def parse(self, p, out: str, err: str) -> Result:
        """В ошибку попадают только служебные коды: в тексте может оказаться что угодно."""
        try:
            d = json.loads(out)
        except ValueError:
            d = None
        if not isinstance(d, dict):
            if "unknown option" in err:
                raise ZaykaError("Claude Code устарел, его нужно обновить: claude update")
            raise ZaykaError(f"Claude: непонятный ответ, код выхода {p.returncode}.")
        if p.returncode or d.get("is_error"):
            status, kind = d.get("api_error_status"), d.get("api_error_type") or d.get("api_error")
            if status == 401 or kind in ("no_credential", "authentication_error"):
                raise NotLoggedIn({"login": "Claude Code не вошёл в аккаунт. В терминале: claude auth login",
                                   "api_key": "Claude не принял ключ API.",
                                   "gateway": "Шлюз не принял токен."}[self.auth])
            codes = [str(c) for c in (status, kind, d.get("terminal_reason"), d.get("subtype"))
                     if c and c != "success" and re.fullmatch(r"\w{1,50}", str(c))]
            raise ZaykaError(f"Claude: ошибка ({', '.join(codes) or f'код выхода {p.returncode}'}).")
        if not isinstance(d.get("result"), str):
            raise ZaykaError("Claude: в ответе нет текста.")
        return Result(d["result"], d.get("session_id"), tokens(d))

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

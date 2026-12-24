"""Папка моста: её открывают в Claude Desktop. Настройки человека дополняем, а не заменяем."""
import json
import re
import shlex
import sys
from pathlib import Path

from ... import config, persona
from ...api import ZaykaError

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / "skills/zayka-bridge/SKILL.md"
HOOK_TIMEOUT = 3720   # владелец отвечает до часа, хук должен дождаться
SESSIONS = "mcp__ccd_session_mgmt__"
BEGIN, END = "<!-- zayka-bridge -->", "<!-- /zayka-bridge -->"


def zayka_home():
    return str(config.home().expanduser().absolute())


def hook_command(*args):
    """-P не даёт подложить в папку моста свой пакет zayka. ZAYKA_BRIDGE отличает мост от хода мозга."""
    return shlex.join(["/usr/bin/env", f"PYTHONPATH={ROOT}", f"ZAYKA_HOME={zayka_home()}", "ZAYKA_BRIDGE=1",
                       sys.executable, "-P", "-m", "zayka", *(args or ["permission-hook"])])


def seen_command():
    return hook_command("module", "desktop", "seen")


def is_ours(entry):
    return isinstance(entry, dict) and any(re.search(r"zayka (permission-hook|module desktop seen)$", str(h.get("command"))) for h in entry.get("hooks") or ()
                                           if isinstance(h, dict))


def merged(old):
    """Настройки человека плюс наши. Повторный запуск обновляет только наше."""
    def part(box, key, kind):
        got = box.setdefault(key, kind())
        if not isinstance(got, kind):
            raise ZaykaError(f"в settings.json раздел {key} непривычного вида, ничего не меняю")
        return got
    new = json.loads(json.dumps(old))
    if not isinstance(new, dict):
        raise ZaykaError("settings.json непривычного вида, ничего не меняю")
    part(new, "env", dict)["ZAYKA_HOME"] = zayka_home()
    hooks = part(part(new, "hooks", dict), "PermissionRequest", list)
    hooks[:] = [h for h in hooks if not is_ours(h)] + [
        {"hooks": [{"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}]}]
    after = part(new["hooks"], "PostToolUse", list)
    after[:] = [h for h in after if not is_ours(h)] + [
        {"matcher": SESSIONS + "list_sessions", "hooks": [{"type": "command", "command": seen_command(), "timeout": 30}]}]
    perms, run = part(new, "permissions", dict), f"{persona.cli_command()} module desktop"
    allow = part(perms, "allow", list)
    allow[:] = [r for r in allow if " module desktop " not in str(r)] + [
        f"Bash({run} next)", *(f"Bash({run} {c}:*)" for c in ("claim", "done", "fail"))]
    # Спрашивает хук моста: он видит настоящий адресат и текст. Одобренное через `send --to` он пропустит сам.
    for key, rules in (("ask", [SESSIONS + n for n in ("send_message", "stop_session", "archive_session",
                                                       "delete_session", "clear_session")] + ["SendMessage"]),
                       ("deny", [f"Read(/{zayka_home()}/secrets.json)"])):
        have = part(perms, key, list)
        have += [r for r in rules if r not in have]
    return new


def load(folder):
    path = folder / ".claude/settings.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise ZaykaError(f"не могу разобрать {path}, поэтому ничего не меняю") from None


def notes(old):
    run = f"{persona.cli_command()} module desktop"
    block = f"""{BEGIN}
# Мост Зайки

В этой папке работает мост между Telegram-помощником и сессиями Claude Desktop. На «включи мост Зайки» действуй по skill `zayka-bridge`.
Точные команды, вызывай их дословно, иначе на каждую придёт вопрос о разрешении:
- `{run} next`
- `{run} claim ID`
- `{run} done ID` и `{run} fail ID`, текст из stdin
{END}"""
    pattern = re.compile(re.escape(BEGIN) + ".*?" + re.escape(END), re.S)
    if pattern.search(old):
        return pattern.sub(lambda _: block, old, count=1)
    return f"{old.rstrip()}\n\n{block}\n" if old.strip() else block + "\n"


def prepare(folder):
    """Сначала всё проверяем и только потом пишем."""
    settings = merged(load(folder))
    guide = folder / "CLAUDE.md"
    try:
        text, skill = notes(guide.read_text() if guide.exists() else ""), SKILL.read_text()
    except (OSError, ValueError) as e:
        raise ZaykaError(f"папка моста не готова: {type(e).__name__}") from None
    config.write_private(folder / ".claude/settings.json", json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    config.write_private(folder / ".claude/skills/zayka-bridge/SKILL.md", skill)
    config.write_private(guide, text)


def ready(folder):
    """Хук на месте и указывает на эту установку."""
    try:
        hooks = load(folder)["hooks"]
        return all(any(h.get("command") == want for e in hooks[kind] if is_ours(e) for h in e["hooks"])
                   for kind, want in (("PermissionRequest", hook_command()), ("PostToolUse", seen_command())))
    except (ZaykaError, KeyError, TypeError, AttributeError):
        return False

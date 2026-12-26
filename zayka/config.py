"""Настройки и секреты. Всё личное живёт в ZAYKA_HOME, а не рядом с кодом."""
import contextlib
import copy
import fcntl
import json
import os
import tempfile
from pathlib import Path

DEFAULTS = {
    "name": "Зайка", "gender": "f", "language": "ru",
    "brain": "claude",
    "brains": {"claude": {"auth": "login", "model": "", "think_model": "sonnet", "judge_model": "", "effort": "",
                          "setting_sources": "user", "mcp": True},
               "codex": {"auth": "login", "model": "", "think_model": "", "judge_model": "", "effort": "", "think_effort": "medium", "sandbox": "workspace-write", "personal": False}},
    "workdir": "", "voice": {"enabled": True, "hint": ""},
    # places: группы, куда Зайку добавили. Пока её никуда не добавили, модуль ничего не делает.
    "modules": {"places": {"enabled": True}}, "extensions": [],
    # ask: без вопроса только чтение и своя папка; normal: ещё то, что судья счёл безвредным; trust: всё, кроме явно опасного.
    # bridge: "safe" пропускает без вопроса безвредное в сессиях Claude Desktop. Включает только владелец кнопкой в /settings.
    "permissions": {"level": "normal", "bridge": "ask", "secrets": False, "spare": False},
    # turn_hours: предел хода без признаков работы; остальное в секундах: когда отвечать рядом с занятой работой,
    # когда сказать, что она ещё идёт, и какой перерыв в связи делает нажатия кнопок устаревшими, сколько ждать судью.
    "limits": {"turn_hours": 4, "side_wait": 10, "nag_after": 600, "nag_again": 1800, "gap": 600, "judge": 45,
               # разговор больше стольких токенов сжимаем, когда владелец молчит столько секунд
               "tidy_from": 100_000, "tidy_after": 120},
}


def home() -> Path:
    return Path(os.environ.get("ZAYKA_HOME") or Path.home() / ".config/zayka")


def write_private(path: Path, text: str) -> None:
    """Атомарно и с правами 600."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def merge(base, over):
    out = copy.deepcopy(base)  # иначе правка настроек испортила бы DEFAULTS
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load() -> dict:
    p = home() / "config.json"
    return merge(DEFAULTS, json.loads(p.read_text()) if p.exists() else {})


def save(cfg: dict) -> None:
    write_private(home() / "config.json", json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")


@contextlib.contextmanager
def editing():
    """Прочитать, поправить, записать. Рядом настройки меняют служба, приложение и установщик, поэтому по одному."""
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(home() / "config.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        cfg = load()
        yield cfg
        save(cfg)


def secrets() -> dict:
    """TELEGRAM_BOT_TOKEN, OWNER_ID, ANTHROPIC_API_KEY, GATEWAY_URL, GATEWAY_TOKEN, CODEX_GATEWAY_URL, CODEX_GATEWAY_TOKEN."""
    p = home() / "secrets.json"
    if not p.exists():
        return {}
    if p.stat().st_mode & 0o077:
        raise SystemExit("файл secrets.json открыт другим пользователям, нужны права 600")
    return json.loads(p.read_text())


def set_secrets(**values) -> None:
    write_private(home() / "secrets.json", json.dumps({**secrets(), **values}))


def workdir(cfg: dict) -> Path:
    p = Path(cfg["workdir"]).expanduser() if cfg["workdir"] else Path.home() / "Zayka-work"
    p.mkdir(parents=True, exist_ok=True)
    return p

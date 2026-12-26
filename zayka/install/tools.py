"""Claude Code и Codex без Терминала: запускаем официальный установщик их авторов.

Он кладёт программу в папку человека, пароль администратора не нужен, а скачанное сверяет по SHA-256 сам."""
import subprocess
import tempfile
from pathlib import Path

from .. import config, net
from ..api import ZaykaError
from ..brains import common

URLS = {"claude": "https://claude.ai/install.sh", "codex": "https://chatgpt.com/codex/install.sh"}
NAMES = {"claude": "Claude Code", "codex": "Codex"}
TRIES, LONG = 3, 1800


def script(name):
    try:
        text = net.text(URLS[name])
    except net.Offline as e:
        text = ""
        if not e.refused:
            raise ZaykaError(f"{NAMES[name]} не скачался. Проверь интернет и попробуй ещё раз.") from None
    if not text.startswith("#!"):      # отказ или страница вместо установщика: так отвечают там, где сервис не работает
        raise ZaykaError(f"Сайт {NAMES[name]} не отдал установщик. Возможно, из твоей страны он недоступен.")
    return text


def put(name):
    with tempfile.TemporaryDirectory() as d:
        file = Path(d) / "install.sh"
        file.write_text(script(name))
        try:
            for _ in range(TRIES):      # внутри он качает сотни мегабайт и сам после обрыва не повторяет
                r = subprocess.run(["/bin/bash", str(file)], env={**common.clean_env(config.secrets()), "CODEX_NON_INTERACTIVE": "1"}, cwd=d,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=LONG)
                if not r.returncode:
                    return
        except subprocess.TimeoutExpired:
            raise ZaykaError(f"{NAMES[name]} ставится слишком долго. Проверь интернет и попробуй ещё раз.") from None
    raise ZaykaError(f"{NAMES[name]} не установился. Проверь интернет и место на диске и попробуй ещё раз.")

"""Проверка всего. Секреты не печатает, к ИИ с вопросами не обращается."""
import platform
import sys

from .. import config, core, registry, voice
from ..api import ZaykaError
from ..telegram import Telegram
from . import paths, service, setup
from . import voice as models


def base():
    home = config.home()
    yield (sys.version_info >= (3, 11), f"Python {platform.python_version()}", "нужен 3.11 или новее")
    yield (platform.system() == "Darwin" and platform.machine() == "arm64", "macOS на Apple Silicon", "другие системы не проверялись")
    root = paths.installed()
    yield bool(root), f"Код: версия {paths.version(root) if root else '-'}", "не установлен, запусти install.sh"
    for p in (home, home / "secrets.json"):
        yield (p.exists() and not p.stat().st_mode & 0o077, f"{p.name}: закрыт от других пользователей",
               "нет или открыт другим, нужны права 700 на папку и 600 на файл")


def telegram():
    sec = config.secrets()
    if not sec.get("TELEGRAM_BOT_TOKEN") or not sec.get("OWNER_ID"):
        raise ZaykaError("не настроен: zayka setup bot")
    me = Telegram(sec["TELEGRAM_BOT_TOKEN"], sec["OWNER_ID"]).call("getMe")
    yield True, f"Telegram: бот @{me['username']} отвечает", ""


def brain():
    yield True, setup.make(config.load()).check(), ""


def modules():
    cfg, failed = config.load(), []
    for m in registry.load(lambda n: core.context(n, cfg, core.make_brain(cfg)), cfg, failed):
        for ok, text in m.doctor():
            # Мост человек открывает, когда нужно: закрытый это не поломка.
            yield None if m.name == "desktop" and not ok and text.startswith("Мост закрыт") else ok, text, ""
    for name in failed:
        yield False, f"Модуль {name}: не загрузился", ""


def speech():
    if not config.load()["voice"]["enabled"]:
        yield True, "Голосовые: выключены", ""
        return
    lack = voice.missing()
    lack += [n for n in models.MODELS if n not in lack and not models.good(config.home() / "models" / n, n)]
    yield not lack, "Голосовые: программы и модели на месте", f"не хватает или повреждено: {', '.join(lack)}. zayka setup voice"


def running():
    yield bool(service.state()), "Служба работает", "не работает: zayka service status"
    yield service.state(service.OLD_LABEL) is None, "Прежний бот не мешает", f"запущен {service.OLD_LABEL}, он спорит за сообщения"


def redact(text, sec):
    """Последняя страховка: значение секрета не печатаем, откуда бы оно ни взялось."""
    for k, v in sec.items():
        if k not in ("OWNER_ID", "GATEWAY_URL", "CODEX_GATEWAY_URL") and v:
            text = text.replace(str(v), "[скрыто]")
    return text


PARTS = (("Основа", base), ("Telegram", telegram), ("ИИ", brain), ("Модули", modules), ("Голосовые", speech), ("Служба", running))


def rows(parts=PARTS):
    """[(раздел, True | None | False, текст)]. None: не поломка, но стоит знать."""
    try:
        sec = config.secrets()
    except (SystemExit, ValueError):
        sec = {}
    for title, part in parts:
        try:
            got = [(ok, text if ok or not why else f"{text}: {why}") for ok, text, why in part()]
        except (ZaykaError, SystemExit) as e:
            got = [(False, f"{title}: {e}")]
        except Exception as e:
            got = [(False, f"{title}: сбой проверки, {type(e).__name__}")]
        yield from ((title, ok, redact(text, sec)) for ok, text in got)


def main(argv):
    if not (config.home() / "config.json").exists():
        print("Зайка ещё не настроена. В Терминале: zayka setup")
        return 1
    bad = 0
    for _, ok, text in rows():
        bad += ok is False
        print("[ок]  " if ok else "[!]   " if ok is None else "[нет] ", text)
    print("\nВсё в порядке." if not bad else f"\nТребует внимания: {bad}.")
    return 1 if bad else 0

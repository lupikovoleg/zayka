"""Настройка в терминале. Секреты вводит человек, на экран они не выводятся."""
import contextlib
import io
import re
import secrets
import subprocess
import time
import urllib.parse
from pathlib import Path

from .. import brains, config, core, registry, store
from ..api import NotLoggedIn, ZaykaError
from ..brains import codex, common
from ..telegram import ApiError, Telegram
from . import paths, service, ui, voice

PAIR_TIME = 600       # сколько ждать код, секунд
PAIR_TRIES = 20       # столько чужих сообщений терпим: код из 8 цифр так не подобрать
NAME = re.compile(r"[^\W_][\w -]{0,29}")
MODULES = [           # (имя, вопрос, предупреждение, предлагать ли «да»)
    ("plaud", "Подключить диктофон Plaud?", "Скажешь «Зайка, …» (или имя, которое ты выбрал), и я сделаю. Остальные записи превращу "
     "в короткие итоги. Расшифровки, и чужая речь в них, уйдут выбранному ИИ. Чей голос, я не различаю, поэтому на важное спрошу кнопкой. "
     "Нужна программа @plaud-ai/cli.", True),
    ("inbox", "Подключить почту и личный Telegram?", "Почту только читаю, а в Telegram от твоего имени пишу, только когда нажмёшь «Отправить». Отобранные письма и сообщения, "
     "вместе с именами, адресами и названиями вложений, уходят выбранному ИИ и его поставщику, а ради договорённостей раз в день и новые личные сообщения. Не включай, если переписку "
     "нельзя передавать третьим лицам. Вход в личный Telegram даёт программе доступ ко всем твоим чатам. "
     "За группами и каналами следит, только если сам их добавишь.", False),
    ("memory", "Включить память?", "Зайка хранит заметки о тебе и твоих правилах на этом Mac. "
     "Выбранный ИИ получает их вместе с командами.", True),
    ("history", "Разрешить читать диалоги Claude Code и Codex на этом Mac?", "Прочитанное уйдёт выбранному ИИ и его "
     "поставщику, даже если диалог шёл с другим. Ключи и пароли в диалогах скрываются, но не все.", False),
    ("scout", "Включить сторожа?", "Сам предлагает помощь, следит за твоими сайтами и проверяет дела по расписанию. Для этого "
     "отправляет выбранному ИИ отрывки диалогов Claude Code и Codex и расходует подписку.", False),
    ("images", "Включить рисование картинок?", "Рисует Codex, даже если команды выполняет Claude. Описание и исходная "
     "картинка уйдут в OpenAI и потратят лимит твоего аккаунта. Нужен вход в Codex.", False),
    ("desktop", "Подключить мост к Claude Desktop?", "Через открытую сессию Claude Desktop Зайка сможет читать другие "
     "его сессии и писать в них. Прочитанное попадёт выбранному ИИ и в Telegram. Модуль создаст свою папку, "
     "обычно ~/Zayka-bridge.", False),
    ("calendar", "Подключить Календарь Apple?", "Скажешь «поставь стоматолога на пятницу в 15:00», и событие появится в отдельном календаре рядом "
     "с твоим основным. Чужие события меняются только после твоей кнопки, гостей никто не зовёт. Названия, время, места и заметки "
     "уйдут выбранному ИИ. macOS спросит о доступе, нужны бесплатные инструменты Apple (xcode-select --install).", False),
]


# ---------- бот ----------

def bot_id(token):
    return token.partition(":")[0]


def agreed(who):
    return ui.yes(f"Код пришёл от: {who}. Это ты?")


def shown(username, code):
    print(f"\nОткрой своего бота и отправь ему этот код: {code}\nИли открой ссылку и нажми «Старт»: "
          f"https://t.me/{username}?start={code}\nКод действует 10 минут, никому его не показывай. Жду...")


def pair(tg, username, show=shown, agree=agreed, go=lambda: True):
    """Владельцем станет тот, кто пришлёт боту одноразовый код с экрана. Возвращает (id, следующий offset)."""
    code = f"{secrets.randbelow(10**8):08}"
    show(username, code)
    end, offset, tries = time.monotonic() + PAIR_TIME, 0, 0
    while go() and time.monotonic() < end and tries < PAIR_TRIES:
        for upd in tg.call("getUpdates", wait=40, timeout=20, offset=offset, allowed_updates=["message"]):
            offset, m = upd["update_id"] + 1, upd.get("message") or {}
            who = m.get("from") or {}
            if (m.get("chat") or {}).get("type") != "private" or who.get("is_bot") or not who.get("id"):
                continue
            got = (m.get("text") or "").removeprefix("/start").strip()
            if secrets.compare_digest(got.encode(), code.encode()):
                name = " ".join(filter(None, (who.get("first_name"), who.get("last_name"))))
                login = f" (@{who['username']})" if who.get("username") else ""
                if agree(f"{''.join(c for c in name if c.isprintable())}{login}"):
                    return who["id"], offset
                raise SystemExit("Тогда ничего не сохранено. Запусти настройку ещё раз, код будет новый.")
            tries += bool(got)
    raise SystemExit("Правильный код не пришёл. Ничего не сохранено, запусти настройку ещё раз.")


def bot(cfg):
    print("\nБот в Telegram.")
    sec = config.secrets()
    old = sec.get("TELEGRAM_BOT_TOKEN", "")
    if old and sec.get("OWNER_ID") and not ui.yes("Бот уже подключён. Заменить токен или бота?"):
        return
    print("Открой в Telegram @BotFather, отправь /newbot и скопируй токен. Вставь его сюда, а не в чат с ИИ.")
    token = ui.secret("Токен бота")
    if not re.fullmatch(r"\d{5,}:[\w-]{30,}", token, re.ASCII):
        raise SystemExit("Это не похоже на токен бота. Ничего не сохранено.")
    tg = Telegram(token, 0)
    try:
        username = tg.call("getMe")["username"]
        print(f"Это бот @{username}.")
        if old and sec.get("OWNER_ID") and bot_id(old) == bot_id(token):  # тот же бот, владелец прежний
            config.set_secrets(TELEGRAM_BOT_TOKEN=token)
            return
        owner, offset = pair(tg, username)
    except ApiError as e:
        raise SystemExit({401: "Telegram не принял токен. Ничего не сохранено.",
                          404: "Telegram не принял токен. Ничего не сохранено.",
                          409: "Этого бота уже слушает другая программа. Останови её или создай нового бота."}
                         .get(e.code, f"Telegram не ответил ({e}). Проверь связь и повтори.")) from None
    adopt(token, owner, offset)
    print("Бот подключён. Слушаться он будет только тебя.")


def adopt(token, owner, offset):
    """Новый бот или новый владелец."""
    service.bootout()  # иначе служба со старым токеном перезапишет отметку о прочитанном
    config.set_secrets(TELEGRAM_BOT_TOKEN=token, OWNER_ID=owner)
    con = store.connect()
    with con:  # счётчик у каждого бота свой, а сообщение с кодом командой не является
        store.put(con, "offset", offset)
        store.put(con, "met", False)    # новый владелец: Зайка представится сама
        store.put(con, "menu", None)
    con.close()


# ---------- мозг ----------

def gateway_url(text):
    u = urllib.parse.urlsplit(text)
    local = u.hostname in ("localhost", "127.0.0.1", "::1")
    if not u.hostname or u.username or u.query or u.fragment or u.scheme not in ("https", "http") or (u.scheme == "http" and not local):
        raise SystemExit("Нужен адрес вида https://... без пароля внутри. Ничего не сохранено.")
    return text.rstrip("/")


def keep_secret(sec, key, question):
    """Пустой ввод оставляет прежнее значение."""
    got = ui.secret(question + (", Enter оставит прежний" if sec.get(key) else "")) or sec.get(key, "")
    if not re.fullmatch(r"[!-~]{8,}", got):
        raise SystemExit("Это не похоже на ключ. Ничего не сохранено.")
    return got


def brain(cfg):
    now = cfg["brain"] if cfg["brain"] == "codex" else cfg["brains"]["claude"]["auth"]
    kind = ui.choose("\nКакой ИИ будет выполнять команды?", [
        ("login", "Claude Code, вход в свой аккаунт Claude"), ("api_key", "Claude Code, ключ API Anthropic"),
        ("gateway", "Claude Code, свой шлюз с адресом и токеном"), ("codex", "Codex, вход в свой аккаунт ChatGPT")], now)
    sec, new = config.secrets(), {}
    if kind == "api_key":
        new["ANTHROPIC_API_KEY"] = keep_secret(sec, "ANTHROPIC_API_KEY", "Ключ API")
    elif kind == "gateway":
        print("Шлюз видит всё, что получает ИИ, включая письма. Указывай только тот, которому доверяешь.")
        new["GATEWAY_URL"] = gateway_url(ui.ask("Адрес шлюза", sec.get("GATEWAY_URL", "")))
        if sec.get("GATEWAY_URL") not in (None, new["GATEWAY_URL"]):
            sec.pop("GATEWAY_TOKEN", None)  # токен от одного адреса другому не отправляем
        new["GATEWAY_TOKEN"] = keep_secret(sec, "GATEWAY_TOKEN", "Токен шлюза")
    if new:
        config.set_secrets(**new)
    cfg["brain"] = "codex" if kind == "codex" else "claude"
    if kind != "codex":
        cfg["brains"]["claude"]["auth"] = kind
    config.save(cfg)
    check_brain(cfg)


def make(cfg):
    given = {k: v for k, v in config.secrets().items() if k not in ("TELEGRAM_BOT_TOKEN", "OWNER_ID")}
    return brains.create(cfg["brain"], cfg["brains"][cfg["brain"]], given)


def check_brain(cfg):
    for attempt in range(2):
        try:
            return print(make(cfg).check())
        except NotLoggedIn as e:
            print(e)
            if attempt or cfg["brain"] == "codex" or cfg["brains"]["claude"]["auth"] != "login":
                break
            if not ui.yes("Открыть вход сейчас?", True):
                break
            b = make(cfg)
            subprocess.run([b.exe(), "auth", "login"], env=b.env(), check=False)
        except ZaykaError as e:
            print(e)
            break
    print("Настройку можно продолжить, но до входа Зайка не сможет выполнять команды. Проверка: zayka doctor")


# ---------- имя, модули, служба ----------

def persona(cfg):
    print()
    name = ui.ask("Имя помощника", cfg["name"])
    if not NAME.fullmatch(name):
        raise SystemExit("Имя: до 30 букв, цифр, пробелов и дефисов.")
    cfg["name"] = name
    cfg["gender"] = ui.choose("Как помощник говорит о себе?", [("f", "сделала"), ("m", "сделал")], cfg["gender"])
    cfg["language"] = ui.choose("Язык ответов и голосовых:", [("ru", "русский"), ("en", "English")], cfg["language"])


def offered(name, package):
    """Предлагаем только то, что здесь заработает."""
    if name == "images":
        return bool(common.find("codex", *codex.APPS))
    return getattr(package, "available", lambda: True)()


def make_module(name, cfg):
    return registry.package(name, cfg).create(core.context(name, cfg, core.make_brain(cfg)))


def refresh(cfg):
    """В папке моста записаны полные пути к коду и Python. После обновления их надо переписать, вопросов это не задаёт."""
    if cfg["modules"].get("desktop", {}).get("enabled") is not True:
        return True
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            make_module("desktop", cfg).setup()
        return True
    except (Exception, SystemExit):
        return False


def modules(cfg):
    for name, question, warning, default in MODULES:
        if not (Path(registry.__file__).parent / "modules" / name / "__init__.py").exists():
            continue
        mine = cfg["modules"].setdefault(name, {})
        on = mine.get("enabled") is True
        if not on and not offered(name, registry.package(name, cfg)):
            continue
        print(f"\n{warning}")
        if on:
            if not ui.yes(f"Модуль {name} уже включён. Оставить?", True):
                mine["enabled"] = False
                config.save(cfg)
                continue
            if not ui.yes("Настроить его заново?"):
                continue
        elif not ui.yes(question, default and "enabled" not in mine):
            mine["enabled"] = False
            continue
        before = config.load()["modules"].get(name, {})
        try:
            make_module(name, cfg).setup()
        except (ZaykaError, SystemExit) as e:
            print(e)
            print(f"Модуль {name} {'остался включён, как был' if on else 'пока выключен'}. Повторить: zayka setup modules")
            continue
        # Модуль мог сам дописать свой раздел в файл: берём изменённое, иначе наше сохранение его затрёт.
        mine.update({k: v for k, v in config.load()["modules"].get(name, {}).items() if before.get(k) != v})
        mine["enabled"] = True
        config.save(cfg)


def launch(cfg):
    if not paths.installed():
        return print(f"\nКод не установлен в {paths.prefix()}, поэтому службу не ставлю. Сначала install.sh")
    if service.plist().exists():
        print("\nПерезапускаю службу с новыми настройками.")
    if service.plist().exists() or ui.yes("\nЗапустить Зайку как фоновую службу? Она будет стартовать при входе в систему и не даст "
              "Mac уснуть от бездействия.", True):
        service.install()
        service.report()


STEPS = {"bot": bot, "brain": brain, "persona": persona, "modules": modules, "voice": voice.setup, "service": launch}


def main(argv):
    if argv == ["--refresh"]:  # вызывает update уже из новой версии
        return 0 if refresh(config.load()) else 1
    if bad := [a for a in argv if a not in STEPS]:
        raise SystemExit(f"Нет такого шага: {', '.join(bad)}. Есть: {', '.join(STEPS)}")
    ui.need_terminal()
    service.refuse_inside()
    was = service.state() is not None
    cfg = config.load()
    try:
        for name in argv or STEPS:
            STEPS[name](cfg)
            config.save(cfg)
        if was and argv and "service" not in argv:
            print("\nПерезапускаю службу с новыми настройками.")
            service.bootout()
            service.bootstrap()
            service.report()
    finally:  # прервали на середине: служба не должна остаться выключенной
        if was and service.state() is None:
            service.bootstrap()
    print("\nГотово. Открой своего бота в Telegram, дальше всё там. Проверка: zayka doctor")

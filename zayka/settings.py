"""Знакомство, /settings и /help. Одно сообщение меняется на месте, а меняет его только нажатие владельца.

Экран это (текст, кнопки). Кнопки: s:<что>:<значение>. Пока идёт знакомство, в базе стоит hello."""
import re
import time
from pathlib import Path

from . import config, grants, permissions, persona, store

NAME = re.compile(r"[^\W_][\w -]{0,29}")
NAMING = 600                                    # столько ждём имя следующим сообщением
WORDS, HELP = ("настройки", "settings"), ("помощь", "help")
LEVELS = {"ask": ("Чаще", "More often"), "normal": ("Обычно", "Normal"), "trust": ("Реже", "Less often")}
BRIDGE = {"ask": ("Спрашивать обо всём", "Ask about everything"), "safe": ("Безопасное без вопроса", "Safe things without asking")}
SECRETS = {"on": ("Присылать по моей просьбе", "Send when I ask"), "off": ("Не присылать", "Do not send")}
NEVER = {**LEVELS, "free": ("Никогда", "Never")}      # в знакомстве не предлагаем
MODELS = {"": ("Как в Claude Code", "As in Claude Code"), "opus": ("Opus, вдумчивая", "Opus, thorough"),
          "sonnet": ("Sonnet, быстрее", "Sonnet, faster"), "haiku": ("Haiku, самая быстрая", "Haiku, fastest")}
MODULES = {"memory": ("Память", "Memory"), "scout": ("Сторож", "Watcher"), "history": ("Прошлые диалоги", "Past chats"),
           "images": ("Картинки", "Pictures"), "plaud": ("Диктофон Plaud", "Plaud recorder"), "inbox": ("Почта и Telegram", "Mail and Telegram"),
           "calendar": ("Календарь", "Calendar"), "desktop": ("Claude Desktop", "Claude Desktop")}
SIMPLE = ("memory", "scout", "history", "images")   # включаются кнопкой: ни входа, ни ключей не нужно
MENU = [("help", "Что я умею", "What I can do"), ("settings", "Настройки", "Settings"), ("status", "Чем занимаюсь", "What I am doing"),
        ("new", "Начать новый разговор", "Start a new conversation"), ("stop", "Остановить работу", "Stop the work")]
TEXTS = {
    "hello": ("<b>Привет! Я {name}, помощ{ница|ник} на твоём Mac</b>\nПиши или говори обычными словами, а я сделаю: найду, "
              "разберу файлы, напомню, проверю.\n\nОставить мне это имя?",
              "<b>Hi! I'm {name}, the assistant on your Mac</b>\nWrite or speak in plain words and I'll do it: find things, handle files, "
              "remind, check.\n\nKeep this name?"),
    "keep": ("Оставить", "Keep"), "other": ("Другое имя", "Another name"), "back": ("Назад", "Back"), "done": ("Готово", "Done"),
    "ready": ("<b>Готово, можно начинать</b>\nНапример: «Напомни завтра в 10 позвонить маме» или пришли файл и скажи, что с ним сделать.\n\n"
              "Что ещё умею: /help\nПоменять: /settings",
              "<b>All set</b>\nFor example: “Remind me tomorrow at 10 to call mom”, or send a file and say what to do with it.\n\n"
              "What else I can do: /help\nChange things: /settings"),
    "name_ask": ("<b>Как меня звать?</b>\nНапиши имя следующим сообщением.", "<b>What should I be called?</b>\nSend the name as your next message."),
    "name_bad": ("Имя не поменял{а|}: нужно до 30 букв, без особых знаков. Попробовать ещё раз: /settings",
                 "The name is unchanged: up to 30 letters, no special characters. Try again: /settings"),
    "gender": ("<b>Теперь меня зовут {name}</b>\nКак мне говорить о себе?", "<b>My name is {name} now</b>\nHow should I speak of myself in Russian?"),
    "f": ("Я сделала", "Female"), "m": ("Я сделал", "Male"),
    "level": ("<b>Как часто спрашивать разрешение?</b>\n• <b>Чаще:</b> обо всём, что что-то меняет\n• <b>Обычно:</b> только о важном\n"
              "• <b>Реже:</b> лишь о явно опасном\n\nПрочитать и посмотреть могу и так.",
              "<b>How often should I ask permission?</b>\n• <b>More often:</b> about anything that changes something\n• <b>Normal:</b> only about what matters\n"
              "• <b>Less often:</b> only about clearly dangerous things\n\nReading and looking never needs a question."),
    "level_free": ("\n• <b>Никогда:</b> всё делаю сам{а|}", "\n• <b>Never:</b> I do everything on my own"),
    "free": ("<b>Делать всё без вопросов?</b>\nПо твоей просьбе буду сразу удалять, отправлять, платить, ставить программы и править себя. "
             "Ошибку не всегда можно отменить.\n\nОткажусь, только если увижу, что на опасное действие меня подбивает чужой текст, например письмо.\n\n"
             "<i>Сессий Claude Desktop это не касается, у них своя настройка.</i>",
             "<b>Do everything without questions?</b>\nWhen you ask for something, I will delete, send, pay, install and change myself right away. "
             "A mistake cannot always be undone.\n\nI will refuse only when I see that someone else's text, such as an email, is pushing me into something dangerous.\n\n"
             "<i>Claude Desktop sessions are not affected, they have their own setting.</i>"),
    "secrets": ("<b>Присылать сюда твои пароли и коды?</b>\nЕсли включить, по твоей просьбе найду пароль, код входа или ключ и пришлю в этот чат. Больше никому.\n\n"
                "Сообщение останется в Telegram. Увидел и скопировал: лучше удали.",
                "<b>Send your passwords and codes here?</b>\nIf turned on, I will find a password, a sign-in code or a key when you ask and send it to this chat. To no one else.\n\n"
                "The message stays in Telegram, so it is better to delete it once you have copied it."),
    "b_secrets": ("Пароли и коды", "Passwords and codes"),
    "b_free": ("Да, не спрашивать", "Yes, don't ask"),
    "free_on": ("<b>Теперь делаю всё без вопросов</b>\nЧто сделано: /status\nВернуть вопросы: /settings → «Вопросы»",
                "<b>I now do everything without questions</b>\nWhat was done: /status\nBring questions back: /settings → “Questions”"),
    "help_ask": ("О важном сначала спрошу кнопкой.", "I ask with a button before anything important."),
    "help_free": ("Делаю всё без вопросов: так выбрано в настройках.", "I do everything without questions: that is how it is set."),
    "b_done": ("Что сделано", "What was done"), "done_what": ("действие без описания", "an action without a description"),
    "done_list": ("<b>За сутки без вопроса: {n}</b>", "<b>Without a question in the last day: {n}</b>"),
    "b_bridge": ("Сессии Claude Desktop", "Claude Desktop sessions"),
    "bridge": ("<b>Сессии Claude Desktop</b>\nБезопасное в папке проекта можно пропускать без вопроса. Проверяет ИИ, и изредка он может пропустить лишнее. "
               "Удаление, GitHub, серверы, ключи и отправка всегда с вопросом.\n\nЗа сутки без вопроса: {n}.",
               "<b>Claude Desktop sessions</b>\nSafe things inside the project folder can go without a question. An AI checks them and may occasionally let "
               "something through. Deleting, GitHub, servers, keys and sending always need a question.\n\nWithout a question in the last day: {n}."),
    "b_passed": ("Что прошло", "What went through"),
    "passed": ("<b>За сутки без вопроса: {n}</b>", "<b>Without a question in the last day: {n}</b>"),
    "passed_what": ("безвредное действие", "a harmless action"),
    "home": ("<b>Настройки</b>\n• Имя: <b>{name}</b>\n• Спрашивать разрешение: <b>{level}</b>\n• Модель: <b>{model}</b>\n• Умения: <b>{modules}</b>",
             "<b>Settings</b>\n• Name: <b>{name}</b>\n• Ask permission: <b>{level}</b>\n• Model: <b>{model}</b>\n• Skills: <b>{modules}</b>"),
    "b_name": ("Имя", "Name"), "b_level": ("Вопросы", "Questions"), "b_model": ("Модель", "Model"), "b_modules": ("Умения", "Skills"),
    "b_update": ("Обновить до {v}", "Update to {v}"), "nothing": ("пока ничего", "nothing yet"),
    "closed": ("<b>Настройки сохранены</b>\nВернуться: /settings", "<b>Settings saved</b>\nOpen again: /settings"),
    "model": ("<b>Какой моделью думать?</b>\nСейчас: <b>{model}</b>. Чем вдумчивее, тем дольше и тем больше тратится подписка.",
              "<b>Which model should I think with?</b>\nNow: <b>{model}</b>. The more thorough, the slower and the more of your plan it uses."),
    "codex": ("<b>Сейчас думает Codex</b>\nМодель: <b>{model}</b>.", "<b>Codex is thinking now</b>\nModel: <b>{model}</b>."),
    "codex_own": ("как в самом Codex", "as set in Codex"),
    "codex_mcp": ("\nСервисы, подключённые к самому Codex, мне недоступны.", "\nServices connected to Codex itself are not available to me."),
    "modules": ("<b>Что я умею</b>\nГалочкой отмечено включённое. Нажми, чтобы узнать подробнее.",
                "<b>My skills</b>\nA check mark means it is on. Tap one to learn more."),
    "on": ("Включить", "Turn on"), "off": ("Выключить", "Turn off"),
    "soon": ("\n\n<i>Подействует, как только закончу текущие дела.</i>", "\n\n<i>This takes effect as soon as I finish what I'm doing.</i>"),
    "sw_tidy": ("Навожу порядок в памяти сам{а|}", "Tidy my memory by myself"), "sw_tidy_tell": ("Пишу, что изменилось", "Tell what changed"),
    "sw_thoughts": ("Оставляю себе свои мысли", "Keep thoughts of my own"),
    "sw_debts": ("Веду договорённости", "Keep track of promises"),
    "about_tidy": ("\n\nРаз в день перечитываю наши разговоры, записываю важное, убираю повторы и устаревшее.",
                   "\n\nOnce a day I reread our talks, write down what matters and remove what is repeated or outdated."),
    "about_debts": ("\n\nРаз в день читаю новые личные сообщения в Telegram и записываю, кто кому что обещал.",
                    "\n\nOnce a day I read new private Telegram messages and note who promised what to whom."),
    "is_on": ("Включено.", "It is on."),
    "terminal": ("Здесь нужен вход или ключ, поэтому включить можно только на компьютере. Открой программу «Терминал» и введи:\n"
                 "<code>zayka setup modules</code>",
                 "This needs a login or a key, so it is turned on at the computer. Open Terminal and type:\n<code>zayka setup modules</code>"),
    "help": ("<b>Что я умею</b>\nРаботаю на твоём Mac. Пиши, диктуй, присылай фото и файлы: команд учить не нужно.\n\n"
             "<b>Например</b>\n• «Напомни завтра в 10 позвонить маме»\n• «Собери эти фото в один PDF»\n"
             "• «Найди на компьютере договор аренды и скажи, когда он кончается»\n• «Каждую пятницу собирай расходы в таблицу и присылай»\n• «Сравни цены на такой чайник»\n\n"
             "О важном сначала спрошу кнопкой. Чего не умею, могу научиться: просто попроси.\n\n"
             "/settings: имя, вопросы, умения\n/status: чем занимаюсь\n/new: новый разговор\n«стоп»: всё остановить",
             "<b>What I can do</b>\nI work on your Mac. Type, dictate, send photos and files: there are no commands to learn.\n\n"
             "<b>For example</b>\n• “Remind me tomorrow at 10 to call mom”\n• “Put these photos into one PDF”\n"
             "• “Find the rental agreement on my computer and tell me when it ends”\n• “Every Friday put my expenses into a table and send it”\n• “Compare prices for this kettle”\n\n"
             "I ask with a button before anything important. If I can't do something, just ask me to learn it.\n\n"
             "/settings: name, questions, skills\n/status: what I am doing\n/new: new conversation\n“stop”: stop everything"),
}


def t(cfg, key, **kw):
    return persona.pick(cfg, TEXTS[key], **{k: permissions.soft(v, 200) for k, v in kw.items()})


def label(cfg, pair):
    return pair[0 if cfg["language"] == "ru" else 1]


def change(cfg, *path, value):
    """В файл и в работающие настройки. Файл читаем заново: его мог поменять установщик."""
    with config.editing() as fresh:
        for root in (fresh, cfg):
            for key in path[:-1]:
                root = root.setdefault(key, {})
            root[path[-1]] = value


# ---------- экраны ----------

def options(cfg, verb, choices, now):
    return [[("✓ " if key == now else "") + label(cfg, pair), f"s:{verb}:{key}"] for key, pair in choices.items()]


def packages():
    """Модули, которые есть в этой версии."""
    root = Path(__file__).parent / "modules"
    return [n for n in MODULES if (root / n / "__init__.py").exists()]


def is_on(cfg, name):
    return cfg["modules"].get(name, {}).get("enabled") is True


def model(cfg):
    now = cfg["brains"][cfg["brain"]].get("model") or ""
    if cfg["brain"] == "codex":
        return now or label(cfg, TEXTS["codex_own"])
    return label(cfg, MODELS[now]) if now in MODELS else now


def home(con, cfg):
    from . import news
    on = ", ".join(label(cfg, MODULES[n]) for n in packages() if is_on(cfg, n))
    level = cfg["permissions"].get("level")
    buttons = [[label(cfg, TEXTS[f"b_{k}"]), f"s:{k}"] for k in ("name", "level", "secrets", "model", "modules")]
    if v := news.waiting(con):
        buttons.append([t(cfg, "b_update", v=v), f"u:go:{v}"])
    return t(cfg, "home", name=cfg["name"], level=label(cfg, NEVER.get(level, LEVELS["ask"])).lower(), model=model(cfg),
             modules=on or label(cfg, TEXTS["nothing"])), [*buttons, [t(cfg, "done"), "s:close"]]


def back(cfg, to="home"):
    return [[t(cfg, "back"), f"s:{to}"]]


def level_screen(con, cfg):
    hello = store.get(con, "hello")
    text = t(cfg, "level") if hello else t(cfg, "level").replace("\n\n", t(cfg, "level_free") + "\n\n")
    return text, options(cfg, "level", LEVELS if hello else NEVER, cfg["permissions"].get("level")) + (
        [] if hello else [[t(cfg, "b_bridge"), "s:bridge"]] * is_on(cfg, "desktop") + back(cfg))


def secrets_screen(cfg):
    return t(cfg, "secrets"), options(cfg, "secrets", SECRETS, "on" if cfg["permissions"].get("secrets") is True else "off") + back(cfg)


def bridge_screen(con, cfg):
    n = len(grants.day(con))
    return t(cfg, "bridge", n=n), options(cfg, "bridge", BRIDGE, "safe" if cfg["permissions"].get("bridge") == "safe" else "ask") + [
        [t(cfg, "b_passed"), "s:passed"]] * bool(n) + back(cfg, "level")


def passed_text(con, cfg, bridge=True):
    """Что сделано без вопроса: сессиями Claude Desktop, словами судьи, или самой Зайкой, её словами."""
    rows, names = grants.day(con, bridge), permissions.titles()
    lines = []
    for at, turn, what in rows[:30]:
        name = names.get(turn.removeprefix(permissions.BRIDGE))
        lines.append(f"• {time.strftime('%H:%M', time.localtime(at))} " + permissions.soft(f"«{name}»: " if name else "", 60)
                     + permissions.soft(what or label(cfg, TEXTS["passed_what" if bridge else "done_what"]), 200))
    return "\n".join([t(cfg, "passed" if bridge else "done_list", n=len(rows)), *lines, *["…"] * (len(rows) > 30)])


def model_screen(cfg):
    if cfg["brain"] == "codex":
        return t(cfg, "codex", model=model(cfg)) + ("" if cfg["brains"]["codex"].get("personal") else t(cfg, "codex_mcp")), back(cfg)
    return t(cfg, "model", model=model(cfg)), options(cfg, "model", MODELS, cfg["brains"]["claude"].get("model") or "") + back(cfg)


def modules_screen(cfg):
    return t(cfg, "modules"), [[("✓ " if is_on(cfg, n) else "") + label(cfg, MODULES[n]), f"s:module:{n}"] for n in packages()] + back(cfg)


def by_button(cfg, name):
    """Включить можно и отсюда: вход не нужен или уже был сделан."""
    from .install import setup
    return cfg["modules"].get(name, {}).get("ready") or name in SIMPLE and (name != "images" or setup.offered(name, None))


SWITCHES = {"memory": ("tidy", "tidy_tell", "thoughts"), "inbox": ("debts",)}       # что ещё можно выключить внутри умения. Нет в настройках: включено


def switched(cfg, name, key):
    return cfg["modules"].get(name, {}).get(key) is not False


def module_screen(cfg, name, more=""):
    from .install import setup
    about, on = next((m[2] for m in setup.MODULES if m[0] == name), ""), is_on(cfg, name)
    text = f"<b>{label(cfg, MODULES[name])}</b>\n{permissions.soft(about)}"
    if on:
        text += "".join(t(cfg, f"about_{k}") for k in SWITCHES.get(name, ()) if f"about_{k}" in TEXTS) + "\n\n" + t(cfg, "is_on")
    elif not by_button(cfg, name):
        return f"{text}\n\n{t(cfg, 'terminal')}", back(cfg, "modules")
    extra = [[("✓ " if switched(cfg, name, k) else "") + t(cfg, f"sw_{k}"), f"s:switch:{name}-{k}"] for k in SWITCHES.get(name, ())
             if on and (k not in ("tidy_tell", "thoughts") or switched(cfg, name, "tidy"))]
    return text + more, [*extra, [t(cfg, "off" if on else "on"), f"s:{'off' if on else 'on'}:{name}"], *back(cfg, "modules")]


def gender_screen(cfg):
    return t(cfg, "gender", name=cfg["name"]), [[t(cfg, "f"), "s:gender:f"], [t(cfg, "m"), "s:gender:m"], [t(cfg, "other"), "s:name"]]


# ---------- знакомство ----------

def greet(con, cfg):
    """При запуске, один раз. met: False у нового владельца; если отметки нет, но переписка уже была, мы знакомы."""
    met = store.get(con, "met")
    if met or met is None and con.execute("SELECT 1 FROM inbox").fetchone():
        if met is None:
            store.put(con, "met", True)
        return
    store.put(con, "met", True)
    store.put(con, "hello", True)
    store.notify(con, t(cfg, "hello", name=cfg["name"]), [[t(cfg, "keep"), "s:hello"], [t(cfg, "other"), "s:name"]], html=True)


# ---------- команды и нажатия ----------

def command(con, cfg, text):
    """True: сообщение было для настроек."""
    asked = store.get(con, "naming", 0)
    if asked:
        store.put(con, "naming", 0)
    word, bare = text.split()[0].split("@")[0].lower(), text.lower().strip(" .!?/")
    if word == "/settings" or bare in WORDS:
        store.put(con, "hello", False)      # знакомство бросили на полпути
        screen = home(con, cfg)
    elif word == "/help" or bare in HELP:
        text = t(cfg, "help")
        screen = text.replace(t(cfg, "help_ask"), t(cfg, "help_free")) if cfg["permissions"].get("level") == "free" else text, None
    elif time.time() - asked < NAMING and not text.startswith("/"):
        name = " ".join(text.strip(" .!?«»\"").split())
        if NAME.fullmatch(name):
            change(cfg, "name", value=name)
            screen = gender_screen(cfg)
        else:
            screen = t(cfg, "name_bad"), None
    else:
        return False
    store.notify(con, *screen, html=True)
    return True


def press(con, cfg, arg):
    """Новый экран или None, если такой кнопки уже нет."""
    verb, _, value = arg.partition(":")
    store.put(con, "naming", time.time() if verb == "name" else 0)
    greeting = store.get(con, "hello")
    if verb == "home":
        return home(con, cfg)
    if verb == "close":
        return t(cfg, "closed"), []
    if verb == "hello":
        return level_screen(con, cfg) if greeting else None
    if verb == "name":
        return t(cfg, "name_ask"), [] if greeting else back(cfg)
    if verb == "gender" and value in ("f", "m"):
        change(cfg, "gender", value=value)
        return level_screen(con, cfg) if greeting else home(con, cfg)
    if verb == "level" and not value:
        return level_screen(con, cfg)
    if verb == "level" and value == "free" and not greeting:
        return t(cfg, "free"), [[t(cfg, "b_free"), "s:free"], *back(cfg, "level")]
    if verb == "free" and not greeting:
        store.put(con, "free", True)
        change(cfg, "permissions", "level", value="free")
        store.notify(con, t(cfg, "free_on"), html=True)
        return home(con, cfg)
    if verb == "level" and value in LEVELS:
        store.put(con, "free", False)
        change(cfg, "permissions", "level", value=value)
        store.put(con, "hello", False)
        return (t(cfg, "ready"), []) if greeting else home(con, cfg)
    if verb == "bridge" and is_on(cfg, "desktop") and (not value or value in BRIDGE):
        if value:
            change(cfg, "permissions", "bridge", value=value)
        return bridge_screen(con, cfg)
    if verb == "secrets" and not greeting and (not value or value in SECRETS):
        if value:
            change(cfg, "permissions", "secrets", value=value == "on")
        return secrets_screen(cfg)
    if verb == "model" and ":" not in arg:
        return model_screen(cfg)
    if verb == "model" and value in MODELS and cfg["brain"] == "claude":
        change(cfg, "brains", "claude", "model", value=value)
        return model_screen(cfg)
    if verb == "modules":
        return modules_screen(cfg)
    if verb == "module" and value in packages():
        return module_screen(cfg, value)
    name, _, key = value.partition("-")
    if verb == "switch" and key in SWITCHES.get(name, ()) and is_on(cfg, name):
        change(cfg, "modules", name, key, value=not switched(cfg, name, key))
        return module_screen(cfg, name)
    if verb in ("on", "off") and value in packages() and is_on(cfg, value) != (verb == "on"):
        if verb == "on" and not by_button(cfg, value):
            return module_screen(cfg, value)
        if verb == "off":       # вход уже сделан, поэтому вернуть можно будет кнопкой
            change(cfg, "modules", value, "ready", value=True)
        elif value == "scout" and "level" not in cfg["modules"].get("scout", {}):
            change(cfg, "modules", "scout", "level", value="calm")
        change(cfg, "modules", value, "enabled", value=verb == "on")
        store.put(con, "ext:restart", True)
        return module_screen(cfg, value, t(cfg, "soon"))
    return None


def menu_step(con, cfg, tg):
    """Список команд у поля ввода. Отправляем, когда он изменился или сменился бот."""
    menu = [{"command": c, "description": label(cfg, pair)} for c, *pair in MENU]
    if store.get(con, "menu") != menu and tg.quiet("setMyCommands", commands=menu, scope={"type": "chat", "chat_id": tg.owner}):
        with con:
            store.put(con, "menu", menu)

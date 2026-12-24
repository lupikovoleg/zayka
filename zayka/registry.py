"""Загрузка модулей и маршрутизация к ним. Сбой одного модуля не роняет ни ядро, ни соседей."""
import importlib
import importlib.util
import re
import sys
import threading

from . import config, store
from .telegram import log

NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")
REPLY_WAIT = 60      # дольше ответ владельцу не задерживаем


def names(cfg):
    """[(имя, внешний)]. Внешние только из config["extensions"], одного файла в папке мало."""
    inner = [n for n, c in cfg["modules"].items() if c.get("enabled") is True and n not in cfg["extensions"]]
    outer = [n for n in cfg["extensions"] if cfg["modules"].get(n, {}).get("enabled", True)]
    return [(n, False) for n in inner] + [(n, True) for n in outer]


def package(name, cfg):
    """Пакет модуля. Внешний модуль исполняет свой код с правами владельца, поэтому нужен список."""
    if not NAME.fullmatch(name):
        raise ImportError("недопустимое имя модуля")
    if name not in cfg["extensions"]:
        return importlib.import_module(f"zayka.modules.{name}")
    full = f"zayka_ext_{name}"
    if full in sys.modules:
        return sys.modules[full]
    root = config.home() / "extensions" / name
    spec = importlib.util.spec_from_file_location(full, root / "__init__.py", submodule_search_locations=[str(root)])
    mod = sys.modules[full] = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        del sys.modules[full]
        raise
    return mod


def load(ctx_factory, cfg, failed=None):
    """ctx_factory(имя) -> Context. В failed складываются имена тех, кто не загрузился."""
    out = []
    for name, _ in names(cfg):
        try:
            mod = package(name, cfg).create(ctx_factory(name))
            if mod.name != name:
                raise ImportError("имя модуля не совпадает с папкой")
            con = store.connect()
            try:
                con.executescript(mod.schema or "")
            finally:
                con.close()
            out.append(mod)
        except (Exception, SystemExit) as e:
            log(f"модуль {name}: не загружен, {type(e).__name__}")
            if failed is not None:
                failed.append(name)
    return out


def guarded(name, default, call, con=None):
    """Вызов модуля. При сбое его изменения в общей транзакции откатываются до точки входа."""
    if con is not None and con.in_transaction:
        con.execute("SAVEPOINT module")
    else:
        con = None
    try:
        result = call()
    except (Exception, SystemExit) as e:
        log(f"модуль {name}: {type(e).__name__}")
        result = default
        if con is not None and con.in_transaction:
            try:
                con.execute("ROLLBACK TO module")
            except Exception:  # модуль сам закрыл транзакцию, откатывать нечего
                pass
    if con is not None and con.in_transaction:
        try:
            con.execute("RELEASE module")
        except Exception:
            pass
    return result


def command(modules, con, text):
    return any(guarded(m.name, False, lambda: m.on_command(con, text), con) is True for m in modules)


def button(modules, con, data):
    """«m:<имя>:<verb>:<arg>» -> всплывающий ответ или None, если нажимать уже нечего."""
    _, name, verb, arg = (data.split(":", 3) + ["", "", ""])[:4]
    for m in modules:
        if m.name == name:
            return guarded(name, None, lambda: m.on_button(con, verb, arg), con)
    return None


def told(modules, hook, con, *args):
    """Необязательные on_outside и on_stop."""
    for m in modules:
        if call := getattr(m, hook, None):
            guarded(m.name, None, lambda: call(con, *args), con)


def result(modules, con, name, ext_id, text, tokens):
    """Итог тихого задания модулю, который его дал."""
    for m in modules:
        if m.name == name and getattr(m, "on_result", None):
            guarded(name, None, lambda: m.on_result(con, ext_id, text, tokens), con)


def steps(modules):
    return [s for m in modules for s in guarded(m.name, [], lambda: list(m.steps()))]


def statuses(modules, con):
    """Строки модулей для /status. status(con) у модуля необязателен."""
    return [str(s).strip() for m in modules if (call := getattr(m, "status", None))
            and (s := guarded(m.name, "", lambda: call(con), con))]


def prompts(modules):
    return [p for m in modules if (p := guarded(m.name, "", m.prompt))]


def replies(modules, con):
    """Уйдёт ли ответ не текстом. Тогда по мере написания его не показываем."""
    return any(guarded(m.name, False, lambda: m.replies(con)) is True for m in modules if getattr(m, "replies", None))


def reply(modules, text, source):
    """Взялся ли модуль сам доставить ответ мозга. on_reply(con, text, source) у модуля необязателен.
    Работает вне транзакций ядра, в своём потоке. Сбой, долгое ожидание и всё, кроме True: ядро отправит обычный текст."""
    def run(m, state, gate):
        con = store.connect()
        try:
            took = guarded(m.name, False, lambda: m.on_reply(con, text, source)) is True
            with gate:
                if took and not state["late"]:
                    con.commit()
                    state["took"] = True
                else:       # опоздал или не справился: его наполовину сделанное не нужно
                    con.rollback()
        finally:
            con.close()
    for m in modules:
        if getattr(m, "on_reply", None):
            state, gate = {"took": False, "late": False}, threading.Lock()
            th = threading.Thread(target=run, args=(m, state, gate), daemon=True)
            th.start()
            th.join(REPLY_WAIT)
            with gate:
                state["late"] = True
                if state["took"]:
                    return True
            if th.is_alive():
                log(f"модуль {m.name}: ответ не готов вовремя")
    return False

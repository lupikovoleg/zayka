"""Расширения: постоянные умения, которые Зайка пишет себе сама, не меняя ядро.

  extension new ИМЯ       заготовка в рабочей папке, а для установленного копия его кода
  extension check ИМЯ     проверка в отдельном процессе, без сети и личных папок
  extension install ИМЯ   спросить владельца и включить ровно то, что проверено
  extension set ИМЯ НАСТРОЙКА ЗНАЧЕНИЕ    настройка включённого умения, действует сразу
  extension list | disable ИМЯ | remove ИМЯ

Черновик -> проверка -> копия под именем своего хеша -> кнопка владельца -> перезапуск, когда всё доделано -> испытание.
Не поднялось: возвращается прошлая версия, а без неё расширение выключается. Решение принимается один раз, по кругу не ходим.
Песочница есть только у проверки: включённое расширение работает внутри ядра с правами владельца.
"""
import difflib
import hashlib
import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from importlib.util import find_spec
from pathlib import Path

from . import api, config, permissions, persona, registry, safe, store
from .api import Context, Step, ZaykaError

API = getattr(api, "API", 1)
ROOT = Path(__file__).resolve().parents[1]
MAX_FILES, MAX_BYTES = 60, 2_000_000
ASK_AGE = 86_400         # столько действует кнопка
CHECK_TIME = 180         # на каждую половину проверки, секунд
SETTLE = 30              # столько проработать, чтобы новая версия считалась удачной
HANG = 90                # столько ждать загрузку модулей с новой версией
TRIES = 2                # столько неудачных запусков прощаем: виноват мог быть не модуль
SKIP = {"__pycache__", ".DS_Store", ".git"}


# ---------- то, на чём пишут расширение ----------

class Base:
    """Основа расширения: переопредели только нужное."""
    name = title = schema = ""

    def __init__(self, ctx):
        self.ctx = ctx

    def steps(self):
        return []

    def on_command(self, con, text):
        return False

    def on_button(self, con, verb, arg):
        return None

    def prompt(self):
        return ""

    def setup(self):
        print("Настраивать нечего.")

    def doctor(self):
        return []


class Bench:
    """Стенд для тестов: расширение загружено как в ядре, но в своей пустой папке. m, ctx, con; files: что отправлено."""

    def __init__(self, folder):
        self.name = manifest(folder)["name"]
        self._tmp, self._env = tempfile.TemporaryDirectory(), os.environ.get("ZAYKA_HOME")
        home, self.workdir, self.files = Path(self._tmp.name) / "home", Path(self._tmp.name) / "work", []
        self.workdir.mkdir()
        os.environ["ZAYKA_HOME"] = str(home)
        config.save({"workdir": str(self.workdir), "extensions": [self.name]})
        where().mkdir()
        os.symlink(Path(folder).resolve(), where() / self.name)
        cfg = config.load()
        self.ctx = Context(home, {}, None, store.enqueue, store.notify, print, lambda text: persona.say(cfg, text))
        self.ctx.workdir = self.workdir
        self.ctx.send_file = lambda con, path, photo=False: self.files.append((str(path), ""))
        self.ctx.send_voice = lambda con, path, instead="": self.files.append((str(path), instead))
        self.ctx.setting = lambda con, key: setting(con, self.name, key)
        self.ctx.background = lambda con, ext_id, text: store.background(con, self.name, ext_id, text)
        sys.modules.pop(f"zayka_ext_{self.name}", None)
        self.m = registry.package(self.name, cfg).create(self.ctx)
        self.con = store.connect(self.m.schema or "")

    def set(self, key, value):
        """То же, что «extension set»."""
        self.con.commit()
        put(self.con, self.name, key, value)

    def notices(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def close(self):
        self.con.close()
        sys.modules.pop(f"zayka_ext_{self.name}", None)
        os.environ.pop("ZAYKA_HOME")
        os.environ.update({"ZAYKA_HOME": self._env} if self._env else {})
        self._tmp.cleanup()


TEMPLATE = {
    "extension.json": """{{"name": "{name}", "api": {api},
 "title": "Название умения",
 "about": "Для владельца: что теперь умею, одной-двумя простыми фразами.",
 "learned": "Научил{{ась|ся}} здороваться",
 "settings": {{"greeting": {{"about": "здороваться ли перед каждым ответом", "values": ["да", "нет"], "default": "да"}}}},
 "phrases": ["больше не здоровайся"]}}
""",
    "__init__.py": '''"""Расширение {name}. Подробности: DESIGN.md, «Как научить Зайку новому», и zayka/api.py."""
from zayka.extend import Base


class Extension(Base):
    name, title = "{name}", "Название умения"

    def on_reply(self, con, text, source):
        """Перед отправкой ответа мозга. True: доставлено здесь. Слова владельца понимает мозг, он и меняет настройку."""
        if self.ctx.setting(con, "greeting") == "нет":
            return False
        self.ctx.notify(con, "Привет!\\n\\n" + text, html=True)
        return True


def create(ctx):
    return Extension(ctx)
''',
    "test_extension.py": '''import unittest
from pathlib import Path

from zayka.extend import Bench


class Tests(unittest.TestCase):
    def setUp(self):
        self.b = Bench(Path(__file__).parent)
        self.addCleanup(self.b.close)

    def test_setting(self):
        self.assertTrue(self.b.m.on_reply(self.b.con, "Готово", "telegram"))
        self.assertEqual(self.b.notices(), ["Привет!\\n\\nГотово"])
        self.b.set("greeting", "нет")
        self.assertFalse(self.b.m.on_reply(self.b.con, "Готово", "telegram"))
'''}


# ---------- файлы ----------

def where():
    return config.home() / "extensions"


def draft(name):
    return config.workdir(config.load()) / "extensions" / name


def kept(name, digest):
    return where() / ".store" / name / digest


def read(folder):
    """{путь: байты}. Ссылок, секретов и больших файлов в расширении быть не может."""
    folder, out = Path(folder), {}
    if not folder.is_dir():
        raise ZaykaError(f"Нет папки {folder}. Начни с extension new")
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if SKIP & set(rel.parts) or p.is_dir() and not p.is_symlink():
            continue
        if p.is_symlink() or not p.is_file() or safe.secret_name(p.name):
            raise ZaykaError(f"Такому файлу в расширении не место: {rel}")
        out[rel.as_posix()] = p.read_bytes() if p.stat().st_size <= MAX_BYTES else b" " * (MAX_BYTES + 1)
        if len(out) > MAX_FILES or sum(map(len, out.values())) > MAX_BYTES:
            raise ZaykaError(f"Слишком много: можно до {MAX_FILES} файлов и {MAX_BYTES // 1_000_000} МБ")
    return out


def digest(files):
    h = hashlib.sha256()
    for name, data in sorted(files.items()):
        for part in (name.encode(), data):
            h.update(len(part).to_bytes(8, "big") + part)
    return h.hexdigest()[:32]


def write(folder, files):
    for name, data in files.items():
        p = Path(folder) / name
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        p.write_bytes(data)


def manifest(folder, name=""):
    try:
        d = json.loads((Path(folder) / "extension.json").read_text())
        good = all(isinstance(d[k], str) and d[k].strip() for k in ("name", "title", "about")) \
            and isinstance(d.get("phrases", []), list) and all(isinstance(x, str) for x in d.get("phrases", [])) \
            and isinstance(d.get("learned", ""), str)
    except (OSError, ValueError, KeyError, TypeError):
        good = False
    if not good or name and d["name"] != name:
        raise ZaykaError("В extension.json нужны name (как у папки), title и about, phrases это список примеров, как попросить умение словами, "
                         "а learned заголовок целиком: «Научил{ась|ся} отвечать голосом»")
    if not declared(d.get("settings", {})):
        raise ZaykaError('Настройки в extension.json такие: "settings": {"имя латиницей": {"about": "что значит", "values": ["да", "нет"], '
                         '"default": "да"}}. Значения это короткие строки, default одно из них')
    if d.get("api") != API:
        raise ZaykaError(f"Расширение написано для api {d.get('api')}, а здесь {API}")
    return d


def declared(settings):
    word = lambda v: isinstance(v, str) and 0 < len(v) <= 60 and v == " ".join(v.split())
    return isinstance(settings, dict) and len(settings) <= 20 and all(
        registry.NAME.fullmatch(k) and isinstance(s, dict) and isinstance(s.get("about"), str) and s["about"].strip()
        and isinstance(s.get("values"), list) and 0 < len(s["values"]) <= 50 and all(map(word, s["values"]))
        and s.get("default") in s["values"] for k, s in settings.items())


# ---------- настройки: слова владельца понимает мозг, а умение видит только объявленное значение ----------

def settings(con, name):
    """{настройка: (значение сейчас, описание)}. Значение, которого новая версия уже не знает, заменяет обычное."""
    now = store.get(con, f"ext:set:{name}", {})
    return {k: (now[k] if now.get(k) in s["values"] else s["default"], s)
            for k, s in manifest(where() / name).get("settings", {}).items()}


def setting(con, name, key):
    got = settings(con, name)
    if key not in got:
        raise ZaykaError(f"Настройки {key} нет в extension.json")
    return got[key][0]


def put(con, name, key, value):
    con.execute("BEGIN IMMEDIATE")
    with con:
        have = settings(con, name)
        if key not in have:
            raise ZaykaError(f"Настройки {key} у умения {name} нет. Есть: {', '.join(have) or 'ни одной'}")
        if value not in have[key][1]["values"]:
            raise ZaykaError(f"Для {key} можно только: {', '.join(have[key][1]['values'])}")
        store.put(con, f"ext:set:{name}", {**{k: v for k, (v, _) in have.items()}, key: value})


def described(con):
    """Включённые умения для мозга, с настройками."""
    out = []
    for name, outer in registry.names(config.load()):
        try:
            if outer:
                d = manifest(where() / name)
                out += [f"- {name}, «{d['title']}»: {' '.join(d['about'].split())}",
                        *(f"  {k} сейчас «{v}»: {s['about']}. Можно: {', '.join(s['values'])}" for k, (v, s) in settings(con, name).items())]
        except ZaykaError:
            continue
    return "\n".join(out)


def linked(name):
    """Хеш включённой копии."""
    place = where() / name
    return Path(os.readlink(place)).name if place.is_symlink() else None


def link(name, to):
    """Переключить на копию одним неделимым действием. None: убрать."""
    place = where() / name
    if place.exists() and not place.is_symlink():
        raise ZaykaError(f"папка {place} положена вручную, её не трогаю")
    if not to:
        return place.unlink(missing_ok=True)
    tmp = where() / f".link-{secrets.token_hex(4)}"
    os.symlink(Path(".store") / name / to, tmp)
    os.replace(tmp, place)


def enable(name, on):
    """True, False или None: забыть совсем."""
    cfg = config.load()
    rest = [n for n in cfg["extensions"] if n != name]
    if on is None:
        cfg["modules"].pop(name, None)
    else:
        rest.append(name)
        cfg["modules"].setdefault(name, {})["enabled"] = on
    config.save({**cfg, "extensions": rest})


def enabled(name):
    return (name, True) in registry.names(config.load())


# ---------- проверка ----------

def profile(code, play):
    """Песочница macOS: без сети и системных служб, писать только в play, личную папку не читать."""
    sub = lambda *paths: " ".join(f"(subpath {json.dumps(os.path.realpath(p), ensure_ascii=False)})" for p in paths)
    return f"""(version 1)(allow default)
(deny network*)(deny mach-lookup)(deny appleevent-send)(deny signal (target others))
(deny process-exec (literal "/bin/launchctl") (literal "/usr/bin/open") (literal "/usr/bin/osascript"))
(deny file-write*)(allow file-write* {sub(play)} (literal "/dev/null"))
(deny file-read-data {sub(Path.home(), *safe.roots())})
(allow file-read-data (literal {json.dumps(str(ROOT), ensure_ascii=False)}) {sub(ROOT / "zayka", sys.prefix, sys.base_prefix, code, play)})"""


def sandboxed(code, play, what):
    """(удалось, вывод)."""
    env = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(play), "ZAYKA_HOME": f"{play}/zayka", "TMPDIR": str(play),
           "LANG": "en_US.UTF-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    start = "import sys; sys.path.insert(0, sys.argv[1]); from zayka import extend; extend.probe(*sys.argv[2:])"
    p = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile(code, play), sys.executable, "-P", "-c", start, str(ROOT), str(code), what],
                         cwd=play, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = p.communicate(timeout=CHECK_TIME)[0].decode(errors="replace")
        return p.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "Не закончилось вовремя: бесконечный цикл или долгое ожидание."
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)  # и всё, что расширение успело запустить
        except (ProcessLookupError, PermissionError):
            pass
        p.stdout.close()
        p.wait()


def probe(code, what):
    """Внутри песочницы. Ненулевой выход: не годится, причина в выводе."""
    if what == "tests":
        import unittest
        got = unittest.TextTestRunner(stream=sys.stdout).run(unittest.defaultTestLoader.discover(code))
        sys.exit("Нужен хотя бы один выполненный тест в test_*.py" if got.testsRun <= len(got.skipped) else int(not got.wasSuccessful()))
    b = Bench(code)
    problem = contract(b.m, b.con, b.name)
    b.close()
    sys.exit(problem)


def contract(m, con, name):
    """Нарушение договора с ядром или None."""
    con.executescript(m.schema or "")  # при каждом запуске схема выполняется заново
    core = sqlite3.connect(":memory:")
    core.executescript(store.SCHEMA)
    tables = "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    alien = {n for n, in con.execute(tables)} - {n for n, in core.execute(tables)}
    core.close()
    if m.name != name or not m.title:
        return "name в коде должен совпадать с именем расширения, а title быть непустым"
    if any(not n.startswith(name + "_") for n in alien):
        return f"Имена своих таблиц начинай с {name}_"
    if not all(isinstance(s, Step) and s.pause >= .3 for s in m.steps()) or not isinstance(m.prompt(), str):
        return "steps() возвращает список Step с паузой от 0.3 секунды, prompt() строку"
    con.execute("BEGIN")
    m.on_button(con, "?", "")
    if m.on_command(con, "Посмотри, какая завтра погода"):
        return "on_command забирает обычные просьбы: их понимает мозг, а умению хватит настроек"
    if not con.in_transaction:
        return "on_command и on_button работают внутри транзакции ядра и не должны её завершать"
    con.rollback()
    return None


def check(con, name):
    """Проверяет копию черновика и сохраняет её под именем хеша."""
    files = read(draft(name))
    got = digest(files)
    with tempfile.TemporaryDirectory(prefix="zayka-check-") as d:
        code, play = Path(d).resolve() / "code", Path(d).resolve() / "play"
        play.mkdir()
        write(code, files)
        manifest(code, name)
        for what in ("contract", "tests"):
            ok, out = sandboxed(code, play, what)
            if not ok:
                raise ZaykaError(f"Проверка не пройдена:\n{out.strip()[-4000:]}")
    folder = where() / ".store" / name
    if not (folder / got).exists():
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = tempfile.mkdtemp(dir=folder, prefix=".new-")
        write(tmp, files)  # из памяти: ровно те байты, которые проверены
        os.replace(tmp, folder / got)
    with con:
        keep = {got, linked(name), (store.get(con, f"ext:prev:{name}")), store.get(con, "ext:asks", {}).get(name, {}).get("hash"),
                *(t["hash"] for t in store.get(con, "ext:todo", []))}
        store.put(con, f"ext:checked:{name}", got)
    for p in folder.iterdir():
        if p.name not in keep:
            shutil.rmtree(p, ignore_errors=True)
    return got


# ---------- вопрос владельцу ----------

def changes(old, new):
    out = []
    for name in sorted({*old, *new}):
        a, b = old.get(name), new.get(name)
        if a is None or b is None:
            out.append(f"{name}: {'удалён' if b is None else 'новый'}")
        elif a != b:
            diff = list(difflib.ndiff(a.decode(errors="replace").splitlines(), b.decode(errors="replace").splitlines()))
            out.append(f"{name}: +{sum(x[0] == '+' for x in diff)} −{sum(x[0] == '-' for x in diff)} строк")
    return "; ".join(out[:12]) + ("…" if len(out) > 12 else "")


def ask(con, name, action, got, text, yes, more=""):
    """Новый вопрос о том же расширении отменяет прежний. В режиме без вопросов дело сразу идёт в очередь."""
    from .brains import judge
    go = judge.alone(con, f"{'Удалить' if action == 'remove' else 'Включить'} умение помощника: {title(name)}")
    if go is False:
        raise ZaykaError(persona.t(config.load(), "alone_no"))
    if go:
        with con:
            store.put(con, "ext:todo", [*[a for a in store.get(con, "ext:todo", []) if a["name"] != name], {"name": name, "action": action, "hash": got}])
        return print("Вопроса не будет, владелец это разрешил. Сделается само, когда закончишь ход: на минуту перезапущусь.")
    with con:
        nonce = secrets.token_hex(12)
        store.put(con, "ext:asks", {**store.get(con, "ext:asks", {}), name: {"nonce": nonce, "action": action, "hash": got, "at": time.time()}})
        permissions.keep_details(nonce, more or "Подробностей нет.")
        store.notify(con, text, [[yes, f"x:yes:{nonce}"], ["Не надо", f"x:no:{nonce}"], ["Подробнее", f"x:info:{nonce}"]], html=True)
    print("Владельцу отправлен вопрос с кнопкой. Дальше всё сделается само, повторять команду не нужно.")


def install(con, name):
    files, now = read(draft(name)), linked(name)
    got = digest(files)
    if store.get(con, f"ext:checked:{name}") != got or not kept(name, got).is_dir():
        raise ZaykaError(f"Сначала проверка, и после любой правки снова: extension check {name}")
    if now == got and enabled(name):
        raise ZaykaError("Эта версия уже включена.")
    d, old = manifest(kept(name, got), name), read(kept(name, now)) if now else None
    line, head = permissions.line, "" if now else persona.say(config.load(), d.get("learned", "")).strip()
    head = head or f"{persona.t(config.load(), 'relearned' if now else 'learned')}: {d['title'].strip()}"
    phrases = "\n".join(f"• {line(p, 80)}" for p in d.get("phrases", [])[:8] if p.strip())
    ask(con, name, "install", got, f"<b>{line(head, 120)}</b>\n{line(d['about'], 500)}\n\n"
        + (f"<b>{'Можно попросить своими словами' if d.get('settings') else 'Чем управлять'}</b>\n{phrases}\n\n" if phrases else "")
        + "<i>Умение получит доступ к твоему Mac. Чтобы включить его, я ненадолго перезапущусь.</i>",
        "Обновить" if now else "Включить",
        f"Расширение {name}, проверено тестами.\n" + ("Код прежний." if now == got else f"Что изменилось: {changes(old or {}, files)}")
        + "".join(f"\n\n===== {n} =====\n{b.decode(errors='replace')}" for n, b in sorted(files.items())))


def asked(con, nonce):
    return any(a["nonce"] == nonce and time.time() - a["at"] <= ASK_AGE for a in store.get(con, "ext:asks", {}).values())


def press(con, arg):
    """Кнопка «x:yes|no:<nonce>» внутри транзакции ядра. None: уже неактуально."""
    verb, _, nonce = arg.partition(":")
    asks = store.get(con, "ext:asks", {})
    name = next((n for n, a in asks.items() if a["nonce"] == nonce), None)
    if not name or verb not in ("yes", "no"):
        return None
    a = asks.pop(name)
    store.put(con, "ext:asks", asks)
    if time.time() - a["at"] > ASK_AGE:
        return None
    if verb == "no":
        return "Хорошо, не буду"
    store.put(con, "ext:todo", [*store.get(con, "ext:todo", []), {"name": name, "action": a["action"], "hash": a["hash"]}])
    return "Сделаю, как только закончу текущие дела"


# ---------- работа внутри ядра ----------

born, timer = time.time(), None


def title(name):
    try:
        return f"«{' '.join(manifest(where() / name)['title'].split())[:80]}»"
    except ZaykaError:
        return f"«{name}»"


def idle(con):
    """Ничего не делается, не ждёт очереди и не осталось недоставленным."""
    return not any(con.execute(q).fetchone() for q in (
        "SELECT 1 FROM inbox WHERE status IN ('new','files','running')", "SELECT 1 FROM voices WHERE state='pending'",
        "SELECT 1 FROM outbox", "SELECT 1 FROM files"))


def step(con, stop):
    """Шаг ядра. stop() закрывает приём новых ходов; зовётся внутри транзакции, поэтому ни один ход не проскочит."""
    if time.time() - born < SETTLE:
        return
    if trial := store.get(con, "ext:trial"):
        with con:
            store.put(con, "ext:trial", None)
            if enabled(trial["name"]):
                store.notify(con, f"<b>Готово, новое умение работает</b>\n{permissions.line(title(trial['name']))}", html=True)
        return
    if not (store.get(con, "ext:todo") or store.get(con, "ext:restart")):
        return
    con.execute("BEGIN IMMEDIATE")
    with con:
        if not idle(con):
            return
        todo = store.get(con, "ext:todo", [])
        if todo:
            store.put(con, "ext:todo", todo[1:])
            before, now = config.load(), linked(todo[0]["name"])
            try:
                apply(con, now=now, **todo[0])
            except (ZaykaError, OSError) as e:
                config.save(before)
                if linked(todo[0]["name"]) != now:
                    link(todo[0]["name"], now)
                store.notify(con, f"<b>Не вышло с умением {permissions.line(title(todo[0]['name']))}</b>\n"
                                  f"{permissions.line(e if isinstance(e, ZaykaError) else type(e).__name__)}\n\nВсё осталось как было.", html=True)
                return
        store.put(con, "ext:restart", False)
        stop()


def apply(con, name, action, hash, now):
    if action == "remove":
        store.notify(con, f"Умение {title(name)} удалено.")
        link(name, None)
        enable(name, None)
        shutil.rmtree(where() / ".store" / name, ignore_errors=True)
        return
    if digest(read(kept(name, hash))) != hash:
        raise ZaykaError("проверенная копия изменилась, нужна новая проверка")
    store.put(con, "ext:trial", {"name": name, "prev": now if enabled(name) and now != hash else None, "starts": 0, "why": ""})
    store.put(con, f"ext:prev:{name}", now)
    link(name, hash)
    enable(name, True)


def boot(con):
    """Первым делом при запуске, до чтения настроек. Только здесь решаем, что новая версия не удалась."""
    global born, timer
    born = time.time()
    trial = store.get(con, "ext:trial")
    if not trial:
        return
    with con:
        if not trial["why"] and trial["starts"] < TRIES:
            store.put(con, "ext:trial", {**trial, "starts": trial["starts"] + 1})
            timer = threading.Timer(HANG, again)  # модуль завис при загрузке: следующий запуск это посчитает
            timer.daemon = True
            timer.start()
            return
        name, called = trial["name"], title(trial["name"])
        if trial["prev"]:
            link(name, trial["prev"])
        else:
            enable(name, False)
        store.put(con, "ext:trial", None)
        store.notify(con, f"<b>Новое умение {permissions.line(called)} не прижилось</b>\nПричина: {trial['why'] or 'с ним не удаётся запуститься'}.\n\n"
                     + ("Прошлая версия возвращена." if trial["prev"] else "Оно выключено.") + " Остальное работает как раньше.", html=True)


def loaded(con, failed):
    """После загрузки модулей. True: новая версия не загрузилась, запусти меня ещё раз."""
    if timer:
        timer.cancel()
    trial = store.get(con, "ext:trial")
    if not trial or trial["name"] not in failed:
        return False
    with con:
        store.put(con, "ext:trial", {**trial, "why": "код не загрузился"})
    return True


def stopped(con):
    """Обычная остановка посреди испытания это не падение."""
    if trial := store.get(con, "ext:trial"):
        with con:
            store.put(con, "ext:trial", {**trial, "starts": 0})


def again():
    """Запуститься заново тем же процессом: launchd этого не замечает, замок освобождается сам."""
    sys.stdout.flush(), sys.stderr.flush()
    os.execv(sys.executable, sys.orig_argv)


def prompt(con):
    have, cli = described(con), persona.cli_command()
    mine = f"""Твои включённые умения
{have}
Просит об этом любыми словами, в том числе между делом: пойми смысл и сразу поменяй настройку, без вопросов. {cli} extension set ИМЯ НАСТРОЙКА ЗНАЧЕНИЕ действует и на ответ этого хода.

""" if have else ""
    return mine + f"""Новые умения
Почти любую просьбу просто выполняй тем, что есть. Расширение пиши, только если умение должно работать постоянно и без просьбы: например, всегда отвечать голосом. Код ядра для этого не меняй. Чем владелец сможет управлять, объяви настройками в extension.json, а не ищи в его словах точные фразы.
{cli} extension new|check|install|disable|remove ИМЯ, extension list. new кладёт заготовку в рабочую папку, check проверяет, install присылает владельцу кнопку, дальше всё включится само. Описание: {ROOT / 'DESIGN.md'}, раздел «Как научить Зайку новому». До install убедись, что умение работает на деле."""


# ---------- команды ----------

def gate():
    """Учить может только сам владелец: из хода сторожа, по пересланному и по обрывку записи нельзя."""
    if "ZAYKA_TURN" in os.environ:
        from .brains import common
        if common.source(os.environ["ZAYKA_TURN"]) not in common.OWNERS:
            raise ZaykaError("Сейчас нельзя: умения меняются только по прямой просьбе владельца в его сообщении.")


def new(name):
    folder, now = draft(name), linked(name)
    if folder.exists():
        raise ZaykaError(f"Черновик уже есть: {folder}")
    write(folder, read(kept(name, now)) if now else {n: t.format(name=name, api=API).encode() for n, t in TEMPLATE.items()})
    print(f"{'Копия установленного' if now else 'Заготовка'}: {folder}")


def show(con):
    have, folder = config.load()["extensions"], draft("x").parent
    drafts = [p.name for p in folder.iterdir() if p.is_dir()] if folder.is_dir() else []
    asks = store.get(con, "ext:asks", {})
    for n in sorted({*have, *drafts}):
        print(f"{n}: " + ("черновик" if n not in have else f"{title(n)}, {'включено' if enabled(n) else 'выключено'}")
              + (", ждёт кнопки владельца" if n in asks and time.time() - asks[n]["at"] < ASK_AGE else ""))
    if have := described(con):
        print(f"\nВключено, с настройками:\n{have}")
    if not have and not drafts:
        print("Расширений нет.")


def main(argv):
    cmd, name = argv[0] if argv else "", argv[1] if len(argv) == (4 if argv[:1] == ["set"] else 2) else ""
    if argv != ["list"] and (cmd not in ("new", "check", "install", "set", "disable", "remove") or not name):
        sys.exit(__doc__)
    if cmd != "list":
        gate()
        if not registry.NAME.fullmatch(name) or find_spec(f"zayka.modules.{name}"):
            raise ZaykaError("Имя: латинские буквы, цифры и _, и не как у встроенного модуля.")
    if cmd == "new":
        return new(name)
    con = store.connect()
    try:
        if cmd == "list":
            return show(con)
        if cmd == "check":
            check(con, name)
            return print(f"Проверка пройдена. Дальше: extension install {name}")
        if cmd == "install":
            return install(con, name)
        if cmd == "set":
            if not enabled(name):
                raise ZaykaError("Такое умение не включено, посмотри extension list.")
            put(con, name, *argv[2:])
            return print(f"{argv[2]}: {argv[3]}. Действует уже сейчас, и на ответ этого хода тоже.")
        if name not in config.load()["extensions"]:
            raise ZaykaError("Такое расширение не установлено.")
        if cmd == "remove":
            return ask(con, name, "remove", "", f"<b>Удалить умение {permissions.line(title(name))}?</b>\n\nЧерновик и его записи останутся.", "Удалить")
        enable(name, False)
        with con:  # нажатое раньше «Включить» тоже отменяется
            store.put(con, "ext:todo", [t for t in store.get(con, "ext:todo", []) if t["name"] != name])
            store.put(con, "ext:restart", True)
        print("Выключено, подействует после текущих дел: перезапущусь сама.")
    finally:
        con.close()

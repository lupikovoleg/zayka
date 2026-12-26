"""Обновление. Порядок: тег, тесты, остановка, копия базы, переключение, проверка, при неудаче откат.

Доверие: тег в репозитории это код, который выполнится на этом Mac с правами человека, уже во время тестов.
Подпись не проверяется. Кто может выпустить тег, тот может запустить здесь что угодно."""
import fcntl
import importlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path

from .. import config, net, permissions, store
from . import paths, service

MOST = 200 * 2**20      # байтов в архиве с кодом
IDLE = 1800     # сколько после кнопки ждать, пока Зайка закончит ход, секунд
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
KEEP_COPIES = 5
DB_FILES = ("zayka.db", "zayka.db-wal", "zayka.db-shm", "zayka.db-journal")


class Failed(Exception):
    pass


class Later(Failed):
    """Версия ни при чём: связь, занятость. Ночью попробуем снова."""


# ---------- ход обновления ----------
# Его видно в приложении, кто бы ни начал: кнопка, Telegram, ночь или Терминал. Файл, а не база: базу по дороге копируют и могут вернуть прежнюю.
# start -> wait -> fetch -> test (part: доля проверки) -> wait -> switch -> done, ask (решает владелец) или failed (why, again: версия ни при чём, можно повторить).

def show(step, version="", **more):
    was = shown() or {}
    config.write_private(paths.prefix() / "update.json", json.dumps({"step": step, "version": version or was.get("version", ""), "at": time.time(), **more}, ensure_ascii=False))


def shown():
    try:
        return json.loads((paths.prefix() / "update.json").read_text())
    except (OSError, ValueError):
        return None


def progress():
    """Что показать сейчас. Процесса уже нет, а итога он не оставил: обновление прервалось."""
    got = shown()
    if got and got["step"] not in ("done", "failed", "ask") and (got["step"] != "start" or time.time() - got["at"] > 20) and not paths.locked(paths.prefix() / "update.lock"):
        return {**got, "step": "failed", "why": "обновление прервалось", "again": True}
    return got


def key(version):
    m = TAG.fullmatch("v" + version.split("-")[0])
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def web(url, to=None):
    """Ответ GitHub текстом, а с to в файл. Программа git не нужна: на Mac без инструментов Apple её нет."""
    try:
        return net.text(url) if to is None else net.pull(url, to, MOST)
    except net.Offline as e:
        raise Later(f"GitHub не ответил ({e}). Проверь интернет") from None


def source():
    try:
        url = (paths.prefix() / "source").read_text().strip()
    except OSError:
        url = ""
    if not url.startswith("https://"):
        raise Failed("адрес репозитория неизвестен. Переустанови Зайку из клона GitHub: bash install.sh")
    if re.search(r"[<>]|OWNER", url):
        raise Failed("в адресе репозитория заглушка вместо владельца")
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/?", url):
        raise Failed("обновления умею брать только с GitHub")
    return url


def releases(url):
    """Только теги вида v1.2.3. Ветки и предварительные версии не берём."""
    tags = re.findall(r"refs/tags/(\S+)$", web(f"{url.rstrip('/')}/info/refs?service=git-upload-pack"), re.M)
    return sorted((t[1:] for t in tags if TAG.fullmatch(t)), key=key)


def fetch(url, version):
    folder = paths.prefix() / "versions"
    tmp = Path(tempfile.mkdtemp(dir=folder, prefix=".new-"))
    try:
        web(f"{url.rstrip('/').removesuffix('.git')}/archive/refs/tags/v{version}.tar.gz", tmp / "a.tgz")
        (tmp / "code").mkdir()
        if subprocess.run(["/usr/bin/tar", "-xzf", str(tmp / "a.tgz"), "-C", str(tmp / "code"), "--strip-components", "1"],
                          stdin=subprocess.DEVNULL, capture_output=True).returncode:
            raise Later("архив новой версии не распаковался")
        if paths.version(tmp / "code") != version:
            raise Failed("выпуск собран с ошибкой: внутри другая версия")
        show("test", version, part=0)
        test(tmp / "code", lambda part: show("test", version, part=part))
        target = folder / version
        if target.exists():  # осталась от неудачной попытки: включённую сюда не пускает main
            shutil.rmtree(target)
        os.replace(tmp / "code", target)
        return target
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def clean(root, *args):
    """Запуск Python в папке кода с пустыми HOME и ZAYKA_HOME и без секретов в окружении. Это не изоляция."""
    with tempfile.TemporaryDirectory() as d:
        env = {"PATH": service.search_path(), "HOME": d, "ZAYKA_HOME": f"{d}/zayka", "ZAYKA_PREFIX": f"{d}/prefix",
               "TMPDIR": d, "LANG": "en_US.UTF-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            return subprocess.run([paths.python(), *args], cwd=root, env=env,
                                  capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise Failed("новая версия зависла на проверке") from None


def test(root, tell=lambda part: None):
    """Файлы тестов одновременно, на половине ядер. Не прошедший повторяем один: на занятом Mac тест мог просто не дождаться своего."""
    files = sorted((Path(root) / "tests").glob("test_*.py"), key=lambda f: -f.stat().st_size)      # большие вперёд, иначе последний держит всех
    one = lambda f: (f, clean(root, "-m", "unittest", "discover", "-s", "tests", "-p", f.name))
    count = lambda r: int((re.findall(r"^Ran (\d+) test", r.stderr, re.M) or [-1])[-1])
    good = lambda r: count(r) >= 0 and (not r.returncode or not count(r) and "NO TESTS RAN" in r.stderr)     # в файле могут быть одни помощники
    size, done, ran, bad = sum(f.stat().st_size for f in files), 0, 0, []
    with ThreadPoolExecutor(max(2, min(6, (os.cpu_count() or 2) // 2))) as pool:
        for job in as_completed([pool.submit(one, f) for f in files]):
            f, r = job.result()
            done, ran = done + f.stat().st_size, ran + max(count(r), 0)
            bad += [f] * (not good(r))
            tell(round(done / size, 2))
    for f in bad:
        _, r = one(f)
        if not good(r):
            print(r.stderr[-6000:])
            raise Failed("новая версия не прошла проверку")
    if not ran:
        raise Failed("в новой версии нет тестов")


def busy():
    db = config.home() / "zayka.db"
    if not db.exists():
        return False
    with closing(sqlite3.connect(db, timeout=10)) as con:
        try:
            return bool(con.execute("SELECT 1 FROM inbox WHERE status IN ('new','running')").fetchone())
        except sqlite3.OperationalError:
            return False


def backup():
    """Копия базы и настроек. Служба в это время остановлена."""
    folder = config.home() / "backups"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    copy = Path(tempfile.mkdtemp(dir=folder, prefix=time.strftime("%Y%m%d-%H%M%S-")))  # права 700
    if (config.home() / "zayka.db").exists():
        with closing(sqlite3.connect(config.home() / "zayka.db")) as a, closing(sqlite3.connect(copy / "zayka.db")) as b:
            a.backup(b)
        os.chmod(copy / "zayka.db", 0o600)
    if (config.home() / "config.json").exists():
        shutil.copy2(config.home() / "config.json", copy)
    for old in sorted(p for p in folder.iterdir() if p.is_dir())[:-KEEP_COPIES]:
        shutil.rmtree(old, ignore_errors=True)
    return copy


def restore(copy):
    """Вернуть базу из копии, испорченную отложить. Новая версия могла успеть выполнить часть очереди,
    поэтому ожидавшие команды помечаем прерванными: ядро о них расскажет, но само не повторит."""
    for name in DB_FILES:
        if (config.home() / name).exists():
            os.replace(config.home() / name, copy / f"failed-{name}")
    if (copy / "zayka.db").exists():
        shutil.copy2(copy / "zayka.db", config.home() / "zayka.db")
        with closing(sqlite3.connect(config.home() / "zayka.db")) as con, con:
            con.execute("UPDATE inbox SET status='running' WHERE status='new'")
    if (copy / "config.json").exists():
        config.write_private(config.home() / "config.json", (copy / "config.json").read_text())


def start():
    service.bootstrap()
    return service.healthy()


def switch(old, new, proof=lambda: None):
    """Включить новую версию или вернуть старую. proof: дополнительная проверка, при неудаче бросает Failed."""
    loaded, copy = service.state() is not None, None
    try:
        service.bootout()
        copy = backup()
        paths.link(new)
        if loaded:
            if not start():
                raise Failed("новая версия не запустилась")
        elif subprocess.run([paths.python(), str(paths.current() / "zayka"), "help"], capture_output=True).returncode:
            raise Failed("новая версия не запускается")
        proof()
    except BaseException as e:  # в том числе Ctrl+C: полпути не бывает
        paths.link(old)
        if loaded:
            service.bootout()
            back = start()
            if not back and copy:  # старой версии мешает база, которую изменила новая
                service.bootout()
                restore(copy)
                back = start()
            if not back:
                raise Failed(f"новая версия не запустилась, прежняя возвращена, но тоже не поднялась. "
                             f"Копия базы: {copy}. Проверь: zayka doctor") from None
        if isinstance(e, (Failed, SystemExit, OSError, sqlite3.Error)):
            why = str(e) if isinstance(e, (Failed, SystemExit)) else type(e).__name__
            raise Failed(f"{why}. Прежняя версия возвращена") from None
        raise


def prune(keep):
    for p in (paths.prefix() / "versions").iterdir():
        if p.is_dir() and p.resolve() not in keep:
            shutil.rmtree(p, ignore_errors=True)


def tell(text, html=False, buttons=None):
    con = store.connect()
    with con:
        store.notify(con, text, buttons, html=html)
    con.close()


def bridge():
    """В папке моста записан полный путь к версии."""
    if config.load()["modules"].get("desktop", {}).get("enabled") is True:
        from ..modules import desktop
        con = store.connect(desktop.SCHEMA)
        opened = desktop.bridge_state(con)[0] != "closed"
        con.close()
        r = subprocess.run([paths.python(), str(paths.current() / "zayka"), "setup", "--refresh"], capture_output=True)
        if r.returncode:
            tell("<b>Мост к Claude Desktop не настроился</b>\nВ программе «Терминал» введи: <code>zayka setup modules</code>", html=True)
        elif opened:        # закрытый и так возьмёт новую версию, говорить не о чем
            tell("<b>Мост к Claude Desktop обновился</b>\nЗакрой сессию моста и открой заново.", html=True)


def auto(on):
    service.bootout(service.UPDATER)
    if not on:
        service.plist(service.UPDATER).unlink(missing_ok=True)
        print("Автообновление выключено.")
        return 0
    source()
    service.write_plist(service.UPDATER, service.command("update", "--scheduled"),
                        StartCalendarInterval={"Hour": 4, "Minute": 30})
    service.bootstrap(service.UPDATER)
    print("Автообновление включено: каждую ночь в 4:30, только помеченные версии.\n"
          "Важно: новая версия это код с твоими правами на этом Mac. Кто может выпустить тег в репозитории, "
          "тот может его здесь запустить.\nВыключить: zayka update --auto off")
    return 0


def wait_idle():
    end = time.monotonic() + IDLE
    while busy():
        if (shown() or {}).get("step") != "wait":
            show("wait", held=(shown() or {}).get("step") == "test")      # второй раз ждём уже после проверки
        if time.monotonic() > end:
            raise Later("всё это время шла работа")
        time.sleep(1)


def installed_note(new):
    return f"<b>Готово, теперь версия {new}</b>\nВсё остальное как было."


def failed_note(new, e):
    return f"<b>Обновиться до версии {new} не вышло</b>\nПричина: {permissions.line(e, 1000)}."


def pushed(want):
    """Владелец нажал «Обновить»: об итоге рассказываем всегда."""
    service.plist(service.NOW).unlink(missing_ok=True)  # после перезагрузки Mac само не повторится
    try:
        wait_idle()
        run(want, False, False, wait_idle)
        if "+" not in paths.installed().name and paths.version(paths.installed()) != want:
            raise Failed("такой версии на GitHub больше нет")
    except Failed as e:
        again = [["Попробовать ещё раз", f"u:go:{want}"]] if isinstance(e, Later) else None
        tell(failed_note(want, e), True, again)
        raise
    if "+" not in paths.installed().name:   # с местными правками вопрос и итог присылает self
        tell(installed_note(want), True)


def ready():
    if busy():
        raise Later("Зайка сейчас выполняет команду. Попробуй позже")


def run(want, check, scheduled, ready=ready):
    old = paths.installed()
    if not old:
        raise Failed("Зайка не установлена через install.sh")
    have, url = paths.version(old), source()
    found = [v for v in releases(url) if key(v) > key(have)]
    if want:
        found = [v for v in found if v == want]
    skip = paths.prefix() / "failed"
    if scheduled and found and skip.exists() and skip.read_text().strip() == found[-1]:
        return  # эта версия уже не поднялась, каждую ночь не пробуем
    if not found:
        return print(f"Версии {want} новее {have} нет." if want else f"Стоит последняя версия: {have}.")
    new = found[-1]
    print(f"Есть версия {new}, сейчас {have}.\nИзменения: {url.removesuffix('.git')}/compare/v{have}...v{new}")
    if check:
        return
    ready()
    try:
        print("Скачиваю и проверяю тестами...")
        show("fetch", new)
        target = fetch(url, new)
        if "+" in old.name:  # местные правки: слить, проверить и спросить владельца
            importlib.import_module(f"{__package__}.self").merge(target)
            return show("ask", new)      # вопрос о местных правках ждёт в Telegram
        ready()     # пока шли тесты, могла прийти команда
        show("switch", new)
        switch(old, target)
        show("done", new)
    except Failed as e:
        if not isinstance(e, Later):
            skip.write_text(new + "\n")
            if scheduled:
                tell(failed_note(new, e), True)
        raise
    skip.unlink(missing_ok=True)
    prune({old, target})
    if scheduled:
        tell(installed_note(new), True)
    bridge()
    print(f"Готово, версия {new}.")


def main(argv):
    if argv[:1] == ["--auto"] and argv[1:] in (["on"], ["off"]):
        try:
            return auto(argv[1] == "on")
        except Failed as e:
            raise SystemExit(f"Не включено: {e}.") from None
    flags = {a for a in argv if a.startswith("--")}
    rest = [a for a in argv if a not in flags]
    if flags - {"--check", "--scheduled", "--button"} or "--button" in flags and not rest or len(rest) > 1 or (rest and not TAG.fullmatch(rest[0])):
        print("update [--check] [v1.2.3] | update --auto on|off")
        return 2
    if "--check" not in flags:
        service.refuse_inside()
    paths.prefix().mkdir(parents=True, exist_ok=True)
    with open(paths.prefix() / "update.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("Обновление уже идёт.") from None
        try:
            pushed(rest[0][1:]) if "--button" in flags else run(rest[0][1:] if rest else "", "--check" in flags, "--scheduled" in flags)
        except Failed as e:
            if "--check" not in flags and shown():
                show("failed", why=str(e), again=isinstance(e, Later))
            raise SystemExit(f"Не обновлено: {e}.") from None
    return 0

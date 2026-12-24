"""Правка собственного кода.

  self                    что стоит и что изменено
  self start              рабочая копия исходников в папке zayka-src
  self check              тесты и пробный запуск копии
  self install "зачем"    спросить владельца кнопкой и поставить проверенное
  self back [official]    вернуть прошлую или официальную версию

Правленая версия ложится рядом с официальной: versions/0.1.0+local.1. Вся эта команда выполняется кодом официальной,
а спрашивает, переключает и возвращает отдельное задание launchd, поэтому сломанная правка возврату не мешает."""
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path

from .. import config, permissions, persona, store
from ..api import ZaykaError
from ..brains import common, judge
from . import paths, service, update
from .update import Failed, Later

ROOT = Path(__file__).resolve().parents[2]
LABEL = "zayka.self"
GIT = "git"
IDLE = 1800     # сколько после кнопки ждать, пока Зайка закончит ход, секунд
SENT = 120      # за столько новая версия обязана отправить сообщение
RISKS = {       # о чём предупредить отдельной строкой, если правка задела эти файлы
    "разрешения": r"zayka/(permissions|persona)\.py|zayka/brains/",
    "безопасность": r"zayka/(safe|core|cli|registry|__main__)\.py",
    "секреты": r"zayka/(config|telegram)\.py",
    "обновление": r"zayka/install/|install\.sh|scripts/",
}


def official():
    return paths.installed().with_name(paths.installed().name.split("+")[0])


def pending():
    return paths.prefix() / "self.json"


def stamp():
    return paths.prefix() / "checked"


# ---------- рабочая копия ----------

def folder():
    return config.workdir(config.load()) / "zayka-src"


def git(*args, tree=None, **env):
    """tree: взять файлы из этой папки, а не из копии. Личные настройки git не действуют."""
    src = folder()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", **env}
    r = subprocess.run([GIT, "-c", "user.name=Zayka", "-c", "user.email=zayka@localhost", "-c", "core.quotePath=false",
                        f"--git-dir={src / '.git'}", f"--work-tree={tree or src}", *args],
                       cwd=tree or src, env=env, capture_output=True, text=True)
    if r.returncode:
        raise Failed(f"git {args[0]}: {(r.stderr or r.stdout).strip()[-500:]}")
    return r.stdout.strip()


def has(ref):
    return bool(git("for-each-ref", ref))


def tree_of(root):
    """Отпечаток содержимого папки: имя дерева git."""
    with tempfile.TemporaryDirectory() as d:
        git("add", "-A", ".", tree=root, GIT_INDEX_FILE=f"{d}/index")
        return git("write-tree", GIT_INDEX_FILE=f"{d}/index")


def record(root, branch, text):
    parent = ["-p", branch] if has(f"refs/heads/{branch}") else []
    git("update-ref", f"refs/heads/{branch}", git("commit-tree", tree_of(root), *parent, "-m", text))


def join(root):
    """Добавить официальную версию и слить её с правками. При конфликте копия остаётся какой была."""
    tag = f"v{paths.version(root)}"
    if git("status", "--porcelain"):
        raise Failed("в рабочей копии незаконченные правки. Закончи их, запусти self check и повтори")
    if not has(f"refs/tags/{tag}"):
        record(root, "upstream", tag)
        git("tag", tag, "upstream")
    try:
        git("merge", "--no-edit", tag)
    except Failed:
        names = git("diff", "--name-only", "--diff-filter=U").split("\n")
        git("merge", "--abort")
        raise Failed(f"мои правки конфликтуют с {tag}: {', '.join(names)}. Работает прежняя версия. Попроси меня разобрать "
                     f"конфликт: в копии git merge {tag}, исправить, git add, затем self check и self install") from None


def start():
    """История своя, без адреса на GitHub: официальные версии в ветке upstream, правки в local."""
    src, base = folder(), official()
    tag = f"v{paths.version(base)}"
    if (src / ".git").exists():
        if not has(f"refs/tags/{tag}"):
            join(base)
        return status()
    if src.exists():
        raise Failed(f"папка {src} уже занята")
    if subprocess.run([GIT, "init", "-q", "--template=", str(src)], capture_output=True).returncode:
        raise Failed("git не запустился. Поставь инструменты Apple: xcode-select --install")
    (src / ".git/info").mkdir()
    (src / ".git/info/exclude").write_text("__pycache__/\n.DS_Store\n")
    record(base, "upstream", tag)
    git("tag", tag, "upstream")
    git("branch", "local", "upstream")
    if paths.installed() != base:
        record(paths.installed(), "local", paths.installed().name)
    git("symbolic-ref", "HEAD", "refs/heads/local")
    git("reset", "-q", "--hard")
    print(f"Рабочая копия: {src}, ветка local. Правь там и добавляй тесты. Потом self check и self install.")


def ready():
    if not (folder() / ".git").exists():
        raise Failed("рабочей копии нет, сначала self start")


def export(tree, root):
    root.mkdir()
    git("archive", "-o", f"{root}.tar", tree)
    subprocess.run(["/usr/bin/tar", "-xf", f"{root}.tar", "-C", str(root)], check=True)


def check():
    ready()
    stamp().unlink(missing_ok=True)
    if git("ls-files", "-u"):
        raise Failed("слияние не закончено: исправь спорные места и сделай git add")
    git("add", "-A")
    if git("status", "--porcelain") or (folder() / ".git/MERGE_HEAD").exists():
        git("commit", "-m", "Правка")
    tree = git("rev-parse", "HEAD^{tree}")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d).resolve() / "code"
        export(tree, root)
        print("Проверяю тестами...")
        update.test(root)
        for args in (["zayka", "help"], ["-c", "import zayka.core"]):
            r = update.clean(root, *args)
            if r.returncode:
                raise Failed(f"код не запускается\n{r.stderr[-3000:]}")
    stamp().write_text(tree)
    print("Проверка пройдена.")


# ---------- установка ----------

def install(note):
    ready()
    tree = git("rev-parse", "HEAD^{tree}")
    if git("status", "--porcelain") or not stamp().exists() or stamp().read_text() != tree:
        raise Failed("проверки не было или после неё код изменился. Сначала self check")
    if not note:
        raise Failed('напиши владельцу, зачем это: self install "зачем"')
    versions, base = paths.prefix() / "versions", official()
    with tempfile.TemporaryDirectory(dir=versions, prefix=".new-") as d:
        root = Path(d) / "code"
        export(tree, root)
        version = paths.version(root)
        if version != paths.version(base):  # копия уже слита с новым выпуском
            base = versions / version
            if update.key(version) < update.key(paths.version(official())) or not base.is_dir():
                raise Failed(f"копия сделана от версии {version or '?'}. Сначала self start или zayka update")
        if not changes(paths.installed(), root):
            raise Failed("правок нет, ставить нечего")
        last = max([int(p.name.split("+local.")[1]) for p in versions.glob("*+local.*")], default=0)
        stage = versions / f"{base.name}+local.{last + 1}"
        request(stage, note, tree, lambda: os.replace(root, stage))


def settled(con, what):
    try:
        return judge.alone(con, what)
    except ZaykaError as e:
        raise Failed(str(e).rstrip(".")) from None


def request(new, note="", tree="", prepare=lambda: None):
    """Передать дело отдельному заданию: этот ход должен закончиться раньше перезапуска."""
    if service.state(LABEL):
        raise Later("прошлый вопрос ещё ждёт ответа владельца")
    if not service.state():
        raise Failed("служба не запущена, спросить владельца некому")
    with closing(store.connect()) as con:
        go = settled(con, f"Поставить правку программы самого помощника: {note}" if note else "Вернуть прошлую версию программы самого помощника")
    if go is False:
        raise Failed(persona.t(config.load(), "alone_no").rstrip("."))
    prepare()
    pending().write_text(json.dumps({"old": paths.installed().name, "new": new.name, "note": note, "tree": tree, "free": bool(go)}))
    service.bootout(LABEL)
    service.write_plist(LABEL, [paths.python(), "-u", str(official() / "zayka"), "self", "guard"], RunAtLoad=True)
    service.bootstrap(LABEL)
    print(("Вопроса не будет, владелец это разрешил. " if go else "Владельцу уходит вопрос с кнопкой, второй раз не спрашивай. ") + "Закончи ход: переключение начнётся после него, "
          "о результате придёт сообщение.")


def merge(root):
    """zayka update при местных правках: слить, проверить, спросить."""
    if not (folder() / ".git").exists():
        start()
    join(root)
    check()
    install(f"Обновление до версии {paths.version(root)}, мои правки сохранены.")


def back(where, terminal):
    old, last = paths.installed(), paths.prefix() / "previous"
    new = old.with_name(last.read_text()) if last.exists() and not where else official()
    if new == old or not new.is_dir():
        new = official()
    if new == old:
        raise Failed(f"уже стоит официальная версия {old.name}")
    if terminal:  # человек решил сам, а служба могла и не работать
        return apply(old, new)
    request(new)


# ---------- отдельное задание ----------

def changes(old, new):
    """["M zayka/core.py", ...] по самим папкам, а не по истории копии."""
    def files(root):
        return {str(p.relative_to(root)): p for p in root.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"}
    a, b = files(old), files(new)
    same = lambda n: a[n].read_bytes() == b[n].read_bytes() and os.access(a[n], os.X_OK) == os.access(b[n], os.X_OK)
    return [f"{'+' if n not in a else '-' if n not in b else '~'} {n}" for n in sorted({*a, *b})
            if n not in a or n not in b or not same(n)]


def question(old, new, note):
    """(вопрос простыми словами, подробности)"""
    files = changes(old, new)
    more = f"{new.name} вместо {old.name}\nФайлов: {len(files)}\n" + "\n".join(files)
    back = "На минуту перезапущусь. Если что-то пойдёт не так, прежняя версия вернётся сама."
    if not note:
        return f"<b>Вернуть мою прошлую версию?</b>\n\n<i>{back}</i>", more
    risks = [k for k, v in RISKS.items() if any(re.match(v, f[2:]) for f in files)]
    return (persona.say(config.load(), "<b>Поправил{а|} свою программу. Поставить?</b>\n\nЗачем: ") + permissions.line(note, 500) + "\n\n"
            + (f"<b>Осторожно, правка задевает важное</b>\n" + "".join(f"• {r}\n" for r in risks) + "\n" if risks else "") + f"<i>{back}</i>"), more


def ask(text, more):
    """Кнопка нужна при любом уровне разрешений. К ходу вопрос не привязан: ход к ответу уже закончится."""
    nonce, end = secrets.token_hex(12), time.time() + permissions.WAIT
    with closing(store.connect()) as con:
        with con:
            con.execute("INSERT INTO perms VALUES(?,?,?,'open',?)", (nonce, f"self:{nonce}", nonce, time.time()))
            permissions.keep_details(nonce, more)
            store.notify(con, text, permissions.buttons(config.load(), nonce, "yes", "no"), html=True)
        while permissions.is_open(con, nonce) and time.time() < end:
            with con:
                con.execute("UPDATE perms SET alive=? WHERE nonce=?", (time.time(), nonce))
            time.sleep(permissions.POLL)
        with con:
            con.execute("UPDATE perms SET state='expired' WHERE nonce=? AND state='open'", (nonce,))
        return con.execute("SELECT state FROM perms WHERE nonce=?", (nonce,)).fetchone()[0]


def proof(name):
    """Служба поднялась, но умеет ли она писать владельцу? Иначе о возврате нельзя было бы даже попросить."""
    if service.state() is None:
        return
    with closing(store.connect()) as con:
        with con:
            store.notify(con, f"<b>Готово, работает версия {name}</b>\nВернуть прежнюю: «верни прошлую версию».", html=True)
            row = con.execute("SELECT max(id) FROM outbox").fetchone()[0]
        end = time.monotonic() + SENT
        while con.execute("SELECT 1 FROM outbox WHERE id=?", (row,)).fetchone():
            if time.monotonic() > end:
                with con:
                    con.execute("DELETE FROM outbox WHERE id=?", (row,))
                raise Failed("новая версия не смогла отправить сообщение")
            time.sleep(.5)


def apply(old, new, tree=""):
    with open(paths.prefix() / "update.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if paths.installed() != old or tree and tree_of(new) != tree:
            raise Failed("пока шёл вопрос, код изменился. Нужно проверить и спросить ещё раз")
        update.switch(old, new, lambda: proof(new.name))
        (paths.prefix() / "previous").write_text(old.name)
        update.prune({old, new, official()})
    update.bridge()
    print(f"Готово, версия {new.name}.")


def guard():
    service.refuse_inside()
    service.plist(LABEL).unlink(missing_ok=True)  # после перезагрузки Mac само не повторится
    p = json.loads(pending().read_text())
    pending().unlink()
    old, new = (paths.prefix().resolve() / "versions" / p[k] for k in ("old", "new"))
    try:
        if not p.get("free") and (answer := ask(*question(old, new, p["note"]))) != "yes":
            raise Failed("ты не разрешил" if answer == "no" else "ответа не было")
        end = time.monotonic() + IDLE
        while update.busy():
            if time.monotonic() > end:
                raise Failed("я всё это время была занята")
            time.sleep(1)
        apply(old, new, p["tree"])
    except (Failed, SystemExit, OSError) as e:
        if update.key(paths.version(new)) > update.key(paths.version(official())):  # ночью это обновление не повторяем
            (paths.prefix() / "failed").write_text(paths.version(new) + "\n")
        if p["tree"] and paths.installed() != new:
            shutil.rmtree(new, ignore_errors=True)
        update.tell(f"<b>Моя программа не поменялась</b>\nПричина: {permissions.line(e, 1000)}.", html=True)
        raise


# ---------- команда ----------

def status():
    print(f"Работает {paths.installed().name}, официальная {official().name}.")
    if (folder() / ".git").exists():
        print(f"Рабочая копия: {folder()}\n" + git("diff", "--stat", "upstream"))


def allowed():
    """True: человек в Терминале. False: его прямая просьба в чате. Сторожу, пересланному тексту и частям записи нельзя."""
    turn = os.environ.get("ZAYKA_TURN", "")
    if not turn and not service.inside():
        return True
    if common.source(turn) not in common.OWNERS:
        raise Failed("менять свой код можно только по прямой просьбе владельца")
    return False


def main(argv):
    cmd, rest = (argv or ["status"])[0], argv[1:]
    if cmd not in ("status", "start", "check", "install", "back", "guard") or cmd == "back" and rest not in ([], ["official"]):
        print(__doc__)
        return 2
    try:
        if not paths.installed() or ROOT.parent != paths.installed().parent:
            raise Failed(f"это папка разработки {ROOT}, правь код прямо в ней")
        if ROOT != official():
            os.execv(paths.python(), [paths.python(), str(official() / "zayka"), "self", *argv])
        if cmd in ("status", "guard"):
            return {"status": status, "guard": guard}[cmd]()
        terminal = allowed()
        if cmd == "back":
            return back(rest, terminal)
        return install(" ".join(rest).strip()) if cmd == "install" else {"start": start, "check": check}[cmd]()
    except Failed as e:
        raise SystemExit(f"Не вышло: {e}.") from None

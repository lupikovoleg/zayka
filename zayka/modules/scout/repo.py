"""Состояние git в папках проектов: только чтение, без запуска чего-либо из настроек репозитория и без сети."""
import hashlib
import os
import shutil
import subprocess
from collections import namedtuple

# /usr/bin/git на Mac без инструментов разработчика открывает окно установки, поэтому берём настоящий.
PLACES = ("/opt/homebrew/bin/git", "/usr/local/bin/git", "/Library/Developer/CommandLineTools/usr/bin/git",
          "/Applications/Xcode.app/Contents/Developer/usr/bin/git")
SAFE = {"core.fsmonitor": "false", "core.hooksPath": "/dev/null", "core.untrackedCache": "false",
        "status.submoduleSummary": "false", "core.sshCommand": "/usr/bin/false", "credential.helper": ""}

Repo = namedtuple("Repo", "fp changed ahead files branch")


class Broken(Exception):
    pass


def exe():
    found = next((p for p in PLACES if os.access(p, os.X_OK)), None) or shutil.which("git")
    return None if found == "/usr/bin/git" and os.uname().sysname == "Darwin" else found


def environ(settings):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
               GIT_ASKPASS="/usr/bin/false", LC_ALL="C", GIT_CONFIG_COUNT=str(len(settings)))
    for i, (k, v) in enumerate(settings.items()):  # не через -c: там имя со знаком «=» обрезалось бы
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    return env


def run(folder, args, settings=SAFE, ok=(0,)):
    git = exe()
    if not git:
        raise Broken("нет программы git")
    try:
        r = subprocess.run([git, "--no-optional-locks", *args], cwd=folder, env=environ(settings), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Broken(type(e).__name__) from None
    if r.returncode not in ok:
        raise Broken("git не прочитал папку")
    return r.stdout


def filters(folder):
    """Фильтры из настроек репозитория git status запустил бы сам. Пустая команда их выключает."""
    names = run(folder, ["config", "--null", "--name-only", "--get-regexp", r"^filter\."], ok=(0, 1)).split(b"\0")
    drivers = {os.fsdecode(n).rpartition(".")[0] for n in names if n}
    return {f"{d}.{what}": value for d in drivers
            for what, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false"))}


def state(folder):
    """Repo или None, если всё сохранено и отправлено."""
    if not os.path.isdir(folder):
        raise Broken("папки нет")
    raw = run(folder, ["status", "--porcelain=v2", "--branch", "-z", "--no-renames", "--untracked-files=normal",
                       "--ignore-submodules=all"], {**SAFE, **filters(folder)})
    root = os.fsdecode(run(folder, ["rev-parse", "--show-toplevel"]).rstrip(b"\n"))
    files, ahead, branch, newest = [], 0, "", 0
    for item in os.fsdecode(raw).split("\0"):
        if item.startswith("# branch.head "):
            branch = item[14:]
        elif item.startswith("# branch.ab "):
            ahead = int(item.split()[2])
        elif item[:2] in ("1 ", "u ", "? "):
            name = item.split(" ", {"1": 8, "u": 10, "?": 1}[item[0]])[-1]
            files.append(name)
            try:  # в списке не видно, что файл правят дальше: смотрим ещё и время
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    if not files and not ahead:
        return None
    return Repo(hashlib.sha256(raw + str(newest).encode()).hexdigest()[:16], len(files), ahead, files[:10], branch)

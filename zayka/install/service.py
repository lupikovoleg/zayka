"""Фоновая служба: агент launchd. Работает от имени человека, без sudo."""
import os
import plistlib
import shutil
import subprocess
import time
from pathlib import Path

from .. import config
from . import paths

LABEL, UPDATER = "zayka.agent", "zayka.update"
NOW = "zayka.update-now"         # обновление по кнопке, живёт только на время установки
OLD_LABEL = "ru.zayka.bot"       # прежний бот, из которого умеет переносить migrate
LAUNCHCTL = "/bin/launchctl"
LOG_MAX = 10_000_000
WAIT = 45                        # ядро до 10 секунд останавливает мозг, launchd ждёт 20 и завершает силой
PLACES = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]


def launchctl(*args):
    return subprocess.run([LAUNCHCTL, *args], capture_output=True, text=True, timeout=60)


def domain():
    return f"gui/{os.getuid()}"


def plist(label=LABEL) -> Path:
    return Path.home() / "Library/LaunchAgents" / f"{label}.plist"


def state(label=LABEL):
    """None: не загружена. 0: загружена, но не работает. Иначе номер процесса."""
    r = launchctl("print", f"{domain()}/{label}")
    if r.returncode:
        return None
    for line in r.stdout.splitlines():
        if line.strip().startswith("pid = "):
            return int(line.split("=")[1])
    return 0


def search_path():
    """У launchd короткий PATH. Добавляем папки, где программы нашлись сейчас: например, node из nvm."""
    found = [shutil.which(n) for n in ("claude", "codex", "plaud", "node", "ffmpeg", "whisper-cli")]
    dirs = [os.path.dirname(os.path.abspath(p)) for p in found if p] + [str(Path.home() / ".local/bin")] + PLACES
    return ":".join(dict.fromkeys(dirs))


def write_plist(label, args, **extra):
    log = config.home() / ("zayka.log" if label == LABEL else "update.log")
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    os.close(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600))
    data = {"Label": label, "ProgramArguments": args, "WorkingDirectory": str(config.home().absolute()),
            "EnvironmentVariables": {"PATH": search_path(), "ZAYKA_HOME": str(config.home().absolute()),
                                     "ZAYKA_PREFIX": str(paths.prefix().absolute()), "PYTHONUTF8": "1"},
            "StandardOutPath": str(log.absolute()), "StandardErrorPath": str(log.absolute()), **extra}
    plist(label).parent.mkdir(parents=True, exist_ok=True)
    tmp = plist(label).with_suffix(".tmp")
    tmp.write_bytes(plistlib.dumps(data))
    os.replace(tmp, plist(label))


def command(*argv):
    # Через current: после обновления служба сама запускает новую версию.
    return [paths.python(), "-u", str(paths.current().absolute() / "zayka"), *argv]


def bootout(label=LABEL):
    """Остановить и дождаться конца: иначе launchd откажется запускать заново."""
    if state(label) is None:
        return
    launchctl("bootout", f"{domain()}/{label}")
    end = time.monotonic() + WAIT
    while state(label) is not None or (label == LABEL and paths.locked(config.home() / "lock")):
        if time.monotonic() > end:
            raise SystemExit("Служба не останавливается. Подожди минуту и попробуй ещё раз.")
        time.sleep(.2)


def bootstrap(label=LABEL):
    log = config.home() / "zayka.log"
    if label == LABEL and log.exists() and log.stat().st_size > LOG_MAX:
        os.replace(log, log.with_suffix(".log.1"))
        os.close(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600))
    launchctl("enable", f"{domain()}/{label}")
    r = launchctl("bootstrap", domain(), str(plist(label)))
    if r.returncode:
        raise SystemExit(f"launchd не запустил службу {label}, код {r.returncode}.")


def healthy(timeout=60, settle=10):
    """Поднялась: ядро взяло замок и один и тот же процесс живёт settle секунд подряд."""
    end, pid, since = time.monotonic() + timeout, None, 0
    while time.monotonic() < end:
        now = state()
        if not now or not paths.locked(config.home() / "lock"):
            pid = None
        elif now != pid:
            pid, since = now, time.monotonic()
        elif time.monotonic() - since >= settle:
            return True
        time.sleep(.3)
    return False


def inside():
    """Запущены ли мы изнутри самой службы: остановив её, мы оборвали бы и себя."""
    if os.environ.get("ZAYKA_TURN"):
        return True
    pid, me = state(), os.getpid()
    if not pid:
        return False
    out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
    parents = {int(a): int(b) for a, b in (line.split() for line in out.splitlines())}
    while me > 1:
        if me == pid:
            return True
        me = parents.get(me, 0)
    return False


def refuse_inside():
    if inside():
        raise SystemExit("Из самой Зайки это сделать нельзя: она остановит себя на полпути. Запусти команду в Терминале.")


def install():
    sec = config.secrets()
    if not (sec.get("TELEGRAM_BOT_TOKEN") and sec.get("OWNER_ID")):
        raise SystemExit("Сначала настройка: zayka setup")
    if not paths.installed():
        raise SystemExit(f"Код не установлен в {paths.prefix()}. Сначала запусти install.sh")
    if state(OLD_LABEL) is not None:
        print(f"Внимание: работает и прежний бот ({OLD_LABEL}). С одним токеном они будут мешать друг другу.")
    from . import setup  # здесь, иначе круговой импорт
    if not setup.refresh(config.load()):  # мог смениться Python или папка кода
        print("Мост к Claude Desktop не обновился, настрой его заново: zayka setup modules")
    bootout()
    # caffeinate не даёт Mac уснуть от бездействия. Ядро остаётся главным процессом службы.
    write_plist(LABEL, ["/usr/bin/caffeinate", "-i", *command("run")],
                RunAtLoad=True, KeepAlive=True, ThrottleInterval=30)
    bootstrap()


def report():
    ok = healthy()
    print("Служба работает." if ok else
          f"Служба не поднялась. Проверь: zayka doctor. Журнал: {config.home() / 'zayka.log'}")
    return 0 if ok else 1


def main(argv):
    cmd = argv[0] if len(argv) == 1 else ""
    if cmd == "status":
        pid = state()
        print("Служба не запущена." if pid is None else f"Служба работает, процесс {pid}." if pid else
              f"Служба загружена, но сейчас не работает. Журнал: {config.home() / 'zayka.log'}")
        return 0 if pid else 1
    if cmd not in ("install", "start", "stop", "restart", "uninstall"):
        print("service install | start | stop | restart | status | uninstall")
        return 2
    refuse_inside()
    if cmd == "install":
        install()
        return report()
    if cmd in ("stop", "uninstall"):
        bootout()
        if cmd == "stop":  # иначе вернулась бы при следующем входе в систему
            launchctl("disable", f"{domain()}/{LABEL}")
            print("Остановлена. Вернуть: zayka service start")
            return 0
        bootout(UPDATER)
        bootout(NOW)
        for label in (LABEL, UPDATER, NOW):
            plist(label).unlink(missing_ok=True)
        print(f"Служба удалена. Настройки остались в {config.home()}, код в {paths.prefix()}.")
        return 0
    if not plist().exists():
        raise SystemExit("Служба ещё не установлена: zayka service install")
    if cmd == "restart":
        bootout()
    if state() is None:
        bootstrap()
    return report()

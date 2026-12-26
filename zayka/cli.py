"""Зайка: личный помощник в Telegram.

  run                                  служба: принимать и выполнять команды
  remind "ГГГГ-ММ-ДД ЧЧ:ММ" ["текст"]  напомнить владельцу; без текста он читается из stdin
  remind list | remind cancel НОМЕР    что запланировано и отмена
  routine add|list|when|text|now|pause|resume|remove   регулярные дела: просьба, которая выполняется по расписанию
  say ["текст"]                        написать владельцу посреди долгой работы, HTML; без текста из stdin
  tell                                 из разговора рядом: передать слова владельца идущей работе
  forwarded [НОМЕР]                    недавно пересланные владельцем чужие сообщения
  file [--photo] ПУТЬ...               отправить владельцу файлы или картинки
  module ИМЯ ...                       команды модуля
  extension new|check|install|list|disable|remove ИМЯ   постоянные умения, которые Зайка пишет себе сама
  extension set ИМЯ НАСТРОЙКА ЗНАЧЕНИЕ   настройка умения, действует сразу
  permission-hook                      хук Claude Code: вопрос о разрешении уходит в Telegram
  app                                  связь с приложением для Mac: строки JSON, из самой Зайки не работает
  setup | doctor | service | update | migrate   установка и обслуживание
  self [start|check|install "зачем"|back [official]]   правка собственного кода
"""
import os
import sys
import time
from pathlib import Path

from . import config, safe, store
from .api import ZaykaError


OWN_TEXT = ("memory", "images", "places")      # places отмечает чужое сам; остальные модули отдают мозгу чужие письма, чаты, записи и диалоги


def remind(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] in ("list", "cancel"):
        return reminders(argv)
    try:
        due = time.mktime(time.strptime(argv[0], "%Y-%m-%d %H:%M"))
    except (ValueError, OverflowError):
        sys.exit("время нужно в виде ГГГГ-ММ-ДД ЧЧ:ММ")
    text = (" ".join(argv[1:]) or sys.stdin.read()).strip()
    if due <= time.time():
        sys.exit("это время уже прошло")
    if not text:
        sys.exit("пустое напоминание")
    con = store.connect()
    with con:
        con.execute("INSERT INTO reminders(due,text) VALUES(?,?)", (due, text))
    con.close()
    print("напомню", argv[0])


def reminders(argv):
    con = store.connect()
    try:
        if argv == ["list"]:
            rows = con.execute("SELECT id,due,text FROM reminders ORDER BY due").fetchall()
            return print("\n".join(f"{i}. {time.strftime('%Y-%m-%d %H:%M', time.localtime(due))} {text}" for i, due, text in rows)
                         or "Напоминаний нет.")
        if argv[0] != "cancel" or len(argv) != 2 or not (argv[1].isascii() and argv[1].isdigit()):
            sys.exit(__doc__)
        with con:
            done = con.execute("DELETE FROM reminders WHERE id=?", (int(argv[1]),)).rowcount
        if not done:
            sys.exit("такого напоминания нет, номера покажет remind list")
        print("напоминание снято")
    finally:
        con.close()


def say(argv):
    text = (" ".join(argv) or sys.stdin.read()).strip()
    if not text or len(text) > 10_000:
        sys.exit("пустой текст" if not text else "слишком длинно для сообщения посреди работы")
    con, turn = store.connect(), os.environ.get("ZAYKA_TURN", "")
    with con:
        store.notify(con, text, html=True)
        con.execute("UPDATE inbox SET progress=? WHERE turn=? AND status='running'", (time.time(), turn))
    con.close()
    print("отправлено владельцу")


def tell(argv):
    """Слова берёт код, а не мозг: до работы доходит ровно то, что написал владелец."""
    if argv:
        sys.exit(__doc__)
    con = store.connect()
    try:
        row = con.execute("SELECT text FROM inbox WHERE turn=? AND status='running' AND lane='side' AND source='telegram'",
                          (os.environ.get("ZAYKA_TURN", ""),)).fetchone()
        if not row:
            sys.exit("Это команда для разговора рядом с идущей работой.")
        print("Передано, дойдёт перед ближайшим шагом." if store.correct(con, row[0]) else
              "Та работа только что закончилась. Просьба уже стоит следующей, здесь её не выполняй.")
    finally:
        con.close()


def forwarded(argv):
    from .core import foreign_text
    if len(argv) > 1 or argv and not (argv[0].isascii() and argv[0].isdigit()):
        sys.exit(__doc__)
    con = store.connect()
    items = [i for i in store.get(con, "foreign", []) if not argv or i["id"] == int(argv[0])]
    if items:       # дальше в этом ходе есть чужой текст, и прав у хода меньше
        with con:
            con.execute("UPDATE inbox SET mixed=1 WHERE turn=?", (os.environ.get("ZAYKA_TURN", ""),))
            store.mark_seen(con, os.environ.get("ZAYKA_TURN", ""))
    con.close()
    print(foreign_text(config.load(), items) if items else "Пересланного нет: оно хранится 6 часов.")


def file(argv):
    """Только ставит в очередь: отправляет ядро, поэтому токен этой команде не нужен."""
    from .core import FILES
    from .telegram import MAX_FILE
    paths = [Path(a).expanduser().resolve() for a in argv if a != "--photo"]
    if not paths:
        sys.exit(__doc__)
    for p in paths:
        if not p.is_file():
            sys.exit(f"нет такого файла: {p}")
        if safe.never(p):
            sys.exit("секреты и файлы из папок настроек не отправляю")
        if not 0 < p.stat().st_size <= MAX_FILE:
            sys.exit(f"файл пустой или больше 50 МБ: {p.name}")
    con = store.connect(FILES)
    with con:
        con.executemany("INSERT INTO files(path,photo) VALUES(?,?)", [(str(p), int("--photo" in argv)) for p in paths])
    con.close()
    print("В очереди на отправку, ещё не доставлено:", ", ".join(p.name for p in paths) + ". Не пиши, что файл дошёл: если не дойдёт, "
          "узнаешь об этом в следующем ходе.")


def module(argv):
    from . import registry
    if not argv:
        sys.exit("укажи имя модуля")
    try:
        call = getattr(registry.package(argv[0], config.load()), "cli", None)
    except (ImportError, OSError) as e:
        sys.exit(f"модуль {argv[0]} не найден или не загружается ({type(e).__name__})")
    if not call:
        sys.exit(f"у модуля {argv[0]} нет своих команд")
    if argv[0] not in OWN_TEXT and (turn := os.environ.get("ZAYKA_TURN")):     # до вывода, иначе отметка опоздала бы
        con = store.connect()
        with con:
            store.mark_seen(con, turn)
        con.close()
    return call(argv[1:])


def main(argv):
    cmd, rest = (argv[0] if argv else ""), argv[1:]
    if cmd != "run":  # от службы umask унаследовал бы мозг, и его файлы закрылись бы от других программ
        os.umask(0o077)
    try:
        if cmd == "run":
            from . import core
            return core.run()
        if cmd == "permission-hook":
            from . import permissions
            return permissions.hook_main()
        if cmd == "app":
            from . import app
            return app.main(rest)
        if cmd == "routine":
            from . import routines
            return routines.main(rest)
        if cmd == "extension":
            from . import extend
            return extend.main(rest)
        if cmd in ("remind", "say", "tell", "forwarded", "file", "module"):
            return {"remind": remind, "say": say, "tell": tell, "forwarded": forwarded, "file": file, "module": module}[cmd](rest)
        if cmd in ("setup", "doctor", "service", "update", "migrate", "self"):
            from . import install
            code = install.main(argv)
            return sys.exit(code) if isinstance(code, int) and code else None
    except ZaykaError as e:
        sys.exit(str(e))
    if cmd in ("-h", "--help", "help"):
        return print(__doc__)
    sys.exit(__doc__)

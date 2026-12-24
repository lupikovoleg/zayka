"""Установка и обслуживание: setup, doctor, service, update, self, migrate.

  setup [bot] [brain] [persona] [modules] [voice] [service]   настройка; без слов по порядку вся
  doctor                                                      проверить всё, токены ИИ не тратятся
  service install|start|stop|restart|status|uninstall         фоновая служба
  update [--check] [vX.Y.Z]                                   поставить новую помеченную версию
  update --auto on|off                                        обновляться самой каждую ночь
  self [start|check|install "зачем"|back [official]]          правка собственного кода
  migrate [--from ПАПКА] [--memory ПАПКА] [--history ПАПКА] [--apply]
                                                              перенос со старого бота, заметок и прошлых диалогов
"""
import importlib
import subprocess
import sys

COMMANDS = ("setup", "doctor", "service", "update", "migrate", "self")


def main(argv):
    """Код выхода: 0 всё хорошо."""
    if not argv or argv[0] not in COMMANDS or {"-h", "--help"} & set(argv[1:]):
        print(__doc__)
        return 0 if argv and argv[0] in COMMANDS else 2
    try:
        return importlib.import_module(f"{__name__}.{argv[0]}").main(argv[1:]) or 0
    except (KeyboardInterrupt, EOFError):
        print("\nПрервано. Уже сохранённое осталось на месте, можно запустить ещё раз.", file=sys.stderr)
        return 130
    except subprocess.CalledProcessError as e:  # строка команды может быть длинной, печатаем только программу
        print(f"{e.cmd[0] if isinstance(e.cmd, list) else e.cmd}: код {e.returncode}", file=sys.stderr)
        return 1

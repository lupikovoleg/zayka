"""Вопросы человеку в терминале."""
import getpass
import sys


def need_terminal():
    """Секреты вводит человек. Агенту и конвейеру здесь делать нечего."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("Эту команду человек запускает сам, в обычном окне Терминала: она спросит секреты. "
                         "Агенту и чату их показывать нельзя.")


def ask(question, default=""):
    return input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default


def yes(question, default=False):
    got = input(f"{question} [{'Д/н' if default else 'д/Н'}]: ").strip().lower()
    return got in ("д", "да", "y", "yes") if got else default


def secret(question):
    return getpass.getpass(f"{question} (ввод не виден): ").strip()


def choose(question, options, default):
    """options: [(ключ, подпись)]. Возвращает ключ."""
    keys = [k for k, _ in options]
    print(question)
    for i, (_, title) in enumerate(options, 1):
        print(f"  {i}. {title}")
    while True:
        got = ask("Номер", str(keys.index(default) + 1))
        if got.isdecimal() and 1 <= int(got) <= len(keys):
            return keys[int(got) - 1]
        print("Нет такого варианта.")

import sys
from pathlib import Path

if not __package__:  # запуск папкой: python /путь/zayka, работает из любого каталога
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from zayka.cli import main  # noqa: E402

if __name__ == "__main__":
    main(sys.argv[1:])

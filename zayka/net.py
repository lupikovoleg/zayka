"""Скачать из интернета через curl, который есть в каждой macOS: он переживает обрывы связи там, где Python сдаётся, и умеет докачивать."""
import subprocess
import tempfile
import time
from pathlib import Path

CURL = "/usr/bin/curl"
TRIES = 6
PAUSE = 2


class Offline(Exception):
    """Не скачалось. refused: сайт ответил отказом, а не связь оборвалась."""
    def __init__(self, code):
        super().__init__(f"curl {code}")
        self.refused = code == 22


def pull(url, to, most, show=None):
    """Файл целиком, до most байт. Оборвалось: продолжаем с того же места, а если сайт так не умеет, то сначала."""
    to, code = Path(to), 0
    for left in reversed(range(TRIES)):
        p = subprocess.Popen([CURL, "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "20", "--speed-limit", "1000",
                              "--speed-time", "40", "--max-filesize", str(most), "-A", "zayka", "-C", "-", "-o", str(to), "--", url],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while (code := p.poll()) is None:
                if show and to.exists():
                    show(to.stat().st_size)
                time.sleep(.1)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        if not code:
            if show:
                show(to.stat().st_size)
            return
        if code in (22, 23, 63):        # отказ сайта, нет места, слишком большой: повтор не поможет
            break
        if code in (33, 36):            # докачивать этот сайт не умеет
            to.unlink(missing_ok=True)
        if left:
            time.sleep(PAUSE)
    raise Offline(code)


def text(url, most=20 * 2**20):
    with tempfile.TemporaryDirectory() as d:
        pull(url, Path(d) / "a", most)
        return (Path(d) / "a").read_text(errors="replace")

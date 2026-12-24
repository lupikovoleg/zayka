"""Ответы голосом: say на этом Mac, ffmpeg кодирует ogg/opus, а без него afconvert делает m4a. Наружу текст не уходит."""
import subprocess
import tempfile
from pathlib import Path

from zayka.extend import Base
from zayka.telegram import plain
from zayka.voice import tool

LONG = 700      # длиннее удобнее читать


def speak(text, folder):
    """Готовый файл голосового."""
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d) / "a.aiff"
        # Текст идёт через stdin: в аргументах он мог бы оказаться ключом программы.
        subprocess.run(["/usr/bin/say", "-o", str(raw), "-f", "-"], input=text.encode(), check=True, capture_output=True, timeout=45)
        folder.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(dir=folder)) / ("voice.ogg" if tool("ffmpeg") else "voice.m4a")
        subprocess.run([tool("ffmpeg"), "-nostdin", "-loglevel", "error", "-i", str(raw), "-ac", "1", "-c:a", "libopus", "-b:a", "32k", str(out)]
                       if tool("ffmpeg") else ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", str(raw), str(out)],
                       check=True, capture_output=True, timeout=45)
    return out


class Voice(Base):
    name, title = "voice_reply", "Ответы голосом"

    def on_reply(self, con, text, source):
        words = plain(text).strip()
        if self.ctx.setting(con, "mode") == "текст" or not words or len(words) > LONG or "<pre" in text or "http" in text:
            return False
        self.ctx.send_voice(con, speak(words, self.ctx.workdir / "voice"), instead=text)
        return True


def create(ctx):
    return Voice(ctx)

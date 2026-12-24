"""Распознавание речи на этом Mac: ffmpeg и whisper-cli. Наружу звук не уходит."""
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config, persona
from .api import ZaykaError

MODEL, VAD = "ggml-large-v3-turbo-q5_0.bin", "ggml-silero-v5.1.2.bin"
MAX_SECONDS, MAX_BYTES = 600, 20_000_000
FORMATS = "ogg,mp3,mov,mp4,m4a,3gp,3g2,mj2,wav,flac,aac"


def tool(name):
    """У службы launchd короткий PATH, поэтому Homebrew проверяем сами."""
    return shutil.which(name) or shutil.which(name, path="/opt/homebrew/bin:/usr/local/bin")


def missing():
    """Чего не хватает для распознавания: пустой список, если всё на месте."""
    return ([n for n in ("ffmpeg", "whisper-cli") if not tool(n)]
            + [m for m in (MODEL, VAD) if not (config.home() / "models" / m).exists()])


def playable(path, folder):
    """Голосовое в обычном звуковом формате: ogg Telegram снова принял бы за голосовое. Не вышло: тот же файл."""
    path, out = Path(path), Path(folder) / "voice.m4a"
    if path.suffix.lower() in (".m4a", ".mp3") or not tool("ffmpeg"):
        return path
    try:
        subprocess.run([tool("ffmpeg"), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file", "-i", str(path), "-vn",
                        "-c:a", "aac", "-b:a", "64k", str(out)], check=True, capture_output=True, timeout=60)
        return out
    except (OSError, subprocess.SubprocessError):
        return path


def transcribe(data, cfg):
    """Пустая строка: речи нет."""
    if lack := missing():
        raise ZaykaError(persona.t(cfg, "voice_missing", what=", ".join(lack)))
    models, hint = config.home() / "models", cfg["voice"].get("hint")
    with tempfile.TemporaryDirectory() as d:
        src, wav = Path(d) / "in", Path(d) / "a.wav"
        src.write_bytes(data)
        # Только обычные звуковые форматы и локальные файлы: запись мог прислать посторонний.
        subprocess.run([tool("ffmpeg"), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
                        "-format_whitelist", FORMATS, "-i", str(src), "-vn", "-ar", "16000", "-ac", "1", str(wav)],
                       check=True, capture_output=True, timeout=120)
        r = subprocess.run([tool("whisper-cli"), "-m", str(models / MODEL), "-l", cfg["language"],
                            "-nt", "-np", "-sns", "--vad", "-vm", str(models / VAD),
                            *(["--prompt", hint] if hint else []), "-f", str(wav)],
                           check=True, capture_output=True, text=True, timeout=300)
    return " ".join(r.stdout.split())

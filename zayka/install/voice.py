"""Голосовые: программы и модели для распознавания на этом Mac."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request

from .. import config, voice
from . import ui

HF = "https://huggingface.co"
# Размеры и SHA-256 взяты 24.12.2026 из API Hugging Face, из репозиториев авторов whisper.cpp:
# /api/models/ggerganov/whisper.cpp/tree/main и /api/models/ggml-org/whisper-vad/tree/main, поле lfs.oid.
MODELS = {
    voice.MODEL: (f"{HF}/ggerganov/whisper.cpp/resolve/main/{voice.MODEL}", 574041195,
                  "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2"),
    voice.VAD: (f"{HF}/ggml-org/whisper-vad/resolve/main/{voice.VAD}", 885098,
                "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf"),
}
BREW = {"ffmpeg": "ffmpeg", "whisper-cli": "whisper-cpp"}


def good(path, name):
    """Целый ли файл модели."""
    _, size, digest = MODELS[name]
    if not path.is_file() or path.stat().st_size != size:
        return False
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def download(name):
    """Файл появляется под своим именем только после проверки."""
    url, size, digest = MODELS[name]
    folder = config.home() / "models"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".part-")
    try:
        got, seen, shown = hashlib.sha256(), 0, -1
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(url, timeout=60) as r:
            while chunk := r.read(1 << 20):
                seen += len(chunk)
                if seen > size:
                    break
                got.update(chunk)
                f.write(chunk)
                if seen * 100 // size != shown:
                    shown = seen * 100 // size
                    print(f"\r{name}: {shown}%", end="", flush=True)
        print()
        if seen != size or got.hexdigest() != digest:
            raise SystemExit(f"{name}: файл не совпал с ожидаемым, он удалён. Повтори: zayka setup voice")
        os.replace(tmp, folder / name)
    except OSError as e:
        raise SystemExit(f"{name}: не скачалось ({type(e).__name__}). Проверь связь и повтори: zayka setup voice") from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def setup(cfg):
    print("\nГолосовые. Речь распознаётся на этом Mac, звук никуда не отправляется.")
    lack = [n for n in BREW if not voice.tool(n)]
    bad = [n for n in MODELS if not good(config.home() / "models" / n, n)]
    if not lack and not bad:
        print("Всё нужное уже есть.")
        cfg["voice"]["enabled"] = True
        return
    size = sum(MODELS[n][1] for n in bad) / 1e6
    print("Не хватает:", ", ".join(lack + ([f"модели речи, {size:.0f} МБ"] if bad else [])) + ".")
    if not ui.yes("Настроить голосовые?", True):
        cfg["voice"]["enabled"] = False
        return
    if lack:
        brew = shutil.which("brew") or shutil.which("brew", path="/opt/homebrew/bin")
        packages = [BREW[n] for n in lack]
        print("Команда:", "brew install", *packages)
        if not brew:
            print("Homebrew не найден. Поставь его сам с https://brew.sh, затем: zayka setup voice")
        elif ui.yes("Выполнить её сейчас?"):
            subprocess.run([brew, "install", *packages], check=False)
    for name in bad:
        download(name)
    lack = voice.missing()
    cfg["voice"]["enabled"] = not lack
    print("Голосовые готовы." if not lack else f"Пока выключены, не хватает: {', '.join(lack)}. Позже: zayka setup voice")

"""Голосовые: программы и модели для распознавания на этом Mac."""
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import config, net, voice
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


def download(name, show=None):
    """Файл появляется под своим именем только после проверки."""
    url, size, _ = MODELS[name]
    folder = config.home() / "models"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    show = show or (lambda n: print(f"\r{name}: {n * 100 // size}%", end="", flush=True))
    with tempfile.TemporaryDirectory(dir=folder, prefix=".part-") as d:
        tmp = Path(d) / name
        try:
            net.pull(url, tmp, size, lambda n: show(min(n, size)))
        except net.Offline as e:
            raise SystemExit(f"{name}: не скачалось ({e}). Проверь интернет и место на диске и попробуй ещё раз") from None
        print()
        if not good(tmp, name):
            raise SystemExit(f"{name}: файл не совпал с ожидаемым, он удалён. Попробуй ещё раз")
        tmp.chmod(0o600)
        os.replace(tmp, folder / name)


def lacking():
    """Какие модели скачать. По наличию файла, как и сама Зайка: сверка 575 МБ заняла бы секунды."""
    return [n for n in MODELS if not (config.home() / "models" / n).exists()]


def setup(cfg):
    print("\nГолосовые. Речь распознаётся на этом Mac, звук никуда не отправляется.")
    lack = [n for n in voice.missing() if n in BREW]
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

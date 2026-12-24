"""Какие пути нельзя трогать никогда и какие можно без вопроса. Решаем по настоящему пути, а не по записи."""
import ipaddress
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from . import config

SECRET = re.compile(r"(?i)\.env(?:\..+)?|.*\.env|.*\.(?:pem|p12|pfx|ppk|keychain(?:-db)?|kdbx)|id_(?:rsa|dsa|ecdsa|ed25519)[\w-]*|"
                    r"\.(?:netrc|npmrc|pypirc|pgpass|git-credentials|htpasswd)|credentials(?:\.json|\.ini)?|"
                    r"\.credentials\.json|cookies(?:\.sqlite|\.binarycookies)?|login data|key4\.db|logins\.json|\.claude\.json|"
                    r"(?:client_)?secrets?(?:\.(?:json|ya?ml|toml|txt|ini|env|cfg|conf|plist|enc))?|auth\.json|authorized_keys|.*\.session")
SAMPLE = re.compile(r"(?i).*\.env\.(?:example|sample|template|dist)|\.env\.(?:example|sample|template|dist)")
PRIVATE = (".ssh", ".codex", ".claude", ".aws", ".gnupg", ".kube", ".docker", ".config/gh", "Library/Keychains")
LIBRARY = (".claude", ".codex")     # навыки, память и диалоги мозга: читать можно всё, кроме входов и настроек, менять нет
SETUP = {"settings.json", "settings.local.json", "config.toml"}     # в настройках мозга бывают токены подключений
GUIDES = {".claude", ".codex", ".git", ".mcp.json", "claude.md", "agents.md"}      # указания и хуки для следующих ходов
SKIP = {"node_modules", ".git", ".venv", "__pycache__"}


def same(path):
    """Файловая система Mac не различает регистр и способ записи букв, значит, и мы не должны."""
    return tuple(unicodedata.normalize("NFC", p).casefold() for p in Path(path).parts)


def inside(path, folder):
    a, b = same(path), same(folder)
    return a[:len(b)] == b


def real(path, cwd=None):
    p = Path(path).expanduser()
    if not p.is_absolute():
        if not cwd:
            raise ValueError("неизвестно, от какой папки считать путь")
        p = Path(cwd) / p
    return Path(os.path.realpath(p))


def roots():
    """Папки с настройками и входами: как записаны и куда ведут на самом деле."""
    base = Path.home()
    out = [config.home().expanduser().absolute(), base / ".config/plaud-bot", *(base / p for p in PRIVATE)]
    try:
        out += [p for p in (base / ".config").iterdir() if p.name.casefold().startswith("zayka")]
    except OSError:
        pass
    return sorted({str(q) for p in out for q in (p, os.path.realpath(p))})


def secret_name(name):
    return bool(SECRET.fullmatch(name)) and not SAMPLE.fullmatch(name)


def locked(path):
    """Лежит в папке с настройками или входами."""
    return any(inside(q, r) for q in (path, os.path.realpath(path)) for r in roots())


def never(path):
    """Секрет или папка настроек: владельцу не отправляем и мозгу не отдаём даже с разрешения."""
    names = {Path(path).name, Path(os.path.realpath(path)).name}
    return any(map(secret_name, names)) or locked(path)


def hidden(path):
    """Прочитать можно только с разрешения."""
    p = os.path.realpath(path)
    return never(path) and (secret_name(Path(p).name) or Path(p).name.casefold() in SETUP or not any(inside(p, os.path.realpath(Path.home() / d)) for d in LIBRARY))


def plain(path, cwd=None):
    """Обычный файл рабочей папки: писать в него можно без вопроса."""
    return free(path, cwd) and not GUIDES & set(same(real(path, cwd)))


def free(path, cwd=None, cfg=None):
    """Файл рабочей папки, в которой лежат и картинки, и вложения. Ссылка наружу сюда не проходит."""
    try:
        p = real(path, cwd)
        return inside(p, os.path.realpath(config.workdir(cfg or config.load()))) and not never(p)
    except (OSError, ValueError, KeyError, RuntimeError):
        return False


def has_secret(folder, limit=20_000):
    """Есть ли в дереве файл с секретом. Слишком большое дерево не проверить, поэтому тоже да."""
    seen = 0
    for top, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP]
        seen += len(files) + len(dirs)
        if seen > limit or any(map(secret_name, files)):
            return True
    return False


def public_url(url):
    """Обычный публичный адрес, в который трудно вложить чужие данные. Остаток риска: примерно сотня знаков на запрос."""
    try:
        u = urlsplit(url)
        host = (u.hostname or "").rstrip(".")
        if u.scheme not in ("http", "https") or u.username is not None or u.port not in (None, 80, 443) or "." not in host:
            return False
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z][a-z0-9-]+", host) or host.endswith((".local", ".internal", ".localhost", ".lan", ".home")):
        return False
    return (len(url) <= 300 and len(u.query) + len(u.fragment) <= 100 and len(host) <= 80
            and not re.search(r"[\w+=%]{40,}", u.path + "?" + u.query))

"""Раз в сутки смотрит, не вышла ли новая версия. Об одной версии пишет один раз, ставит её только по нажатию."""
import html
import json
import re
import time
import urllib.request
from pathlib import Path

from . import permissions, persona, store
from .api import ZaykaError
from .telegram import log

EVERY, AGAIN = 86400, 3600
QUIET = (22, 9)                 # часы, когда об обновлении молчим
API = "https://api.github.com/repos/"
ABOUT = 1500                    # знаков описания
TEXTS = {
    "out": ("<b>Вышла новая версия {v}</b>\nСейчас стоит {have}.\n\n", "<b>New version {v} is out</b>\nYou have {have}.\n\n"),
    "what": ("<b>Что изменилось</b>\n", "<b>What changed</b>\n"),
    "link": ("Что изменилось", "What changed"),
    "how": ("<i>На пару минут перезапущусь. Если что-то пойдёт не так, прежняя версия вернётся сама.</i>",
            "<i>I will restart for a couple of minutes. If anything goes wrong, the current version comes back by itself.</i>"),
    "go": ("Обновить", "Update"), "later": ("Позже", "Later"),
    "going": ("Обновляюсь", "Updating"), "put_off": ("Хорошо, позже: /settings", "OK, later: /settings"),
    "no_start": ("<b>Обновление не началось</b>\nПопробуй ещё раз чуть позже: /settings", "<b>The update did not start</b>\nTry again a bit later: /settings"),
}


def t(cfg, key, **kw):
    return persona.pick(cfg, TEXTS[key], **kw)


def quiet(now):
    h, (a, b) = time.localtime(now).tm_hour, QUIET
    return h >= a or h < b


def running():
    """Папка установленной версии, если работаем именно из неё. В папке разработки обновляться нечему."""
    from .install import paths
    root = paths.installed()
    return root if root and root in Path(__file__).resolve().parents else None


def waiting(con):
    """Версия, о которой уже рассказали, но ещё не поставили."""
    from .install import paths, update
    root, v = running(), store.get(con, "news:version", "")
    return v if root and v and update.key(v) > update.key(paths.version(root)) else ""


def tidy(text):
    """Описание выпуска обычным текстом: Markdown в Telegram выглядел бы мусором."""
    text = re.sub(r"<!--.*?-->|^#+[ \t]*|\*\*|__|`", "", text.replace("\r", ""), flags=re.S | re.M)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"^[ \t]*[-*+][ \t]+", "• ", text, flags=re.M)).strip()


def told(url):
    """Выпуски с GitHub. Не вышло: пустой список, хватит и ссылки."""
    m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    if not m:
        return []
    try:
        req = urllib.request.Request(f"{API}{m[1]}/releases?per_page=30", headers={"User-Agent": "zayka"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return [x for x in json.load(r) if not x.get("draft")]
    except Exception as e:
        log(f"описание версии: {type(e).__name__}")
        return []


def notes(url, versions):
    """Описания выпусков, новые сверху."""
    said = {x["tag_name"]: tidy(x.get("body") or "") for x in told(url)}
    return "\n\n".join(filter(None, (said.get(f"v{v}") for v in reversed(versions))))


def about(said, version):
    return next((tidy(x.get("body") or "")[:ABOUT] for x in said if x["tag_name"] == f"v{version}"), "")


def package(said):
    """Самый новый выпуск, в котором есть приложение."""
    from .install import update
    found = [{"version": x["tag_name"][1:], "url": f["browser_download_url"], "notes": tidy(x.get("body") or "")[:ABOUT]}
             for x in said if update.TAG.fullmatch(x["tag_name"]) and not x.get("prerelease")
             for f in x.get("assets") or [] if f["name"].endswith(".dmg") and f["browser_download_url"].startswith("https://github.com/")]
    return max(found, key=lambda p: update.key(p["version"]), default=None)


def look(con):
    """Проверить сейчас, по просьбе из окна. Найденное видно там же, поэтому в чат о нём уже не пишем."""
    from .install import paths, update
    try:
        url, root = update.source(), running()
        new = [v for v in update.releases(url) if root and update.key(v) > update.key(paths.version(root))]
    except update.Later:
        raise ZaykaError("Не получилось проверить. Посмотри, есть ли интернет.") from None
    except update.Failed as e:
        raise ZaykaError(f"Не получилось проверить: {e}.") from None
    with con:
        store.put(con, "news:looked", time.time())
        if new:
            store.put(con, "news:version", new[-1])
    return told(url)


def step(con, cfg):
    from .install import paths, service, update
    now, root = time.time(), running()
    if not root or now < store.get(con, "news:next", 0) or quiet(now) or service.plist(service.UPDATER).exists():
        return      # при автообновлении спрашивать не о чем
    have, wait, new = paths.version(root), EVERY, []
    try:
        url = update.source()
        new = [v for v in update.releases(url) if update.key(v) > update.key(have)]
    except update.Later:
        wait = AGAIN
    except update.Failed as e:
        log(f"новые версии: {e}")
    broken = paths.prefix() / "failed"
    text = None
    if new and new[-1] != store.get(con, "news:version") and not (broken.exists() and broken.read_text().strip() == new[-1]):
        said = notes(url, new)
        link = html.escape(f"{url.removesuffix('.git')}/compare/v{have}...v{new[-1]}")
        text = t(cfg, "out", v=new[-1], have=have) + (t(cfg, "what") + permissions.soft(said, ABOUT) if said else
                                                      f'<a href="{link}">{t(cfg, "link")}</a>') + "\n\n" + t(cfg, "how")
    with con:
        store.put(con, "news:next", now + wait)
        if text:
            store.put(con, "news:version", new[-1])
            store.notify(con, text, [[t(cfg, "go"), f"u:go:{new[-1]}"], [t(cfg, "later"), f"u:later:{new[-1]}"]], html=True)


def press(con, cfg, arg):
    """(подпись вместо кнопок, версия для установки) или None."""
    verb, _, v = arg.partition(":")
    if verb == "app":       # приложение для Mac
        from .install import mac
        said = mac.press(con, cfg, v)
        return (said, None) if said else None
    if not v or v != waiting(con):
        return None
    return (t(cfg, "going"), v) if verb == "go" else (t(cfg, "put_off"), None) if verb == "later" else None


def launch(version):
    """Отдельное задание launchd: обновление останавливает службу, а с ней остановило бы и само себя."""
    from .install import service
    if service.state(service.NOW):
        return
    service.bootout(service.NOW)
    service.write_plist(service.NOW, service.command("update", "--button", f"v{version}"), RunAtLoad=True)
    service.bootstrap(service.NOW)

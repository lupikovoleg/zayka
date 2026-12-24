"""Виды проверок для наблюдений. Набор закрытый: ИИ выбирает цель из найденных кодом, но не что с ней делать.

Новый вид: класс с target, probe, name и каждый, добавленный в CHECKS. Проверка только читает открытое всем,
без входа, команд оболочки, форм и токенов.
"""
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections import namedtuple

# ok: None значит «проверить нельзя» (адрес внутренний), это не авария.
Outcome = namedtuple("Outcome", "ok text expires", defaults=("", 0))

AGENT = "Mozilla/5.0 (compatible; uptime-check/1.0)"  # без имени владельца и проекта
TIMEOUT, TOTAL, HOPS = 10, 20, 3
CONTROL = ("https://www.apple.com/", "https://www.google.com/", "https://ya.ru/", "https://www.cloudflare.com/")
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:xn--[a-z0-9-]{2,59}|[a-z]{2,63})")
URL = re.compile(r"(https?)://([^/?#\\@\s:]+)(?::(\d{1,5}))?(/[^?#\\\s]*)?", re.I)
PATH = re.compile(r"/(?:(?:health|status|ping)/?)?")
INNER = re.compile(r"(?:^|\.)(?:local|localhost|localdomain|internal|intranet|lan|home|corp|private|test|example|invalid|onion|arpa|"
                   r"example\.(?:com|net|org))$")


class Bad(ValueError):
    """Адрес не подходит. Текст можно показать владельцу."""


def host_of(raw):
    try:
        host = raw.rstrip(".").lower()
        host = host if host.isascii() else host.encode("idna").decode()
    except UnicodeError:
        raise Bad("адрес написан с ошибкой") from None
    if not HOST.fullmatch(host):  # сюда же попадают адреса из цифр
        raise Bad("нужен обычный адрес сайта, например https://site.ru")
    if INNER.search(host):
        raise Bad("это внутренний адрес, слежу только за открытыми сайтами")
    return host


def split(url, path=PATH):
    """(схема, хост, путь) или Bad. Имя пользователя, параметры, фрагмент и необычный порт не проходят."""
    m = URL.fullmatch(url)
    if not m:
        raise Bad("нужен адрес вида https://site.ru без параметров и имени пользователя")
    scheme, host, way = m[1].lower(), host_of(m[2]), m[4] or "/"
    if m[3] and int(m[3]) != {"http": 80, "https": 443}[scheme]:
        raise Bad("слежу только за обычными портами 80 и 443")
    if not way.isascii() or path and not path.fullmatch(way):
        raise Bad("слежу за главной страницей или за /health, /status, /ping")
    return scheme, host, way


def public(address):
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96")):
        return False  # внутри может прятаться внутренний адрес
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


class Inner(Exception):
    pass


def resolve(host, port):
    """Проверенные адреса. Хоть один внутренний: не соединяемся вовсе, имя могли подменить."""
    found = list(dict.fromkeys((i[0], i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    if not found or not all(public(a) for _, a in found):
        raise Inner
    return sorted(found, key=lambda x: x[0] != socket.AF_INET)[:4]


def connect(address, port):
    return socket.create_connection((address, port), TIMEOUT)


def context():
    return ssl.create_default_context()


def hang_up(box):
    try:
        socket.socket.shutdown(box[0], socket.SHUT_RDWR)
    except OSError:
        pass


def request(scheme, host, path, deadline):
    """(код, куда перенаправляет, до какого времени годен сертификат). Соединяется именно с проверенным адресом."""
    port, error = {"http": 80, "https": 443}[scheme], None
    for _, address in resolve(host, port):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        sock = None
        try:
            sock = connect(address, port)
            # Общий срок: сервер, который шлёт по байту, не должен держать нас часами.
            now_open = [sock]
            guard = threading.Timer(left, hang_up, (now_open,))
            guard.daemon = True
            guard.start()
            try:
                expires = 0
                if scheme == "https":
                    now_open[0] = sock = context().wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)
                    sock.do_handshake()
                    expires = ssl.cert_time_to_seconds((sock.getpeercert() or {}).get("notAfter") or "Jan  1 00:00:00 1970 GMT")
                c = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
                c.sock = sock
                c.request("GET", path, headers={"User-Agent": AGENT, "Accept": "*/*", "Connection": "close"})
                r = c.getresponse()  # тело не читаем: важен сам ответ
                return r.status, r.getheader("Location") or "", expires
            finally:
                guard.cancel()
        except ssl.SSLCertVerificationError:
            raise
        except (OSError, http.client.HTTPException) as e:
            error = e
        finally:
            if sock:
                sock.close()
    raise error or TimeoutError()


def follow(scheme, host, path, location):
    """Следующий шаг или None. Идём только по тому же сайту: ответ с переходом на чужой уже доказывает, что сайт жив."""
    if location.startswith("/") and not location.startswith("//"):
        location = f"{scheme}://{host}{location}"
    try:
        there = split(location, path=None)
    except Bad:
        return None
    bare = lambda h: h.removeprefix("www.")
    return there if bare(there[1]) == bare(host) and there != (scheme, host, path) else None


def why_failed(e):
    if isinstance(e, ssl.SSLCertVerificationError):
        return "сертификат истёк" if e.verify_code == 10 else "сертификат не прошёл проверку"
    for kind, text in ((socket.gaierror, "адрес сайта не находится"), (TimeoutError, "нет ответа вовремя"),
                       (ConnectionRefusedError, "сервер отклоняет соединение"), (ssl.SSLError, "сбой защищённого соединения"),
                       (OSError, "соединение обрывается"), (http.client.HTTPException, "непонятный ответ сервера")):
        if isinstance(e, kind):
            return text
    return "сбой проверки"


class Site:
    """Открывается ли сайт по HTTP(S) и до какого времени годен сертификат."""
    name, every = "сайт", 600

    def target(self, text):
        """Канонический адрес или Bad."""
        text = text.strip()
        scheme, host, path = split(text if "://" in text else "https://" + text)
        return f"{scheme}://{host}{path}"

    def host(self, target):
        """Отказ владельца действует на весь сайт, а не на одну страницу."""
        return split(target)[1].removeprefix("www.")

    def show(self, target):
        scheme, host, path = split(target)
        try:
            host = host.encode().decode("idna")
        except UnicodeError:
            pass
        return host + (path if path != "/" else "")

    def probe(self, target):
        deadline, (scheme, host, path), expires = time.monotonic() + TOTAL, split(target), 0
        try:
            for _ in range(HOPS + 1):
                code, location, until = request(scheme, host, path, deadline)
                expires = expires or until
                if code >= 500:
                    return Outcome(False, f"сервер отвечает ошибкой {code}", expires)
                there = follow(scheme, host, path, location) if 300 <= code < 400 and location else None
                if not there:  # 401, 403 и прочее: сайт жив, просто не пускает
                    return Outcome(True, f"ответ {code}", expires)
                scheme, host, path = there
            return Outcome(False, "бесконечные перенаправления", expires)
        except Inner:
            return Outcome(None, "адрес ведёт во внутреннюю сеть", 0)
        except (OSError, http.client.HTTPException) as e:
            return Outcome(False, why_failed(e), 0)


CHECKS = {"site": Site()}


def online(control=CONTROL, need=2):
    """Работает ли интернет у самого Mac: должны открыться два независимых известных сайта."""
    good = 0
    for url in control:
        good += CHECKS["site"].probe(url).ok is True
        if good >= need:
            return True
    return False


# ---------- кандидаты из диалогов ----------

LINK = re.compile(r"https?://[^\s<>\"'`()\[\]{}|\\,;*]+", re.I)
BARE = re.compile(r"(?<![\w@./:-])((?:[a-zа-яё0-9-]+\.)+(?:ru|рф|com|net|org|su|ai|pro|online|site|store|shop|dev))(?![\w@-]|\.\w)", re.I)
COMMON = re.compile(
    r"(?:^|\.)(?:google(?:apis|usercontent)?|gstatic|youtube|apple|icloud|microsoft|office|live|amazon|amazonaws|cloudflare|yandex|"
    r"facebook|instagram|whatsapp|twitter|linkedin|reddit|openai|chatgpt|anthropic|claude|githubusercontent|gitlab|bitbucket|"
    r"npmjs|pypi|python|nodejs|mozilla|stackoverflow|wikipedia|medium|habr|figma|notion|docker|huggingface|stripe|"
    r"paypal|telegram|vk|ok|mail|readthedocs|w3|schema|json-schema|jsdelivr|unpkg|homebrew|brew|sentry|slack|discord|zoom|avito|"
    r"ozon|wildberries|sberbank|tbank|tinkoff|gosuslugi)\.[a-z]{2,6}$|(?:^|\.)(?:github\.com|vercel\.com|netlify\.com|t\.me|x\.com|ya\.ru|goo\.gl|bit\.ly|youtu\.be)$", re.I)
FOREIGN = re.compile(r"^(?:docs?|developers?|support|help|wiki|learn|blog|cdn|static|fonts)\.", re.I)
PASTED = re.compile(r"<pasted|^\s*>|^(?:from|от кого|от|subject|тема|кому)\s*:|forwarded|переслан", re.I | re.M)
COMMANDS = ("bash", "shell", "exec", "local_shell")


def addresses(text, bare=False):
    """Адреса из текста. От страницы остаётся главная: параметры и пути дальше не идут."""
    out = set()
    found = [u.rstrip(".:!?»”") for u in LINK.findall(text) if not u.endswith("…")]  # обрезанный адрес уже не тот
    if bare:
        found += ["https://" + h for h in BARE.findall(LINK.sub(" ", text))]
    for url in found:
        m = re.match(r"(https?://[^/?#]+)([^?#]*)", url, re.I)
        if not m or "@" in m[1]:
            continue
        try:
            scheme, host, path = split(m[1] + (m[2] if PATH.fullmatch(m[2] or "/") else "/"))
        except Bad:
            continue
        if not COMMON.search(host) and not FOREIGN.match(host):
            out.add(f"{scheme}://{host}{path}")
    return out


def mentions(kind, text):
    """(адреса, назвал ли владелец, из команды ли) для одной реплики."""
    if kind == "human":  # длинное и вставленное мог написать не владелец
        return (addresses(text, bare=True), True, False) if len(text) <= 1500 and not PASTED.search(text) else (set(), False, False)
    if kind == "work":  # поиск и чужие страницы не считаем, только команды
        return addresses(text), False, text.partition(":")[0].lower().startswith(COMMANDS)
    return (addresses(text), False, False) if kind == "reply" else (set(), False, False)

"""Одна папка проекта для группы: код сам обходит её, ищет слова и отдаёт очищенные куски. Модель не видит ни путей, ни инструментов."""
import errno
import os
import re
import stat
import subprocess
import time
import unicodedata
from bisect import bisect_right
from collections import Counter, deque
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from zayka import safe
from zayka.api import ZaykaError
from zayka.modules.history.redact import CONTROL, MARK, redact
from zayka.modules.inbox.text import PHONE, hide
from zayka.modules.scout import repo

FILES, BYTES, SIZE, SECONDS, ENTRIES = 5000, 50_000_000, 256 * 1024, 5, 100_000
PIECES, AROUND, TOTAL, PIECE, PER_FILE = 12, 20, 24_000, 4000, 3
BEST = 60       # чистка медленнее поиска, поэтому чистим только самые подходящие файлы
NAMES, NAMES_CHARS = 300, 12_000
QUOTE, QUOTE_LINES = 300, 10

# Открыто только перечисленное, всё новое и незнакомое закрыто само.
DOCS = set("md mdx txt rst adoc html htm".split())
CODE = set("py pyi js jsx mjs cjs ts tsx mts cts vue svelte astro css scss sass less java kt kts swift go rs c h cc cpp hpp "
           "m mm cs php rb pl lua r scala dart ex exs erl hs clj sh bash zsh fish ps1 graphql proto".split())
WHOLE = {"package.json", "pyproject.toml", "readme"}
GUIDES = {"claude.md", "agents.md", "gemini.md"}
JUNK = set("node_modules bower_components venv virtualenv env __pycache__ site-packages dist build target vendor third_party "
           "coverage htmlcov pods deriveddata secret secrets credentials creds keys private dump dumps backup backups "
           "секреты пароли ключи доступы выгрузка выгрузки бэкап бэкапы".split())
INNER = set("env pem key p8 p12 pfx sql csv tsv log json yaml yml toml ini conf bak old orig dump sqlite db".split())  # prod.env.txt
CLOSED = re.compile(r"secrets?|credentials?|creds|passwords?|passwd|tokens?|keys?|(?:api|private|access|secret)[_-]?keys?|"
                    r"service[_-]?account.*|local[_-]settings|парол[ьи]|ключи?|доступы?|секреты?")
CLOSED_DOC = re.compile(r"(?<![^\W_])(?:парол[ьи]|доступы|секреты|passwords?|secrets?|credentials?|creds|dump|backup|"
                        r"выгрузк[аи]|бэкап\w*|logs?|логи?)(?![^\W_])")
ANY = getattr(os, "O_NOFOLLOW_ANY", 0)
DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)


# ---------- папка и файлы ----------

def ident(path):
    try:
        st = os.stat(path)
        return st.st_dev, st.st_ino
    except OSError:
        return None


def above(path):
    """Номера папки и всего, что выше: у одной папки Mac бывает несколько записей пути."""
    return {i for p in (Path(path), *Path(path).parents) if (i := ident(p))}


def check(path):
    """(настоящий путь, номер папки) или понятный отказ."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ZaykaError("Нужен полный путь к папке проекта.")
    try:
        p = Path(os.path.realpath(p))
        st = os.stat(p)
    except (OSError, ValueError):
        raise ZaykaError("Такой папки нет или Mac меня в неё не пускает.") from None
    if not stat.S_ISDIR(st.st_mode):
        raise ZaykaError("Это не папка. Нужна папка проекта.")
    me, home = (st.st_dev, st.st_ino), Path(os.path.realpath(Path.home()))
    if os.path.ismount(p):
        raise ZaykaError("Это целый диск. Выбери папку одного проекта.")
    if me in above(home) or safe.inside(home, p):
        raise ZaykaError("Домашнюю папку и всё, что выше, группе не открою. Выбери папку одного проекта.")
    wide = [home / n for n in ("Documents", "Downloads", "Desktop", "Library", "Library/Mobile Documents/com~apple~CloudDocs")]
    if any(me == ident(w) or safe.same(p) == safe.same(w) for w in wide):
        raise ZaykaError("Эту папку целиком группе не открою, в ней слишком много разного. Выбери папку одного проекта.")
    chain = above(p)
    if any(safe.inside(p, r) or safe.inside(r, p) or me in above(r) or ident(r) in chain for r in safe.roots()):
        raise ZaykaError("В этой папке лежат настройки или входы, группе её открывать нельзя.")
    return str(p), mark(st)


class Gone(ZaykaError):
    """Папку перенесли, удалили или подменили. Прочие ошибки проходят сами, и доступ из-за них не закрываем."""


def mark(st):
    """По чему узнаём ту же папку. Номер диска не годится: после перезагрузки Mac он бывает другим."""
    return f"{st.st_ino}:{int(st.st_birthtime)}"


def opened(base, name, flags=0):
    """Открывает имя внутри папки base. Ссылка в любой части пути: отказ. O_NONBLOCK, чтобы не повиснуть на канале."""
    flags |= os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    if ANY:
        return os.open(name, flags | ANY, dir_fd=base)
    *folders, last = name.split("/")
    here = os.dup(base)
    try:
        for part in folders:
            step = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=here)
            os.close(here)
            here = step
        return os.open(last, flags | os.O_NOFOLLOW, dir_fd=here)
    finally:
        os.close(here)


@contextmanager
def entered(path, root):
    """Открытая папка проекта. Дальше всё идёт от неё, поэтому подмена пути посреди работы ничего не даёт."""
    try:
        if os.lstat(path).st_flags & DATALESS:
            raise ZaykaError("Папка проекта выгружена в iCloud.")
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | (ANY or os.O_NOFOLLOW) | os.O_CLOEXEC)
    except OSError as e:
        if e.errno in (errno.EPERM, errno.EACCES):
            raise ZaykaError("Mac не пускает меня в папку проекта.") from None
        raise Gone("Папки проекта больше нет на прежнем месте.") from None
    try:
        st = os.fstat(fd)
        if mark(st) != root:
            raise Gone("На месте папки проекта теперь другая папка. Её нужно открыть заново.")
        yield fd
    finally:
        os.close(fd)


def nfc(text):
    return unicodedata.normalize("NFC", text)


def open_name(name):
    """Можно ли открывать файл с таким именем."""
    low = nfc(name).casefold()
    stem, _, ext = low.rpartition(".")
    if low.startswith(".") or low in GUIDES or len(name) > 200 or not name.isprintable() or safe.secret_name(name):
        return False
    if low in WHOLE:
        return True
    return (ext in DOCS | CODE and not INNER & set(stem.split(".")[1:]) and not CLOSED.fullmatch(stem)
            and not (ext in DOCS and CLOSED_DOC.search(stem)))


def tracked(folder, end):
    """Имена, которые отслеживает git, и их папки. Настройки проекта ничего не запускают: repo.SAFE сильнее .git/config."""
    try:
        git = repo.exe()
        out = subprocess.run([git, "--no-optional-locks", "ls-files", "-z", "--cached"], cwd=folder, env=repo.environ(repo.SAFE),
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=max(0.1, end - time.monotonic())) if git else None
    except (OSError, subprocess.TimeoutExpired):
        out = None
    if not out or out.returncode:       # закрыться, а не открыть лишнее
        raise ZaykaError("Не смогла узнать у git, какие файлы входят в проект, поэтому ничего не открываю.")
    names = {nfc(n) for n in out.stdout.decode("utf-8", "replace").split("\0") if n}
    return names, {str(p) for n in names for p in Path(n).parents}


def walk(fd, path, end):
    """(открытые файлы, сколько всего файлов). В git считаем только отслеживаемые, мусорные и скрытые папки не обходим."""
    dev, files, total, seen = os.fstat(fd).st_dev, [], 0, 0
    known = tracked(path, end) if any(os.path.lexists(p / ".git") for p in (Path(path), *Path(path).parents)) else None
    total += len(known[0]) if known else 0
    queue = deque([("", known, "")])        # папка, список git, где у него начало
    while queue and len(files) < FILES and seen < ENTRIES and time.monotonic() < end:
        folder, known, base = queue.popleft()
        try:
            here = opened(fd, folder or ".", os.O_DIRECTORY)
        except OSError:
            continue
        try:
            with os.scandir(here) as it:
                items = sorted(islice(it, ENTRIES - seen), key=lambda e: e.name)
            seen += len(items)
            inner = {e.name for e in items}
            if "pyvenv.cfg" in inner:
                continue
            if known is None and ".git" in inner:       # свой git у одной из вложенных папок
                try:
                    known, base = tracked(os.path.join(path, folder), end), folder + "/"
                except ZaykaError:      # её одну и закрываем
                    known, base = (set(), set()), folder + "/"
                total += len(known[0])
            for e in items:
                name = folder + "/" + e.name if folder else e.name
                own = nfc(name[len(base):])
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                skip = st.st_flags & DATALESS or st.st_dev != dev       # заглушку iCloud даже не трогаем: чтение её скачает
                if stat.S_ISDIR(st.st_mode):
                    if not (skip or e.name.startswith(".") or nfc(e.name).casefold() in JUNK or not e.name.isprintable()
                            or known and own not in known[1]):
                        queue.append((name, known, base))
                    continue
                total += known is None
                if (not skip and stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= SIZE and open_name(e.name)
                        and (known is None or own in known[0]) and len(files) < FILES):
                    files.append(name)
        except OSError:
            continue
        finally:
            os.close(here)
    return files, total


# ---------- чистка ----------

KEY = re.compile(r"\b(?:sk|pk|rk)[-_](?=[\w-]*\d)[\w-]{16,}|\b(?:gh[pousr]_|github_pat_|glpat-|npm_|hf_|ya29\.|AIza|xox[a-z]-|xapp-)"
                 r"(?=[\w.-]*\d)[\w.-]{16,}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\beyJ[\w-]{8,}\.[\w-]{8,}|\b\d{6,12}:[\w-]{30,}")
PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY")
RU = r"(?<![а-яё])(?:парол[а-яё]*|токен[а-яё]*|секрет(?!ар)[а-яё]*|ключ(?:а|у|ом|е|и|ей|ам|ами|ах|ик[а-яё]*)?(?![а-яё])|доступы)"
EN = (r"passw(?:or)?d|passphrase|pwd|secret|token|credential|authorization|cookie|(?:api|access|private)[_ -]?key|"
      r"(?<![a-z])key(?=\s*[:=])")
RUS, WORD, ENG = re.compile(RU, re.I), re.compile(f"{RU}|{EN}", re.I), re.compile(EN, re.I)
MIXED = r"(?<!\w)(?=[\w!@#$%^&*]*\d)(?=[\w!@#$%^&*]*[^\W\d])[\w!@#$%^&*]"
LITERAL = re.compile(r"([\"'`])(?:(?!\1).){3,300}?\1|#|//|/\*|^\s*\*|<!--|" + MIXED + "{6,}")     # значение или пояснение словами
LOGIN = re.compile(r"(?i)(?<!\w)(?:логин|login|вход|доступ|admin|админ\w*|root|user(?:name)?)(?!\w).{0,200}?" + MIXED + "{6,}")
PAIR = re.compile(r"^\W*\S{1,40}\s*[:=/|—–-]\s*\S+\s*$|(?<!\w)(?=\S*\d)\S{4,}")
MAIL = re.compile(r"[\w.+-]{1,64}@(?:[\w-]{1,63}\.){1,5}[^\W\d_]{2,20}")
HOME = re.compile(r"(?:/(?:Users|home|Volumes|private)/|(?<!\w)~/|[A-Za-z]:\\Users\\)[^\s\"'`<>()]*")
PLAIN = re.compile(r"(?i)((?:в|ис|под|от|за|пере)клю)(ч)|(\bклю)(ч)(?=ев)")     # «подключение: …» не ключ


def read(fd, name):
    """Текст открытого файла или None: не тот вид, подменили, двоичный или с явным ключом."""
    try:
        f = opened(fd, name)
    except OSError:
        return None
    try:
        st = os.fstat(f)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > SIZE or st.st_flags & DATALESS
                or st.st_dev != os.fstat(fd).st_dev):
            return None
        with os.fdopen(os.dup(f), "rb") as src:
            raw = src.read(SIZE + 1)
        if len(raw) > SIZE or b"\0" in raw:
            return None
        text = CONTROL.sub("", nfc(raw.decode("utf-8")))
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(f)
    if PEM.search(text):
        return None
    text = re.sub(r"(?m)\S{1000,}|^.{5001,}$", MARK, text)     # сжатый код и вшитые картинки; на них же вязнут шаблоны
    return None if KEY.search(text) else text


def clean(text, doc):
    """Убирает строки с паролями и ключами, прячет почту, телефоны и домашние пути. Необычный пароль в обычной фразе пройдёт."""
    out, section, table, after = [], False, False, 0
    for line in text.split("\n"):
        s, word = line.strip(), WORD.search(line)
        if doc and s.startswith("#"):       # заголовок виден, под ним прячем всё похожее на значение
            section, table, after = bool(word), False, 0
            bad = word and re.search(r"[\d:=]", s)
        elif table and s.startswith("|"):
            bad = True
        elif after and (s or after == 2):       # «Пароль:», а само значение ниже
            bad, after = bool(s), (after if not s else 1 if doc else 0)
        else:
            table = after = 0
            bad = word if doc else RUS.search(line) or ENG.search(line) and LITERAL.search(line)
            bad = bad or doc and (LOGIN.search(line) or section and PAIR.search(line))
            if word:
                table = doc and s.startswith("|")
                after = 2 if re.search(r"[:=]\W*$" if doc else r"=\s*[(\\]?$", s) else 0
        if not bad:
            out.append(line)
        elif not out or out[-1] != MARK:
            out.append(MARK)
    text = PLAIN.sub(lambda m: (m[1] or m[3]) + "\ue000" + (m[2] or m[4]), "\n".join(out))
    text = redact(hide(text) if doc else text).replace("\ue000", "")
    return PHONE.sub("[номер]", MAIL.sub("[почта]", HOME.sub("[путь]", text)))


# ---------- список ----------

def kind(name):
    base = name.rpartition("/")[2]
    return base if base.casefold() in WHOLE else base.rpartition(".")[2].casefold()


def is_doc(name):
    return kind(name) in DOCS or kind(name).casefold() == "readme"


def summary(path, root):
    """Числа для карточки. Файл с явным ключом внутри считается закрытым, поэтому тексты здесь читаются."""
    end = time.monotonic() + SECONDS
    with entered(path, root) as fd:
        files, total = walk(fd, path, end)
        good = [n for n in files if time.monotonic() > end or read(fd, n) is not None]
    return {"open": len(good), "closed": max(0, total - len(good)), "kinds": [k for k, _ in Counter(map(kind, good)).most_common(8)]}


def fits(names):
    return len(names) <= NAMES and sum(len(n) + 1 for n in names) <= NAMES_CHARS


def names(path, root):
    """Имена открытых файлов, а если их много, папки с числом файлов: чем больше папок, тем крупнее."""
    with entered(path, root) as fd:
        files = sorted(walk(fd, path, time.monotonic() + SECONDS)[0])
    if fits(files):
        return files
    for depth in range(max(n.count("/") for n in files), 0, -1):
        found = Counter("/".join(n.split("/")[:-1][:depth]) for n in files)
        out = [f"{d or '.'}/ ({n})" for d, n in sorted(found.items())]
        if fits(out):
            return out
    out = [f"{d or '.'}/ ({n})" for d, n in Counter(n.rpartition("/")[0].split("/")[0] for n in files).most_common(NAMES)]
    while not fits(out):
        out.pop()
    return out


# ---------- поиск ----------

END = re.compile(r"(?:(?:ир)?ова(?:ть|н[а-я]*)|ени(?:е|я|ю|ем|ям|ях|ями)|иями|ями|ами|иях|иям|ием|ией|ого|его|ому|ему|ыми|ими|"
                 r"[аеиуя]ть(?:ся)?|ов|ев|ей|ой|ом|ем|ам|ям|ах|ях|ую|юю|ая|яя|ое|ее|ые|ие|ый|ий|ых|их|ым|им|ия|ию|ии|ью|[аеиоуыэюяйь])$")


def low(text):
    return text.lower().replace("ё", "е")


def part(word):
    """(что точно должно быть в тексте, шаблон) для одного слова. Всё от модели идёт буквально."""
    if re.fullmatch(r"[а-я]+", word):
        stem = END.sub("", word)
        stem = stem if len(stem) >= 3 else word
        tail = "[а-я]*" if len(stem) > 4 else f"(?:{END.pattern[:-1]})?"       # короткой основе только настоящие окончания
        need, rx = stem, stem
        if len(stem) > 4 and (m := re.fullmatch(r"(.+[^аеиоуыэюя])[ое]?к", stem)):      # ошибка, ошибок
            need, rx = m[1], m[1] + "[ое]?к"
        return need, rf"(?<![а-яa-z])(?:{rx}{tail}|{word})(?![а-я])"
    if word.isdigit():
        return word, rf"(?<!\d){word}(?!\d)"
    if len(word) <= 3:
        return word, rf"(?<![^\W\d_]){re.escape(word)}(?![^\W\d_])"
    word = word[:-1] if re.fullmatch(r"[a-z]{4,}s", word) else word
    return word, re.escape(word)


def terms(words):
    """Слова для поиска: до восьми разных, фраза ищется подряд."""
    out = {}
    for w in words if isinstance(words, (list, tuple)) else ():
        parts = [part(p) for p in low(nfc(w))[:80].split()] if isinstance(w, str) else []
        if parts and len(re.sub(r"\W", "", w)) > 1 and len(out) < 8:
            out.setdefault(r"\s+".join(p[1] for p in parts), max((p[0] for p in parts), key=len))
    return [(need, re.compile(rx)) for rx, need in out.items()]


def rank(name):
    """Документация, потом код, потом его проверки; ближе к корню раньше."""
    dirs = low(name).split("/")
    first = dirs[-1].startswith("readme") or is_doc(name) and (len(dirs) == 1 or "docs" in dirs[:-1])
    test = re.search(r"(?:^|/)(?:tests?|__tests__|benchmark)/|(?:^|/)test_|[._]test\.|\.spec\.", low(name))
    return 0 if first else 1 if is_doc(name) else 3 if test else 2


def cut(lines, at, spot):
    """Кусок вокруг строки at: по AROUND строк в обе стороны, пока влезает."""
    if len(lines[at]) > PIECE:
        start = max(0, spot - PIECE // 2)
        return lines[at][start:start + PIECE], at, at
    a = b = at
    size = len(lines[at])
    grew = True
    while grew:
        grew = False
        for new in (a - 1, b + 1):
            if 0 <= new < len(lines) and abs(new - at) <= AROUND and size + len(lines[new]) + 1 <= PIECE:
                size, a, b, grew = size + len(lines[new]) + 1, min(a, new), max(b, new), True
    return "\n".join(lines[a:b + 1]), a, b


def pieces(text, found, wanted):
    """До трёх лучших мест файла: [(какие слова рядом, сколько совпадений, кусок)]."""
    lines, plain = text.split("\n"), low(text)
    starts = [0] + [m.end() for m in re.finditer("\n", plain)]
    at, spots, count = {}, {}, 0
    for i, (need, rx) in enumerate(found):
        for m in islice(rx.finditer(plain), 200) if need in plain else ():
            n = bisect_right(starts, m.start()) - 1
            at.setdefault(n, set()).add(i)
            spots.setdefault(n, m.start() - starts[n])
            count += 1
    near = {n: set().union(*(at.get(k, ()) for k in range(n - AROUND, n + AROUND + 1))) for n in at}
    out, taken = [], []
    for n in sorted(at, key=lambda n: (-len(near[n]), -len(at[n]), n)):
        if len(out) == PER_FILE:
            break
        if all(n < a or n > b for a, b in taken):
            body, a, b = cut(lines, n, spots[n])
            if any(a <= y and b >= x for x, y in taken):        # соседи не повторяются
                a = max([a, *(y + 1 for x, y in taken if y < n)])
                b = min([b, *(x - 1 for x, y in taken if x > n)])
                body = "\n".join(lines[a:b + 1])
            taken.append((a, b))
            out.append(({i for k in range(a, b + 1) for i in at.get(k, ())}, count, body))
    if not out and wanted and text.strip():
        out.append((set(), 0, cut(lines, 0, 0)[0]))
    return out


def look(path, root, words, files):
    """Куски файлов, где нашлись слова, лучшие впереди. Файл по имени отдаёт, только если имя точно есть в обходе."""
    end = time.monotonic() + SECONDS
    found = terms(words)
    asked = {nfc(f) for f in (files if isinstance(files, (list, tuple)) else ())[:5] if isinstance(f, str)}
    if not found and not asked:
        return []
    with entered(path, root) as fd:
        order = []
        for name in walk(fd, path, end)[0]:
            title = low(nfc(name))
            order.append((nfc(name) not in asked, -len(hits := {i for i, (_, rx) in enumerate(found) if rx.search(title)}),
                          rank(name), name.count("/"), name, hits))
        ready, size = [], 0
        for other, _, place, deep, name, hits in sorted(order, key=lambda o: o[:5]):
            if time.monotonic() > end or size > BYTES:
                break
            if (text := read(fd, name)) is None:
                continue
            size += len(text)
            raw = low(text)
            seen = hits | {i for i, (need, rx) in enumerate(found) if need in raw and rx.search(raw)}
            if seen or not other:
                ready.append((other, -len(seen), place, deep, name, hits, text))
    got = []
    for other, _, place, deep, name, hits, text in sorted(ready, key=lambda r: r[:5])[:BEST]:
        if time.monotonic() > end:
            break
        # Куски ищем уже в очищенном: иначе по ответу «нашлось» можно было бы угадать спрятанное.
        for near, count, body in pieces(clean(text, is_doc(name)), found, not other or hits):
            if body.strip():
                got.append(((other, -len(near | hits), place, -len(near), -count, deep, name), body))
    out, total = [], 0
    for key, body in sorted(got, key=lambda g: g[0]):
        if len(out) < PIECES and total + len(body) <= TOTAL:
            out.append({"file": key[-1], "text": body})
            total += len(body)
    return out


# ---------- ответ ----------

SAID = re.compile(rf"(?i)(?:{RU}|{EN})[^\n]{{0,40}}?{MIXED}{{6,}}|://[^\s/:@]{{1,200}}:[^\s/@]{{1,200}}@")
MAC = re.compile(r"/(?:Users|Volumes|private)/\w|/var/folders/|(?<!\w)~/|file://")
BULLET = re.compile(r"(?m)^\s*(?:(?:[-*>#|•+]|\d{1,3}[.):])\s*)+")


def bare(text):
    return re.sub(r"[\W_]+", "", text).casefold()


def leak(answer, pieces):
    """Почему ответ нельзя выпускать, или пусто. Дословное сравниваем без пробелов, знаков и разметки."""
    text = CONTROL.sub("", nfc(answer or ""))
    if KEY.search(text) or PEM.search(text) or SAID.search(text):
        return "в ответе похоже на ключ или пароль"
    if MAC.search(text):
        return "в ответе путь на Mac"
    text = BULLET.sub("", text)
    sources = [bare(BULLET.sub("", nfc(p["text"]))) for p in pieces or ()]
    flat = " ".join(text.split())
    lines = [b for line in text.split("\n") if (b := bare(line))]
    quotes = [bare(flat[i:i + QUOTE + 1]) for i in range(len(flat) - QUOTE)]
    if any(len(q) >= QUOTE // 2 and q in s for s in sources for q in quotes):
        return "в ответе слишком длинный дословный кусок проекта"
    runs = ("".join(lines[i:i + QUOTE_LINES]) for i in range(len(lines) - QUOTE_LINES + 1))
    if any(r in s for r in runs for s in sources):
        return "в ответе слишком много строк проекта подряд"
    return ""

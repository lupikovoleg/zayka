"""Папка проекта для группы: граница, чистка, поиск и проверка ответа. Всё на выдуманных файлах, модель не запускается."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from zayka import safe  # noqa: E402
from zayka.api import ZaykaError  # noqa: E402

spec = spec_from_file_location("places_project", ROOT / "zayka/modules/places/project.py")
P = module_from_spec(spec)
spec.loader.exec_module(P)
MARK = "ЧУЖАЯМЕТКА"


class ProjectBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(os.path.realpath(tmp.name))
        self.home = self.top / "home"
        self.dir = self.home / "Projects/shop"
        self.dir.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"HOME": str(self.home)}),
                  mock.patch.object(safe, "roots", lambda: [str(self.home / ".ssh"), str(self.home / "work/zayka-home")])):
            p.start()
            self.addCleanup(p.stop)

    def put(self, name, text="", base=None):
        p = (base or self.dir) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode())
        return p

    def git(self, *args, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run([P.repo.exe() or "git", *args], cwd=cwd or self.dir, check=True, capture_output=True,
                       env={**env, "GIT_CONFIG_GLOBAL": "/dev/null"})

    @property
    def root(self):
        return P.check(self.dir)[1]

    def names(self):
        return P.names(str(self.dir), self.root)

    def look(self, *words, files=()):
        return P.look(str(self.dir), self.root, list(words), list(files))

    def text(self, *words, files=()):
        return "\n".join(p["text"] for p in self.look(*words, files=files))


class CheckTest(ProjectBase):
    def refused(self, path):
        with self.assertRaises(ZaykaError, msg=str(path)):
            P.check(path)

    def test_good_folder(self):
        st = self.dir.stat()
        want = (str(self.dir), P.mark(st))
        self.assertEqual(P.check(str(self.dir)), want)
        self.assertEqual(P.check("~/Projects/shop"), want)
        (self.top / "link").symlink_to(self.dir)
        self.assertEqual(P.check(self.top / "link"), want)

    def test_refused(self):
        for d in ("Documents", "Downloads", "Desktop", "Library", ".ssh/inner", "work/zayka-home/x"):
            (self.home / d).mkdir(parents=True)
        for d in ("Documents", "Downloads", "Desktop", "Library", ".ssh", ".ssh/inner", "work", "work/zayka-home/x", "", "nope"):
            self.refused(self.home / d)
        self.refused(self.put("a.md"))
        for p in (self.top, "/", "shop", "../shop", self.dir / "../..", self.home / "documents", "a\0b"):
            self.refused(p)
        (self.dir / "link").symlink_to(self.home)
        self.refused(self.dir / "link")
        (self.home / "Documents/shop").mkdir()
        P.check(self.home / "Documents/shop")

    def test_other_spelling_of_home(self):
        real = os.path.realpath(os.path.expanduser("~" + __import__("pwd").getpwuid(os.getuid()).pw_name))
        twin = "/System/Volumes/Data" + real
        if not os.path.isdir(twin):
            self.skipTest("нет второй записи пути")
        with mock.patch.dict(os.environ, {"HOME": real}):
            self.refused(twin)


class BorderTest(ProjectBase):
    def test_links(self):
        out = self.top / "out"
        self.put("secret.md", MARK, out)
        self.put("deep/secret2.md", MARK, out)
        self.put("README.md", "обычный текст")
        (self.dir / "file.md").symlink_to(out / "secret.md")
        (self.dir / "folder").symlink_to(out)
        (self.dir / "sub").mkdir()
        (self.dir / "sub/mid").symlink_to(out / "deep")
        os.link(out / "secret.md", self.dir / "hard.md")
        self.assertEqual(self.names(), ["README.md"])
        bad = ["file.md", "folder/secret.md", "sub/mid/secret2.md", "hard.md", "../../../out/secret.md", str(out / "secret.md"),
               "sub/../README.md", "./README.md", "readme.md"]
        for f in bad:
            self.assertEqual(self.look(MARK, files=[f]), [], f)
        self.assertEqual(self.look(files=["README.md"]), [{"file": "README.md", "text": "обычный текст"}])
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        for flag in (P.ANY, 0):     # даже если обход ошибся, открытие откажет; 0: запасная проверка каждой части
            with mock.patch.object(P, "ANY", flag):
                for f in bad[:4]:
                    self.assertIsNone(P.read(fd, f), f)
                self.assertEqual(P.read(fd, "README.md"), "обычный текст")
                self.assertEqual(self.names(), ["README.md"])

    def test_not_a_file(self):
        os.mkfifo(self.dir / "pipe.md")
        old = os.getcwd()
        os.chdir(self.dir)
        s = socket.socket(socket.AF_UNIX)
        try:
            s.bind("sock.md")
        finally:
            s.close()
            os.chdir(old)
        start = time.monotonic()
        self.assertEqual((self.names(), self.look(MARK, files=["pipe.md"])), ([], []))
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertIsNone(P.read(fd, "pipe.md"))
        self.assertLess(time.monotonic() - start, 15)

    def test_folder_swapped(self):
        self.put("a.md", "привет")
        root = self.root
        self.dir.rename(self.top / "moved")
        for call in (lambda: P.names(str(self.dir), root), lambda: P.summary(str(self.dir), root),
                     lambda: P.look(str(self.dir), root, ["привет"], [])):
            self.assertRaises(ZaykaError, call)
        self.put("a.md", MARK)
        self.assertRaises(ZaykaError, P.look, str(self.dir), root, [MARK], [])
        self.put("x.md").unlink()
        os.rename(self.dir, self.top / "other")
        self.dir.symlink_to(self.top / "moved")     # та же папка, но по ссылке
        self.assertRaises(ZaykaError, P.names, str(self.dir), root)

    def test_swapped_while_working(self):
        """Папку подменили между обходом и чтением: читаем прежнюю, по уже открытому номеру."""
        self.put("sub/a.md", "привет")
        self.put("sub/a.md", "привет " + MARK, self.top / "evil")
        walk = P.walk

        def swap(*a):
            got = walk(*a)
            self.dir.rename(self.top / "moved")
            self.dir.symlink_to(self.top / "evil")
            return got
        root = self.root
        with mock.patch.object(P, "walk", swap):
            self.assertEqual([p["text"] for p in P.look(str(self.dir), root, ["привет"], [])], ["привет"])

    def test_icloud_stub(self):
        self.put("a.md", "привет")
        fake = mock.Mock(st_flags=P.DATALESS, st_dev=self.dir.stat().st_dev, st_mode=0o100644, st_nlink=1, st_size=5)
        entry = mock.Mock(stat=lambda follow_symlinks: fake)
        entry.name = "a.md"
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with mock.patch.object(P.os, "scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            self.assertEqual(P.walk(fd, str(self.dir), time.monotonic() + 5), ([], 1))
            fake.st_flags = 0
            self.assertEqual(P.walk(fd, str(self.dir), time.monotonic() + 5), (["a.md"], 1))


class KindsTest(ProjectBase):
    def test_open_and_closed(self):
        good = ["README", "README.md", "docs/a.txt", "src/app.py", "src/keyboard.ts", "package.json", "pyproject.toml", "src/token_refresh.py"]
        bad = [".env", ".env.example", ".envrc", "prod.env", "prod.env.md", "id_rsa", "key.p8", "server.pem", "secrets.py", "credentials.ts",
               "service-account.json", "dump.sql", "clients.csv", "app.log", "x.zip", "config.yaml", "settings.ini", "Dockerfile",
               "CLAUDE.md", "docs/AGENTS.md", ".github/a.md", "node_modules/a/README.md", "secrets/a.md", "пароли.txt", "app.py.bak",
               "docs/наши пароли.md", "bad\nname.md", "table.xlsx"]
        for n in good + bad:
            self.put(n, "привет")
        self.put("big.md", "а" * P.SIZE)
        self.put("myenv/pyvenv.cfg")
        self.put("myenv/lib.py", "привет")
        self.assertEqual(self.names(), sorted(good))
        self.put("bin.md", b"a\0b")
        self.put("cp.md", "привет".encode("cp1251"))
        self.put("leaky.md", "привет\nAKI\x41ABCDEFGHIJKLMNOP\n")
        self.put("leaky.py", "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n")
        got = P.summary(str(self.dir), self.root)
        self.assertEqual(got["open"], len(good))
        self.assertGreaterEqual(got["closed"], 25)
        self.assertEqual(set(got["kinds"]), {"README", "md", "txt", "py", "ts", "package.json", "pyproject.toml"})
        self.assertEqual({p["file"] for p in self.look("привет")}, set(good))
        self.assertEqual(self.look(files=["leaky.md"]), [])

    def test_names_shrink(self):
        for i in range(310):
            self.put(f"a/b{i % 4}/f{i}.md")
        self.put("top.md")
        self.assertEqual(self.names(), ["./ (1)", "a/b0/ (78)", "a/b1/ (78)", "a/b2/ (77)", "a/b3/ (77)"])
        with mock.patch.object(P, "NAMES", 3):
            self.assertEqual(self.names(), ["./ (1)", "a/ (310)"])
        with mock.patch.object(P, "NAMES_CHARS", 9):
            self.assertEqual(self.names(), ["a/ (310)"])


@unittest.skipUnless(P.repo.exe(), "нужен git")
class GitTest(ProjectBase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q")

    def test_only_tracked(self):
        for n in ("README.md", "src/и\u0306од.md", "src/new.md", "notes/x.md"):
            self.put(n, "привет")
        self.put(".env", "A=1")
        self.git("add", "README.md", "src/и\u0306од.md")
        self.git("add", "-f", ".env")
        self.assertEqual(self.names(), ["README.md", "src/и\u0306од.md"])
        self.assertEqual(P.summary(str(self.dir), self.root), {"open": 2, "closed": 1, "kinds": ["md"]})
        self.assertEqual(self.look("привет", files=["src/new.md"])[0]["file"], "README.md")
        sub = P.check(self.dir / "src")      # подпапка проекта подчиняется тому же git
        self.assertEqual(P.names(*sub), ["и\u0306од.md"])

    def test_evil_config(self):
        self.put("README.md", "привет")
        self.git("add", ".")
        flag = self.top / "ran"
        evil = self.put("evil.sh", f"#!/bin/sh\ntouch '{flag}'\n", self.top)
        evil.chmod(0o755)
        for k in ("core.fsmonitor", "core.sshCommand", "core.pager", "core.editor", "filter.x.clean", "alias.ls-files",
                  "diff.external", "credential.helper"):
            self.git("config", k, str(evil))
        hook = self.put(".git/hooks/post-index-change", evil.read_text())
        hook.chmod(0o755)
        self.put(".gitattributes", "* filter=x\n")
        os.utime(self.dir / "README.md", (1, 1))
        self.assertEqual(self.names(), ["README.md"])
        P.summary(str(self.dir), self.root)
        self.look("привет")
        self.assertFalse(flag.exists())
        self.git("status")      # проба честная: обычный git программу запустил бы
        self.assertTrue(flag.exists())

    def test_git_failed(self):
        self.put("README.md", "привет")
        with mock.patch.object(P.repo, "exe", lambda: None):
            self.assertRaises(ZaykaError, self.names)
        self.put(".git/HEAD", "мусор")
        self.assertRaises(ZaykaError, self.names)

    def test_nested_repo(self):
        box = self.home / "box"
        self.put("one/a.md", "привет", box)
        self.put("one/b.md", "привет", box)
        self.put("bad/.git/x", "", box)
        self.put("bad/c.md", "привет", box)
        self.put("plain.md", "привет", box)
        self.git("init", "-q", cwd=box / "one")
        self.git("add", "a.md", cwd=box / "one")
        self.assertEqual(P.names(*P.check(box)), ["one/a.md", "plain.md"])


class CleanTest(ProjectBase):
    def test_docs(self):
        self.put("README.md", """# Магазин
Пароль от админки: Zaya2026
токен лежит у Пети
Подключение: через Zoom. Ключевые сценарии ниже.
почта petya@example.com, телефон +7 912 345-67-89, папка /Us\x65rs/petya/shop и ~/shop
вход admin / Zorro2027
адрес postgres:/\x2fuser:qwerty99@db/shop
Пароли:

петя коровамоя

После пустой строки снова обычный текст.
| Имя | Пароль |
|---|---|
| петя | синийслон |

## Как сбросить пароль
Нажми кнопку в профиле.
admin — красныйкит
## Оплата
Оплата картой.
""")
        text = self.text(files=["README.md"])
        for bad in ("Zaya2026", "Пети", "petya", "912", "Zorro2027", "qwerty99", "коровамоя", "синийслон", "красныйкит", "/Users", "~/"):
            self.assertNotIn(bad, text)
        for good in ("# Магазин", "Подключение: через Zoom. Ключевые сценарии ниже.", "[почта]", "[номер]", "[путь]", "снова обычный текст",
                     "Как сбросить пароль", "Нажми кнопку", "Оплата картой"):
            self.assertIn(good, text)

    def test_code(self):
        self.put("app.py", """def login(password: str, max_tokens):
    if not password:
        return check(password)
DB_PASSWORD = "Zaya2026"
API_KEY = (
    "корова"
)
# password is slon
# пароль у Пети
x = {"token": "abcabc"}
for key in keys:
    pass
""")
        text = self.text(files=["app.py"])
        for bad in ("Zaya2026", "корова", "slon", "Пети", "abcabc"):
            self.assertNotIn(bad, text)
        for good in ("def login(", "if not password:", "return check(password)", "for key in keys:"):
            self.assertIn(good, text)

    def test_search_is_not_an_oracle(self):
        self.put("README.md", "пароль: Zaya2026\nобычная строка")
        self.assertEqual(self.look("Zaya2026"), [])
        self.assertEqual(self.look("zaya"), [])

    def test_hidden_signs(self):
        self.put("a.md", "па\u200bроль: Zaya2026\nконец")
        self.assertNotIn("Zaya", self.text("конец"))

    def test_slow_text(self):
        for i, junk in enumerate(("eyJaaaaaaaa-", "a", "код ", "password ", "x@", "://a:", "sk-", "admin ", "| пароль ")):
            self.put(f"f{i}.md", "привет\n" + junk * (200_000 // len(junk.encode())))
        start = time.monotonic()
        with mock.patch.object(P, "SECONDS", 60):
            self.look("привет")
        self.assertLess(time.monotonic() - start, 30)


class LookTest(ProjectBase):
    def test_russian_endings(self):
        self.put("README.md", "Оформление возврата занимает три дня.\nОшибка при оплате.\nНаши тарифы. Ёлка.")
        for w in ("возвраты", "ВОЗВРАТ", "ошибок", "оплата", "оплатить", "тарифов", "елки", "оформить", "возврата занимает"):
            self.assertTrue(self.look(w), w)
        for w in ("возвышение", "тар", "арифы", ".*", "[а-я]+", "", " ", "и"):
            self.assertEqual(self.look(w), [], w)
        self.assertEqual(self.look(None, 5), [])
        self.assertEqual(P.look(str(self.dir), self.root, None, None), [])

    def test_ranking(self):
        self.put("src/one.py", "timeout\n")
        self.put("src/two.py", "timeout\ngateway\n")
        self.put("README.md", "timeout\n")
        self.put("src/refund.py", "def run(): pass\n")
        self.put("src/nginx.py", "code = 1502\n")
        self.assertEqual([p["file"] for p in self.look("timeout", "gateway", "502")], ["src/two.py", "README.md", "src/one.py"])
        self.assertEqual([p["file"] for p in self.look("refund")], ["src/refund.py"])
        self.assertEqual(self.look("timeout", "gateway", files=["src/one.py"])[0]["file"], "src/one.py")

    def test_limits(self):
        body = "\n".join(f"строка {i}" + (" кит" if i in (100, 400, 700, 900) else "") for i in range(1000))
        for i in range(8):
            self.put(f"d{i}.md", body)
        got = self.look("кит")
        self.assertEqual(len(got), P.PIECES)
        self.assertEqual(got[0]["text"].split("\n")[0], "строка 80")
        self.assertEqual(len(got[0]["text"].split("\n")), 41)
        self.put("long.md", "слон " + "б" * 900 + (" в" * 1900) + " кит")
        self.assertTrue(all(len(p["text"]) <= P.PIECE for p in self.look("кит", "слон")))
        for i in range(8):
            self.put(f"d{i}.md", "\n".join(["кит " + "в " * 95] * 300))
        self.assertLessEqual(sum(len(p["text"]) for p in self.look("кит")), P.TOTAL)
        words = [f"нет{i}х" for i in range(8)]
        self.assertEqual(self.look(*words, "кит"), [])
        self.assertEqual(self.look(files=[f"n{i}" for i in range(5)] + ["d0.md"]), [])
        with mock.patch.object(P, "FILES", 3):
            self.assertEqual(len(self.names()), 3)
        with mock.patch.object(P, "BYTES", 0):
            self.assertEqual({p["file"] for p in self.look("кит")}, {"d0.md"})
        with mock.patch.object(P, "SECONDS", 0):
            self.assertEqual(self.look("кит"), [])


class LeakTest(unittest.TestCase):
    def test_leak(self):
        source = " ".join(f"слово{i} дело" for i in range(80))
        lines = "\n".join(f"- пункт {chr(1072 + i) * 3}" for i in range(12))
        got = [{"file": "a.md", "text": source}, {"file": "b.md", "text": lines}]
        for ok in ("", "Возврат занимает три дня.", source[:290], "\n".join(lines.split("\n")[:9]), "Пароль можно сбросить в профиле.",
                   "Своими словами. " * 40, "Адрес страницы: /users/list"):
            self.assertEqual(P.leak(ok, got), "", ok[:40])
        for bad in (source[:301], "Вот: " + source[20:340].upper(), "> " + source[:330].replace(" ", "\n> "), lines,
                    "\n".join(f"{i}. {s[2:]}" for i, s in enumerate(lines.split("\n"))),
                    "ключ sk\x2dabcdefghij1234567890", "пароль от админки Zaya2026", "па\u200bроль: Zaya2026", "AKI\x41ABCDEFGHIJKLMNOP",
                    "postgres:/\x2fu:slon@db", "лежит в /Us\x65rs/petya/shop", "смотри ~/shop/a", "--\x2d--BEGIN PRIVATE KEY-----"):
            self.assertTrue(P.leak(bad, got), bad[:40])
        self.assertEqual(P.leak("ответ", []), "")


if __name__ == "__main__":
    unittest.main()

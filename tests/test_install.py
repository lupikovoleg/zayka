"""Установка, настройка, служба, обновление. Без сети, launchctl, GitHub и brew поддельные."""
import contextlib
import hashlib
import io
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zayka import config, net, news, registry, store
from zayka.api import NotLoggedIn, ZaykaError
from zayka.install import doctor, main, paths, service, setup, tools, ui, update, voice

ROOT = Path(__file__).resolve().parents[1]
REAL_WEB = update.web
TOKEN = "123456:" + "a" * 35
LAUNCHCTL = """#!/bin/sh
# Поддельный: загруженная служба это файл в папке состояния.
S="$FAKE_STATE"; echo "$*" >> "$S/calls"
case "$1" in
  print) f="$S/$(basename "$2")"; [ -f "$f" ] || exit 113; echo "	pid = 4242" ;;
  bootstrap) touch "$S/$(basename "$3" .plist)" ;;
  bootout) rm -f "$S/$(basename "$2")" ;;
esac
"""


class Base(unittest.TestCase):
    """Свои HOME, ZAYKA_HOME и папка установки. Настоящий launchctl недоступен."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.state, self.prefix = self.dir / "state", self.dir / "prefix"
        for d in ("state", "home", "bin", "prefix/versions"):
            (self.dir / d).mkdir(parents=True)
        self.patch(mock.patch.dict(os.environ, {
            "HOME": str(self.dir / "home"), "ZAYKA_HOME": str(self.dir / "zayka"), "ZAYKA_PREFIX": str(self.prefix),
            "FAKE_STATE": str(self.state)}))
        os.environ.pop("ZAYKA_TURN", None)
        self.patch(mock.patch.object(service, "LAUNCHCTL", self.fake("launchctl", LAUNCHCTL)))
        self.patch(mock.patch.object(update, "web", self.github))
        self.patch(mock.patch.object(service, "healthy", return_value=True))
        self.patch(mock.patch("urllib.request.urlopen", side_effect=AssertionError("сеть в тестах запрещена")))

    def github(self, url, to=None):
        """Как GitHub: список меток и архив, в котором всё лежит в папке с именем версии."""
        if to is None:
            assert url.endswith("/info/refs?service=git-upload-pack"), url
            return (self.state / "tags").read_text()
        assert re.fullmatch(r"https://github\.com/someone/zayka/archive/refs/tags/v[\d.]+\.tar\.gz", url), url
        with tarfile.open(to, "w:gz") as f:
            f.add(self.state / "release", "zayka-x")

    def patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def fake(self, name, text):
        p = self.dir / "bin" / name
        p.write_text(text)
        p.chmod(0o755)
        return str(p)

    def run_main(self, *argv):
        """(код, вывод)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(list(argv))
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
                out.write(str(e))
        return code, out.getvalue()

    def code(self, folder, version, test="self.assertTrue(True)"):
        (folder / "zayka").mkdir(parents=True)
        (folder / "tests").mkdir()
        (folder / "zayka/__init__.py").write_text(f'__version__ = "{version}"\n')
        (folder / "zayka/__main__.py").write_text("print('ok')\n")
        (folder / "tests/test_x.py").write_text(
            f"import os, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        {test}\n")
        return folder

    def ready(self):
        config.save(config.load())
        config.set_secrets(TELEGRAM_BOT_TOKEN=TOKEN, OWNER_ID=7)


class Service(Base):
    def test_install_status_uninstall(self):
        self.ready()
        paths.link(self.code(self.prefix / "versions/0.1.0", "0.1.0"))
        self.assertEqual(self.run_main("service", "install")[0], 0)
        d = plistlib.loads(service.plist().read_bytes())
        self.assertNotEqual(d["Label"], "ru.zayka.bot")
        self.assertEqual(d["ProgramArguments"][-2:], [str(self.prefix / "current/zayka"), "run"])
        self.assertNotIn(TOKEN, service.plist().read_text())
        self.assertEqual((config.home() / "zayka.log").stat().st_mode & 0o777, 0o600)
        self.assertIn("4242", self.run_main("service", "status")[1])
        self.run_main("service", "stop")
        self.assertIsNone(service.state())
        self.assertIn(f"disable {service.domain()}/zayka.agent", (self.state / "calls").read_text())
        self.assertEqual(self.run_main("service", "start")[0], 0)
        self.run_main("service", "uninstall")
        self.assertFalse(service.plist().exists())
        self.assertTrue((config.home() / "secrets.json").exists())

    def test_needs_setup_and_refuses_inside(self):
        self.assertIn("zayka setup", self.run_main("service", "install")[1])
        with mock.patch.dict(os.environ, {"ZAYKA_TURN": "1"}):
            self.assertIn("Из самой Зайки", self.run_main("service", "stop")[1])

    def test_lock_probe_does_not_take_it(self):
        lock = self.dir / "lock"
        self.assertFalse(paths.locked(lock))
        code = f"import fcntl,sys\nf=open({str(lock)!r},'a')\nfcntl.flock(f,fcntl.LOCK_EX)\nprint(1,flush=True)\nsys.stdin.read()"
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdout.readline()
        self.assertTrue(paths.locked(lock))
        p.communicate()
        self.assertFalse(paths.locked(lock))


class Healthy(unittest.TestCase):
    def test_needs_lock_and_stable_pid(self):
        with mock.patch.object(service, "state", return_value=5), mock.patch.object(paths, "locked", return_value=True):
            self.assertTrue(service.healthy(2, .3))
        with mock.patch.object(service, "state", return_value=5), mock.patch.object(paths, "locked", return_value=False):
            self.assertFalse(service.healthy(1, .3))
        with mock.patch.object(service, "state", side_effect=range(1, 99)), mock.patch.object(paths, "locked", return_value=True):
            self.assertFalse(service.healthy(1, .5))


class Setup(Base):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(ui, "need_terminal"))
        self.patch(mock.patch.object(voice, "good", return_value=True))
        self.patch(mock.patch("zayka.voice.tool", return_value="/x"))
        self.brain = self.patch(mock.patch.object(setup.brains, "create")).return_value
        self.brain.check.return_value = "вход есть"
        self.tg = self.patch(mock.patch.object(setup, "Telegram")).return_value
        self.tg.call.side_effect = self.telegram
        self.patch(mock.patch.object(setup.secrets, "randbelow", return_value=42))
        self.updates = [self.message(1, 666, "00000000"), self.message(2, 7, "/start 00000042")]
        self.patch(mock.patch.object(registry, "package"))

    def message(self, n, who, text, kind="private"):
        return {"update_id": n, "message": {"text": text, "chat": {"type": kind}, "from": {"id": who, "first_name": "Т"}}}

    def telegram(self, method, **kw):
        if method == "getMe":
            return {"username": "some_bot"}
        got, self.updates = self.updates, []
        return got

    def answer(self, lines, secret=()):
        lines, hidden = iter(lines), iter(secret)

        def read(prompt=""):
            try:
                return next(lines)
            except StopIteration:
                raise EOFError from None
        self.patch(mock.patch("builtins.input", read))
        self.patch(mock.patch("getpass.getpass", lambda p="": next(hidden)))

    def test_terminal_only(self):
        mock.patch.stopall()
        with mock.patch.object(sys, "stdin", io.StringIO()), self.assertRaises(SystemExit) as e:
            ui.need_terminal()
        self.assertIn("Терминала", str(e.exception))

    def full(self):
        # код мой; Claude; имя, род, язык; plaud да, остальное нет; служба не нужна: кода нет
        self.answer(["да", "1", "Мишка", "2", "1", "да"] + [""] * 10, [TOKEN])
        return self.run_main("setup")

    def test_full_then_repeat(self):
        code, out = self.full()
        self.assertEqual(code, 0, out)
        self.assertNotIn(TOKEN, out)
        self.assertEqual(config.secrets(), {"TELEGRAM_BOT_TOKEN": TOKEN, "OWNER_ID": 7})
        cfg = config.load()
        self.assertEqual((cfg["name"], cfg["gender"], cfg["modules"]["plaud"]["enabled"], cfg["modules"]["inbox"]["enabled"]),
                         ("Мишка", "m", True, False))
        con = store.connect()
        self.assertEqual(store.get(con, "offset"), 3)
        con.close()
        self.answer([""] * 20)  # повторный запуск, везде Enter
        code, out = self.run_main("setup")
        self.assertEqual(code, 0, out)
        self.assertEqual(config.load(), cfg)
        self.assertEqual(config.secrets()["OWNER_ID"], 7)

    def test_interrupted_repeat_keeps_everything(self):
        self.full()
        before = config.load(), config.secrets()
        self.answer(["да"], ["мусор"])
        self.assertNotEqual(self.run_main("setup")[0], 0)
        self.answer([""])
        self.assertEqual(self.run_main("setup")[0], 130)
        self.assertEqual((config.load(), config.secrets()), before)

    def test_stranger_and_group_do_not_become_owner(self):
        self.updates = [self.message(1, 8, "00000042", "group")] + [self.message(n, 666, "1") for n in range(2, 40)]
        self.answer([], [TOKEN])
        self.assertIn("не пришёл", self.run_main("setup", "bot")[1])
        self.assertEqual(config.secrets(), {})

    def test_new_token_of_same_bot_keeps_owner(self):
        self.ready()
        self.answer(["да"], ["123456:" + "b" * 35])
        self.assertEqual(self.run_main("setup", "bot")[0], 0)
        self.assertEqual(config.secrets(), {"TELEGRAM_BOT_TOKEN": "123456:" + "b" * 35, "OWNER_ID": 7})

    def test_gateway(self):
        for bad in ("http://example.com", "https://u:p@example.com", "example.com"):
            self.answer(["3", bad], ["t" * 20])
            self.assertNotEqual(self.run_main("setup", "brain")[0], 0)
            self.assertEqual(config.secrets(), {})
        self.answer(["3", "https://example.com/"], ["t" * 20])
        self.assertEqual(self.run_main("setup", "brain")[0], 0)
        self.assertEqual(config.secrets(), {"GATEWAY_URL": "https://example.com", "GATEWAY_TOKEN": "t" * 20})
        self.assertEqual(config.load()["brains"]["claude"]["auth"], "gateway")
        # другой адрес: старый токен туда не уходит
        self.answer(["3", "https://other.example"], [""])
        self.assertNotEqual(self.run_main("setup", "brain")[0], 0)
        self.assertEqual(config.secrets()["GATEWAY_URL"], "https://example.com")

    def test_what_module_saved_itself_survives(self):
        def module_setup():
            cfg = config.load()
            cfg["modules"].setdefault("plaud", {})["own"] = [1]
            config.save(cfg)
        registry.package.return_value.create.return_value.setup.side_effect = module_setup
        self.answer(["да"] + [""] * 10)
        self.assertEqual(self.run_main("setup", "modules")[0], 0)
        self.assertEqual(config.load()["modules"]["plaud"], {"own": [1], "enabled": True})
        self.assertFalse(config.load()["modules"]["scout"]["enabled"])

    def test_failed_module_stays_off(self):
        registry.package.return_value.create.return_value.setup.side_effect = SystemExit("нет программы")
        self.answer(["да"] + [""] * 10)
        self.assertEqual(self.run_main("setup", "modules")[0], 0)
        self.assertIsNot(config.load()["modules"]["plaud"].get("enabled"), True)

    def test_service_returns_after_interrupt(self):
        self.ready()
        paths.link(self.code(self.prefix / "versions/0.1.0", "0.1.0"))
        service.install()
        self.updates = [self.message(5, 9, "00000042")]
        self.answer(["да", "да"], ["999999:" + "c" * 35])  # новый бот, а на выборе ИИ ввод оборвался
        self.assertEqual(self.run_main("setup")[0], 130)
        self.assertEqual(service.state(), 4242)
        self.assertEqual(config.secrets()["OWNER_ID"], 9)


class Voice(Base):
    def test_download_checks_hash(self):
        import hashlib
        body = b"model" * 10
        for digest, ok in ((hashlib.sha256(body).hexdigest(), True), ("0" * 64, False)):
            with mock.patch.dict(voice.MODELS, {"m.bin": ("https://x", len(body), digest)}), \
                    mock.patch.object(net, "pull", lambda url, to, most, show: to.write_bytes(body)), \
                    contextlib.redirect_stdout(io.StringIO()):
                if ok:
                    voice.download("m.bin")
                    self.assertTrue(voice.good(config.home() / "models/m.bin", "m.bin"))
                    (config.home() / "models/m.bin").unlink()
                else:
                    self.assertRaises(SystemExit, voice.download, "m.bin")
                self.assertEqual(list((config.home() / "models").iterdir()), [])

    def test_curl_goes_on_after_a_break(self):
        """curl обрывается на середине, потом говорит, что докачать нельзя, потом отдаёт всё."""
        self.patch(mock.patch.object(net, "PAUSE", 0))
        self.patch(mock.patch.object(net, "CURL", self.fake("curl", """#!/bin/bash
n=$(cat "$FAKE_STATE/n" 2>/dev/null || echo 0); echo $((n+1)) > "$FAKE_STATE/n"; echo "$*" >> "$FAKE_STATE/curl"
for i in "$@"; do [ "$p" = -o ] && to=$i; p=$i; done
case $n in 0) printf ab > "$to"; exit 56 ;; 1) [ -s "$to" ] || exit 1; exit 33 ;; 2) [ -e "$to" ] && exit 1; printf abcd > "$to" ;; 3) exit 22 ;; esac
""")))
        self.assertEqual(net.text("https://x"), "abcd")
        self.assertIn("--proto =https", (self.state / "curl").read_text())
        with self.assertRaises(net.Offline) as e:
            net.text("https://x")
        self.assertEqual((e.exception.refused, (self.state / "n").read_text()), (True, "4\n"))       # отказ не повторяем

    def test_ai_installer(self):
        good = '#!/bin/bash\necho "$CODEX_NON_INTERACTIVE$ANTHROPIC_API_KEY" > "$FAKE_STATE/ran"\n'
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), mock.patch.object(net, "text", return_value=good):
            tools.put("codex")
        self.assertEqual((self.state / "ran").read_text(), "1\n")
        for answer, word in (({"return_value": "<html>"}, "недоступен"), ({"side_effect": net.Offline(22)}, "недоступен"), ({"side_effect": net.Offline(6)}, "интернет"),
                             ({"return_value": "#!/bin/sh\nexit 3\n"}, "не установился")):
            with mock.patch.object(net, "text", **answer), self.assertRaisesRegex(ZaykaError, word):
                tools.put("claude")

    def test_brew_only_after_consent(self):
        cfg = config.load()
        with mock.patch("zayka.voice.tool", return_value=None), mock.patch("zayka.voice.native", return_value=False), mock.patch.object(voice, "good", return_value=True), \
                mock.patch.object(ui, "yes", side_effect=[True, False]), mock.patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            voice.setup(cfg)
        run.assert_not_called()
        self.assertIn("brew install ffmpeg whisper-cpp", out.getvalue())
        self.assertFalse(cfg["voice"]["enabled"])


class Doctor(Base):
    def test_no_secrets_and_no_tokens(self):
        self.assertIn("ещё не настроена", self.run_main("doctor")[1])
        self.assertFalse(config.home().exists())
        self.ready()
        with mock.patch.object(doctor, "Telegram") as tg, mock.patch.object(setup.brains, "create") as make:
            tg.return_value.call.side_effect = RuntimeError(TOKEN)
            make.return_value.check.side_effect = NotLoggedIn(f"нет входа {TOKEN}")
            code, out = self.run_main("doctor")
        self.assertEqual(code, 1)
        self.assertIn("нет входа [скрыто]", out)
        self.assertNotIn(TOKEN, out)
        make.return_value.think.assert_not_called()
        make.return_value.run.assert_not_called()


class Update(Base):
    def setUp(self):
        super().setUp()
        self.start()

    def start(self):
        self.ready()
        self.old = self.code(self.prefix / "versions/0.1.0", "0.1.0")
        paths.link(self.old)
        (self.prefix / "source").write_text("https://github.com/someone/zayka.git\n")
        Update.tags(self, "v0.1.0", "v0.2.0", "v9.0.0-beta", "nightly")
        self.code(self.state / "release", "0.2.0")
        con = store.connect()
        with con:
            store.put(con, "k", "старое")
        con.close()
        service.install()

    def tags(self, *names):
        (self.state / "tags").write_text("".join(f"abc\trefs/tags/{t}\n" for t in names))

    def release(self, version, test):
        shutil.rmtree(self.state / "release")
        self.code(self.state / "release", version, test)

    def value(self):
        con = store.connect()
        try:
            return store.get(con, "k")
        finally:
            con.close()

    def test_check_changes_nothing(self):
        out = self.run_main("update", "--check")[1]
        self.assertIn("compare/v0.1.0...v0.2.0", out)
        self.assertEqual(paths.installed(), self.old)

    def test_placeholder_owner_refused(self):
        for owner in ("OWNER", "<ВЛАДЕЛЕЦ>"):
            (self.prefix / "source").write_text(f"https://github.com/{owner}/zayka\n")
            self.assertIn("заглушка", self.run_main("update")[1])
            self.assertIn("заглушка", self.run_main("update", "--auto", "on")[1])
        self.assertEqual(paths.installed(), self.old)

    def test_only_github(self):
        (self.prefix / "source").write_text("https://example.com/a/zayka\n")
        self.assertIn("только с GitHub", self.run_main("update")[1])
        self.assertEqual(paths.installed(), self.old)

    def test_real_answer_of_github(self):
        tags = "003e5ea972ab9f0c refs/tags/v0.1.0\n00419712977ca refs/tags/v0.1.0^{}\n003e03b7e933 refs/tags/v0.10.0\n0000"
        with mock.patch.object(update, "web", REAL_WEB), mock.patch.object(net, "text", side_effect=[tags, net.Offline(6)]):
            self.assertEqual(update.releases("https://github.com/a/b"), ["0.1.0", "0.10.0"])
            self.assertRaises(update.Later, update.releases, "https://github.com/a/b")

    def test_success(self):
        code, out = self.run_main("update")
        self.assertEqual(code, 0, out)
        self.assertEqual(paths.version(paths.installed()), "0.2.0")
        self.assertTrue(self.old.exists())
        self.assertEqual(service.state(), 4242)
        copy, = (config.home() / "backups").iterdir()
        self.assertEqual((copy / "zayka.db").stat().st_mode & 0o777, 0o600)
        self.assertFalse((copy / "secrets.json").exists())
        self.assertIn("последняя", self.run_main("update")[1])

    def test_rollback_when_service_does_not_start(self):
        service.healthy.side_effect = lambda *a: paths.version(paths.installed()) == "0.1.0"
        code, out = self.run_main("update")
        self.assertEqual(code, 1)
        self.assertIn("Прежняя версия возвращена", out)
        self.assertEqual(paths.installed(), self.old)
        self.assertEqual(service.state(), 4242)
        self.assertEqual(self.value(), "старое")
        # ночью ту же сломанную версию больше не ставим
        with mock.patch.object(update, "fetch") as fetch:
            self.run_main("update", "--scheduled")
        fetch.assert_not_called()

    def test_rollback_restores_database(self):
        calls = []

        def healthy(*a):
            calls.append(paths.version(paths.installed()))
            if calls == ["0.2.0"]:  # новая версия испортила базу и упала
                (config.home() / "zayka.db").write_bytes(b"broken")
            return len(calls) == 3
        service.healthy.side_effect = healthy
        with mock.patch.object(update, "busy", return_value=False):
            con = store.connect()
            with con:
                store.enqueue(con, "text", "t1", "команда")
            con.close()
            self.assertEqual(self.run_main("update")[0], 1)
        self.assertEqual(calls, ["0.2.0", "0.1.0", "0.1.0"])
        self.assertEqual(self.value(), "старое")
        with contextlib.closing(sqlite3.connect(config.home() / "zayka.db")) as con:  # сама не повторится
            self.assertEqual(con.execute("SELECT status FROM inbox").fetchone()[0], "running")

    def test_interrupt_rolls_back(self):
        service.healthy.side_effect = [KeyboardInterrupt, True]
        self.assertEqual(self.run_main("update")[0], 130)
        self.assertEqual((paths.installed(), service.state()), (self.old, 4242))

    def test_failed_tests_and_wrong_version(self):
        for version, body in (("0.2.0", "self.fail()"), ("0.3.0", "pass")):
            self.release(version, body)
            (self.state / "calls").write_text("")
            self.assertEqual(self.run_main("update")[0], 1)
            self.assertEqual(paths.installed(), self.old)
            self.assertNotIn("bootout", (self.state / "calls").read_text())
            self.assertEqual([p.name for p in (self.prefix / "versions").iterdir()], ["0.1.0"])

    def test_steps_are_shown(self):
        """Ход виден снаружи: от кнопки до итога."""
        seen, write = [], update.show
        with mock.patch.object(update, "show", lambda step, *a, **kw: (seen.append(step), write(step, *a, **kw))):
            news.launch("0.2.0")
            self.assertEqual(update.progress()["step"], "start")
            self.assertEqual(self.run_main("update", "--button", "v0.2.0")[0], 0)
        self.assertEqual([s for n, s in enumerate(seen) if not n or seen[n - 1] != s], ["start", "fetch", "test", "switch", "done"])
        self.assertEqual({k: update.progress()[k] for k in ("step", "version")}, {"step": "done", "version": "0.2.0"})

    def test_failure_is_shown(self):
        self.release("0.2.0", "self.fail()")
        self.assertEqual(self.run_main("update")[0], 1)
        got = update.progress()
        self.assertEqual((got["step"], got["version"], got["again"], got["why"]), ("failed", "0.2.0", False, "новая версия не прошла проверку"))
        update.show("start", "0.2.0")
        self.assertEqual(update.progress()["step"], "start")        # процесс ещё поднимается
        update.show("test", "0.2.0", part=0.5)
        self.assertEqual((update.progress()["step"], update.progress()["again"]), ("failed", True))     # процесса уже нет
        with mock.patch.object(paths, "locked", return_value=True):
            self.assertEqual(update.progress()["step"], "test")

    def test_groups_retry_and_helpers(self):
        """Файл без тестов не ошибка, случайный сбой повторяется, доля растёт до единицы."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tests").mkdir()
            put = lambda name, body: (Path(d) / "tests" / name).write_text(body)
            put("test_a.py", "import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\n")
            put("test_help.py", "x = 1\n")
            put("test_once.py", f"import os, unittest\nclass T(unittest.TestCase):\n    def test(self):\n        p = {str(Path(d) / 'was')!r}\n"
                                "        first = not os.path.exists(p); open(p, 'w').close(); self.assertFalse(first)\n")
            parts = []
            update.test(d, parts.append)
            self.assertEqual((len(parts), parts[-1], parts), (3, 1.0, sorted(parts)))
            put("test_bad.py", "import nothing_like_this\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertRaises(update.Failed, update.test, d)
            for name in ("test_a.py", "test_once.py", "test_bad.py"):
                (Path(d) / "tests" / name).unlink()
            self.assertRaises(update.Failed, update.test, d)

    def test_tests_see_no_secrets(self):
        self.release("0.2.0", f"self.assertNotIn('SECRET_X', os.environ); self.assertNotEqual(os.environ['ZAYKA_HOME'], {str(config.home())!r})")
        with mock.patch.dict(os.environ, {"SECRET_X": "1"}):
            code, out = self.run_main("update")
        self.assertEqual(code, 0, out)

    def test_busy(self):
        con = store.connect()
        with con:
            store.enqueue(con, "text", "t1", "команда")
        con.close()
        self.assertIn("Попробуй позже", self.run_main("update")[1])
        self.assertFalse((self.prefix / "failed").exists())

    def said(self):
        with contextlib.closing(store.connect()) as con:
            return con.execute("SELECT text,buttons FROM outbox ORDER BY id").fetchall()

    def test_button_installs_that_version_and_reports(self):
        news.launch("0.2.0")
        d = plistlib.loads(service.plist(service.NOW).read_bytes())
        self.assertEqual((d["ProgramArguments"][-3:], d["RunAtLoad"]), (["update", "--button", "v0.2.0"], True))
        self.assertNotIn("StartCalendarInterval", d)
        code, out = self.run_main("update", "--button", "v0.2.0")
        self.assertEqual(code, 0, out)
        self.assertIn("Готово, теперь версия 0.2.0", self.said()[0][0])
        self.assertFalse(service.plist(service.NOW).exists())
        self.assertEqual(self.run_main("update", "--button")[0], 2)

    def test_button_waits_for_work_and_offers_again(self):
        with contextlib.closing(store.connect()) as con, con:
            store.enqueue(con, "text", "t1", "команда")
        with mock.patch.object(update, "IDLE", 0):
            self.assertEqual(self.run_main("update", "--button", "v0.2.0")[0], 1)
        text, buttons = self.said()[0]
        self.assertIn("не вышло", text)
        self.assertIn("u:go:0.2.0", buttons)
        self.assertEqual(paths.installed(), self.old)

    def test_button_tells_about_failure(self):
        self.release("0.2.0", "self.fail()")
        self.run_main("update", "--button", "v0.2.0")
        self.run_main("update", "--button", "v0.7.0")
        self.assertIn("новая версия не прошла проверку", self.said()[0][0])
        self.assertIsNone(self.said()[0][1])
        self.assertIn("больше нет", self.said()[1][0])

    def news(self, body=None, hour=12):
        """Один проход проверки. body: описание выпуска на GitHub, None: GitHub не ответил."""
        answer = json.dumps([{"tag_name": "v0.2.0", "body": body}])
        with contextlib.closing(store.connect()) as con, mock.patch.object(news, "running", paths.installed), \
                mock.patch.object(news.time, "localtime", lambda *a: mock.Mock(tm_hour=hour)), mock.patch.object(news, "log"), \
                mock.patch.object(net, "text", **({"return_value": answer} if body else {"side_effect": net.Offline(6)})):
            news.step(con, config.load())
            return news.waiting(con)

    def again(self):
        with contextlib.closing(store.connect()) as con, con:
            store.put(con, "news:next", 0)

    def test_news_once_per_version_and_not_at_night(self):
        self.assertEqual((self.news("x", hour=23), self.news("x", hour=3), self.said()), ("", "", []))
        self.assertEqual(self.news("## Новое\r\n- **Календарь** <теперь>\n* [ещё](https://x.y)"), "0.2.0")
        text, buttons = self.said()[0]
        self.assertIn("Вышла новая версия 0.2.0", text)
        self.assertIn("Новое\n• Календарь &lt;теперь&gt;\n• ещё", text)
        self.assertEqual([b[1] for b in json.loads(buttons)], ["u:go:0.2.0", "u:later:0.2.0"])
        self.news("x"), self.again(), self.news("x")
        self.assertEqual(len(self.said()), 1)

    def test_news_without_notes_gives_link(self):
        self.news()
        self.assertIn('<a href="https://github.com/someone/zayka/compare/v0.1.0...v0.2.0">', self.said()[0][0])

    def test_news_is_silent_when_there_is_nothing_to_offer(self):
        (self.prefix / "failed").write_text("0.2.0\n")
        self.news("x"), self.again()
        (self.prefix / "failed").unlink()
        service.plist(service.UPDATER).write_text("")
        self.news("x"), self.again()
        service.plist(service.UPDATER).unlink()
        with mock.patch.object(update, "releases", side_effect=update.Later("связь")):
            self.news("x")
        self.assertEqual(self.said(), [])
        with contextlib.closing(store.connect()) as con:
            self.assertLess(store.get(con, "news:next"), news.time.time() + news.EVERY / 2)
            self.assertIsNone(news.running())       # папка разработки не обновляется

    def test_auto_is_explicit(self):
        self.assertFalse(service.plist(service.UPDATER).exists())
        self.assertIn("с твоими правами", self.run_main("update", "--auto", "on")[1])
        self.assertIn("--scheduled", service.plist(service.UPDATER).read_text())
        self.run_main("update", "--auto", "off")
        self.assertFalse(service.plist(service.UPDATER).exists())
        self.assertIsNone(service.state(service.UPDATER))


class Bridge(Base):
    """Обновление настоящего кода при включённом мосте к Claude Desktop."""

    def real(self, folder, version):
        for name in ("zayka", "skills"):
            shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
        init = folder / "zayka/__init__.py"
        init.write_text(re.sub('"[0-9.]+"', f'"{version}"', init.read_text()))
        (folder / "tests").mkdir()
        (folder / "tests/test_x.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\n")
        return folder

    def test_update_moves_bridge_to_new_version(self):
        (self.dir / "home/Applications/Claude.app").mkdir(parents=True)
        self.ready()
        cfg = config.load()
        cfg["modules"]["desktop"] = {"enabled": True, "folder": str(self.dir / "bridge")}
        config.save(cfg)
        old = self.real(self.prefix / "versions/0.1.0", "0.1.0")
        paths.link(old)
        (self.prefix / "source").write_text("https://github.com/someone/zayka\n")
        (self.state / "tags").write_text("abc\trefs/tags/v9.9.9\n")
        self.real(self.state / "release", "9.9.9")
        subprocess.run([sys.executable, str(old / "zayka"), "setup", "--refresh"], check=True)
        settings, guide = self.dir / "bridge/.claude/settings.json", self.dir / "bridge/CLAUDE.md"
        self.assertRegex(settings.read_text(), "versions/0.1.0|/current")
        code, out = self.run_main("update")
        self.assertEqual(code, 0, out)
        for p in (settings, guide):
            self.assertNotIn("versions/0.1.0", p.read_text())
            self.assertRegex(p.read_text(), "versions/9.9.9|/current")
        con = store.connect()
        self.assertIsNone(con.execute("SELECT 1 FROM outbox WHERE text LIKE '%Мост%'").fetchone())     # закрыт: сообщать не о чем
        with con:
            store.put(con, "desktop_alive", time.time())
        update.bridge()
        self.assertIn("открой заново", con.execute("SELECT text FROM outbox WHERE text LIKE '%Мост%'").fetchone()[0])
        con.close()

    def test_closed_bridge_is_only_a_warning(self):
        m = mock.Mock()
        m.name = "desktop"
        m.doctor.return_value = [(False, "Мост закрыт. Открой его."), (False, "Мост: папка не настроена")]
        with mock.patch.object(registry, "load", return_value=[m]):
            self.assertEqual([ok for ok, _, _ in doctor.modules()], [None, False])

    def test_offers_only_what_can_work(self):
        self.assertFalse(setup.offered("desktop", mock.Mock(available=lambda: False)))
        with mock.patch.object(setup.common, "find", return_value=None):
            self.assertFalse(setup.offered("images", mock.Mock()))


class Script(Base):
    """install.sh целиком, во временную папку."""

    def sh(self, *args, src=ROOT):
        env = {**os.environ, "ZAYKA_BIN": str(self.dir / "userbin"), "PATH": f"{self.dir / 'bin'}:/opt/homebrew/bin:/usr/bin:/bin"}
        return subprocess.run(["/bin/bash", str(Path(src) / "install.sh"), *args], env=env, capture_output=True, text=True)

    @unittest.skipUnless(sys.platform == "darwin", "только macOS")
    def test_install_twice_and_run(self):
        self.fake("git", "#!/bin/sh\necho git@github.com:someone/zayka.git\n")
        src = self.dir / "src"
        shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        for _ in range(2):
            r = self.sh(src=src)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(len(list((self.prefix / "versions").iterdir())), 1)
        self.assertIn("setup", r.stdout)
        self.assertEqual((self.prefix / "source").read_text(), "https://github.com/someone/zayka.git\n")
        r = subprocess.run([str(self.dir / "userbin/zayka"), "help"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertIn("setup", r.stdout, r.stderr)
        self.assertFalse(list((self.prefix / "versions").rglob(".DS_Store")))
        init = src / "zayka/__init__.py"
        init.write_text(re.sub('"[0-9.]+"', '"99.0.0"', init.read_text()))
        self.assertIn("zayka update", self.sh(src=src).stdout)
        self.assertNotEqual(paths.version(paths.installed()), "99.0.0")

    def test_placeholder_owner_refused(self):
        self.fake("git", "#!/bin/sh\necho 'https://github.com/<ВЛАДЕЛЕЦ>/zayka'\n")
        r = self.sh()
        self.assertEqual(r.returncode, 1)
        self.assertIn("заглушка", r.stdout)
        self.assertEqual(list((self.prefix / "versions").iterdir()), [])

    def test_check_installs_nothing(self):
        r = self.sh("--check")
        self.assertIn("Python", r.stdout)
        self.assertEqual(list((self.prefix / "versions").iterdir()), [])

    def test_syntax(self):
        self.assertEqual(subprocess.run(["/bin/bash", "-n", str(ROOT / "install.sh")]).returncode, 0)


class Docs(Base):
    def test_extension_from_readme_works(self):
        """README советует начать с «extension new»: пример оттуда обязан пройти свой же тест."""
        from zayka import extend
        self.assertIn("zayka extension new", (ROOT / "README.md").read_text())
        folder = config.home() / "drafts/hello"
        folder.mkdir(parents=True)
        for name, text in extend.TEMPLATE.items():
            (folder / name).write_text(text.format(name="hello", api=extend.API))
        tests = [f.stem for f in folder.glob("test_*.py")]
        self.assertTrue(tests)
        r = subprocess.run([sys.executable, "-m", "unittest", *tests], cwd=folder, capture_output=True, text=True, timeout=60,
                           env={**os.environ, "PYTHONPATH": str(ROOT), "ZAYKA_HOME": str(config.home())})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_same_repository_everywhere(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        url = plugin["repository"]
        self.assertIn(f"Настрой мне Зайку: {url}\n", (ROOT / "README.md").read_text())
        self.assertIn(f"Set up Zayka for me: {url}\n", (ROOT / "README.en.md").read_text())
        self.assertIn(f"URL='{url}'", (ROOT / "INSTALL.md").read_text())

    def test_manifests(self):
        from zayka import __version__
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
        self.assertEqual((plugin["name"], plugin["version"]), ("zayka", __version__))
        self.assertEqual(market["plugins"][0]["name"], "zayka")


if __name__ == "__main__":
    unittest.main()

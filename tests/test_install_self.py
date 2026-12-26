"""Правка собственного кода. git настоящий, launchctl, кнопка и служба поддельные."""
import importlib
import os
import plistlib
import subprocess
import sys
import unittest
from unittest import mock

from tests import test_install as base
from zayka import config, permissions, store
from zayka.install import paths, service, update
from zayka.modules.scout import repo

own = importlib.import_module("zayka.install.self")


@unittest.skipUnless(repo.exe(), "нужен git")
class Self(base.Base):
    """Стоит 0.1.0, в «репозитории» лежит 0.2.0."""

    def setUp(self):
        super().setUp()
        base.Update.start(self)
        for root in (self.old, self.state / "release"):
            (root / "zayka/core.py").write_text("A = 1\n\n\n\n\nB = 1\n")
        with open(self.state / "release/zayka/core.py", "a") as f:
            f.write("NEW = 1\n")
        self.patch(mock.patch.object(own, "ROOT", self.old))
        self.patch(mock.patch.object(own, "SENT", 1))
        self.patch(mock.patch.object(permissions, "POLL", .01))
        self.seen, self.answer, self.sends = [], "pyes", True
        self.patch(mock.patch.object(own.time, "sleep", self.tick))
        self.src = config.workdir(config.load()) / "zayka-src"

    def tick(self, _):
        """Вместо ядра и владельца: отправить очередь и нажать кнопку."""
        con = store.connect()
        with con:
            for i, text, buttons in con.execute("SELECT id,text,buttons FROM outbox").fetchall():
                if buttons or self.sends:
                    self.seen.append(text)
                    con.execute("DELETE FROM outbox WHERE id=?", (i,))
                if buttons and self.answer:
                    nonce = buttons.split(f"{self.answer}:")[1].split('"')[0]
                    self.assertTrue(permissions.press(con, self.answer, nonce))
        con.close()

    def ok(self, *argv):
        code, out = self.run_main(*argv)
        self.assertEqual(code, 0, out)
        return out

    def edit(self, old="A = 1", new="A = 2", name="core.py"):
        p = self.src / "zayka" / name
        p.write_text(p.read_text().replace(old, new))

    def guard(self):
        """То, что launchd запустил бы отдельным заданием."""
        args = plistlib.loads(service.plist(own.LABEL).read_bytes())["ProgramArguments"]
        self.assertEqual(args[-3:], [str(own.official() / "zayka"), "self", "guard"])
        got = self.run_main("self", "guard")
        (self.state / own.LABEL).unlink()  # задание закончилось
        self.tick(0)
        return got

    def put(self, **kw):
        if not self.src.exists():
            self.ok("self", "start")
        self.edit(**kw)
        self.ok("self", "check")
        self.ok("self", "install", "нужно", "владельцу")
        return self.guard()

    def name(self):
        return paths.installed().name

    def turn(self, source, mixed=0):
        con = store.connect()
        with con:
            i = store.enqueue(con, source, f"{source}{mixed}", "x")
            con.execute("UPDATE inbox SET status='running', turn=?, mixed=? WHERE id=?", (f"t{i}", mixed, i))
        con.close()
        return mock.patch.dict(os.environ, ZAYKA_TURN=f"t{i}")

    def test_edit_ask_install_back(self):
        self.ok("self", "start")
        self.assertEqual(own.git("remote"), "")
        self.assertEqual(own.git("branch", "--show-current"), "local")
        self.edit()
        self.ok("self", "check")
        self.ok("self", "install", "быстрее <отвечать>")
        self.assertEqual(self.name(), "0.1.0")  # до кнопки ничего не меняется
        self.assertIn("ещё ждёт", self.run_main("self", "install", "x")[1])
        self.assertEqual(self.guard()[0], 0)
        self.assertEqual(self.name(), "0.1.0+local.1")
        self.assertEqual((self.old / "zayka/core.py").read_text()[:5], "A = 1")
        self.assertIn("быстрее &lt;отвечать&gt;", self.seen[0])
        self.assertNotIn("zayka/core.py", self.seen[0])
        self.assertIn("~ zayka/core.py", "".join(p.read_text() for p in permissions.folder().rglob("*.txt")))
        self.assertIn("• безопасность", self.seen[0])
        self.assertIn("работает версия 0.1.0+local.1", self.seen[1])
        self.put(old="A = 2", new="A = 3")
        self.assertEqual(self.name(), "0.1.0+local.2")
        self.ok("self", "back")
        self.assertEqual(self.name(), "0.1.0+local.1")
        self.ok("self", "back", "official")
        self.assertEqual(self.name(), "0.1.0")
        self.assertIn("A = 3", (self.src / "zayka/core.py").read_text())

    def test_without_questions(self):
        """Владелец выключил вопросы: правка ставится сама, а рядом с чужим текстом сначала сверка с его просьбой."""
        from zayka.brains import judge
        self.ok("self", "start")
        with self.turn("telegram"):
            config.save({**config.load(), "permissions": {"level": "free"}})
            con = store.connect()
            self.addCleanup(con.close)
            with con:
                store.put(con, "free", True)
            self.edit()
            self.ok("self", "check")
            with con:
                store.mark_seen(con, os.environ["ZAYKA_TURN"])
            with mock.patch.object(judge, "think", return_value="DANGER\nне просил\nПоправлю себя\nONCE"):
                self.assertNotEqual(self.run_main("self", "install", "нужно")[0], 0)
            self.answer = None
            with mock.patch.object(judge, "think", return_value="SAFE\nпросил\nПоправлю себя\nONCE"):
                self.assertIn("Вопроса не будет", self.ok("self", "install", "нужно", "владельцу"))
        with mock.patch.object(update, "busy", return_value=False):
            self.assertEqual(self.guard()[0], 0)
        self.assertEqual(self.name(), "0.1.0+local.1")
        self.assertFalse([s for s in self.seen if "Поставить?" in s])
        self.assertTrue([s for s in self.seen if "работает версия" in s])

    def test_no_or_silence_installs_nothing(self):
        for answer, word in (("pno", "не разрешил"), ("", "ответа не было")):
            self.answer = answer
            with mock.patch.object(permissions, "WAIT", 3500 if answer else .05):
                self.assertIn(word, self.put(old="A" if answer else "B", new="C")[1])
            self.assertEqual([p.name for p in (self.prefix / "versions").iterdir()], ["0.1.0"])

    def test_check_is_required_and_exact(self):
        self.ok("self", "start")
        self.edit()
        self.assertIn("Сначала self check", self.run_main("self", "install", "x")[1])
        self.ok("self", "check")
        self.edit("B = 1", "B = 2")
        self.assertIn("Сначала self check", self.run_main("self", "install", "x")[1])
        self.edit("B = 2", "raise SystemExit(1)")
        self.assertIn("не запускается", self.run_main("self", "check")[1])
        (self.src / "tests/test_x.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test(self): self.fail('почему')\n")
        self.assertIn("почему", self.run_main("self", "check")[1])
        self.assertFalse(own.stamp().exists())

    def test_changed_after_question(self):
        self.ok("self", "start")
        self.edit()
        self.ok("self", "check")
        self.ok("self", "install", "x")
        (self.prefix / "versions/0.1.0+local.1/zayka/core.py").write_text("другое")
        self.assertIn("код изменился", self.guard()[1])
        self.assertEqual(self.name(), "0.1.0")

    def test_broken_version_rolls_back(self):
        service.healthy.side_effect = lambda *a: "local" not in self.name()
        self.assertEqual(self.put()[0], 1)
        self.assertEqual((self.name(), service.state()), ("0.1.0", 4242))
        self.assertIn("Прежняя версия возвращена", self.seen[-1])
        service.healthy.side_effect = None
        self.sends = False  # поднялась, но молчит
        self.edit("B = 1", "B = 2")
        self.ok("self", "check")
        self.ok("self", "install", "x")
        self.assertIn("не смогла отправить", self.guard()[1])
        self.assertEqual(self.name(), "0.1.0")

    def test_who_may(self):
        for source, mixed in (("scout", 0), ("plaud-part", 0), ("telegram", 1)):
            with self.turn(source, mixed):
                for cmd in ("start", "check", "install", "back"):
                    self.assertIn("по прямой просьбе", self.run_main("self", cmd)[1])
        with mock.patch.dict(os.environ, ZAYKA_TURN="нет такого"):
            self.assertIn("по прямой просьбе", self.run_main("self", "start")[1])
        with self.turn("telegram"):
            self.ok("self", "start")
            self.edit()
            self.ok("self", "check")
            self.ok("self", "install", "x")
            self.assertIn("Из самой Зайки", self.run_main("self", "guard")[1])

    def test_waits_for_end_of_turn(self):
        self.ok("self", "start")
        self.edit()
        self.ok("self", "check")
        self.ok("self", "install", "x")
        with mock.patch.object(update, "busy", side_effect=[True, True, False]) as busy:
            self.assertEqual(self.guard()[0], 0)
        self.assertEqual(busy.call_count, 3)

    def test_back_from_chat_asks(self):
        self.put()
        with self.turn("telegram"):
            self.ok("self", "back")
        self.assertEqual(self.name(), "0.1.0+local.1")
        with mock.patch.object(update, "busy", return_value=False):
            self.guard()
        self.assertEqual(self.name(), "0.1.0")
        self.assertIn("Вернуть мою прошлую версию", "".join(self.seen))

    def test_development_folder(self):
        with mock.patch.object(own, "ROOT", self.dir / "dev"):
            self.assertIn("папка разработки", self.run_main("self", "start")[1])

    def test_edited_version_hands_over_to_official(self):
        self.put()
        with mock.patch.object(own, "ROOT", paths.installed()), mock.patch.object(os, "execv", side_effect=SystemExit(0)) as run:
            self.run_main("self", "back")
        self.assertEqual(run.call_args[0][1][1:], [str(self.old / "zayka"), "self", "back"])

    def test_update_keeps_edits(self):
        self.put()
        self.ok("update", "--scheduled")
        self.assertEqual(self.name(), "0.1.0+local.1")  # без кнопки ничего
        self.assertEqual(update.progress()["step"], "ask")
        self.assertEqual(self.guard()[0], 0)
        self.assertEqual(self.name(), "0.2.0+local.2")
        text = (paths.installed() / "zayka/core.py").read_text()
        self.assertIn("A = 2", text)
        self.assertIn("NEW = 1", text)
        self.assertTrue((self.prefix / "versions/0.2.0").is_dir())
        self.assertIn("последняя", self.ok("update"))
        with mock.patch.object(own, "ROOT", self.prefix / "versions/0.2.0"):
            self.ok("self", "back", "official")
        self.assertEqual(self.name(), "0.2.0")

    def test_declined_update_is_not_offered_every_night(self):
        self.put()
        self.answer = "pno"
        self.ok("update", "--scheduled")
        self.guard()
        self.assertEqual(self.name(), "0.1.0+local.1")
        with mock.patch.object(update, "fetch") as fetch:
            self.ok("update", "--scheduled")
        fetch.assert_not_called()

    def test_conflict_changes_nothing_and_can_be_resolved(self):
        self.put()
        core = self.state / "release/zayka/core.py"
        core.write_text(core.read_text().replace("A = 1", "A = 9"))
        self.assertEqual(self.run_main("update", "--scheduled")[0], 1)
        self.tick(0)
        self.assertIn("конфликтуют с v0.2.0: zayka/core.py", self.seen[-1])
        self.assertEqual((self.name(), own.git("status", "--porcelain")), ("0.1.0+local.1", ""))
        with self.assertRaises(update.Failed):
            own.git("merge", "v0.2.0")
        self.assertIn("слияние не закончено", self.run_main("self", "check")[1])
        core = self.src / "zayka/core.py"
        core.write_text("A = 10\n\n\n\n\nB = 1\nNEW = 1\n")
        own.git("add", "-A")
        self.ok("self", "check")
        self.ok("self", "install", "конфликт разобран")
        self.guard()
        self.assertEqual(self.name(), "0.2.0+local.2")

    def test_wrapper_uses_official_code(self):
        """Правленая версия совсем не запускается, а self всё равно работает."""
        for n in ("0.1.0", "0.1.0+local.1"):
            root = self.prefix / "versions" / n
            root.mkdir(exist_ok=True)
            (root / "zayka").mkdir(exist_ok=True)
            (root / "zayka/__main__.py").write_text(f"print({n!r})")
        paths.link(self.prefix / "versions/0.1.0+local.1")
        (self.prefix / "python").write_text(sys.executable)
        text = (base.ROOT / "install.sh").read_text().split('bin/zayka.tmp" <<EOF\n')[1].split("\nEOF")[0]
        run = self.dir / "bin/run"
        made = subprocess.run(["/bin/bash", "-c", f"PREFIX={self.prefix}\ncat <<EOF\n{text}\nEOF"], capture_output=True, text=True)
        run.write_text(made.stdout)
        run.chmod(0o755)
        for args, want in ((["self", "back"], "0.1.0"), (["doctor"], "0.1.0+local.1")):
            self.assertEqual(subprocess.run([run, *args], capture_output=True, text=True).stdout.strip(), want)

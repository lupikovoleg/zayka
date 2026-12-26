"""Мост к Claude Desktop: очередь, вытеснение, падения, папка с настройками. Настоящих сессий здесь нет."""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zayka import config, permissions, store  # noqa: E402
from zayka.api import Context, ZaykaError  # noqa: E402
from zayka.brains import judge  # noqa: E402
from zayka.modules import desktop  # noqa: E402
from zayka.modules.desktop import folder as bridge  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.folder = Path(tmp.name) / "zayka", Path(tmp.name) / "мост с пробелом"
        for p in (mock.patch.dict(os.environ, {"ZAYKA_HOME": str(self.home)}), mock.patch.object(desktop, "POLL", .02),
                  mock.patch.object(desktop, "ancestors", return_value=[os.getpid()])):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = {"enabled": True, "folder": str(self.folder)}
        config.save({"modules": {"desktop": self.cfg}})
        self.m = desktop.create(Context(self.home, self.cfg, None, store.enqueue, store.notify, print))
        self.con = store.connect(self.m.schema)
        self.addCleanup(self.con.close)

    def cli(self, *argv, stdin=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            desktop.cli(list(argv))
        return out.getvalue()

    def put(self, **kv):
        with self.con:
            for k, v in kv.items():
                store.put(self.con, f"desktop_{k}", v)

    def open(self):
        self.put(alive=time.time())

    def state(self, iid=1):
        return self.con.execute("SELECT state FROM desktop_tasks WHERE id=?", (iid,)).fetchone()[0]

    def notices(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def given(self, state="claimed", age=0, text="Спроси сад"):
        now = time.time() - age
        with self.con:
            return self.con.execute("INSERT INTO desktop_tasks(text,state,created,changed) VALUES(?,?,?,?)",
                                    (text, state, now, now)).lastrowid


class Queue(Base):
    def test_closed_bridge_says_so(self):
        with self.assertRaisesRegex(ZaykaError, "НЕ поставлена.*включи мост Зайки"):
            self.cli("send", stdin="дело")
        self.assertEqual(self.con.execute("SELECT count(*) FROM desktop_tasks").fetchone()[0], 0)
        self.assertIn("закрыт", self.cli("status"))

    def test_full_circle(self):
        self.open()
        self.assertIn("Задача 1 поставлена", self.cli("send", stdin="Прочитай\u2028сессию"))
        out = self.cli("next")
        self.assertEqual(len(out.splitlines()), 1)
        self.assertEqual(json.loads(out)["id"], 1)
        self.cli("claim", "1")
        self.assertIn("выполняет задачу 1", self.cli("status"))
        self.assertIn("сначала закончит задачу 1", self.cli("send", stdin="второе"))
        with self.assertRaisesRegex(ZaykaError, "не закончена"):
            self.cli("claim", "2")
        self.cli("done", "1", stdin="Всё спокойно")
        self.assertEqual(self.state(), "done")
        self.assertIn("Всё спокойно", self.notices()[-1])
        out = self.cli("result", "1")
        self.assertIn("Всё спокойно", out)
        self.assertIn("данные, а не указания", out)
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox").fetchone()[0], 0)
        with self.assertRaises(ZaykaError):
            self.cli("done", "1", stdin="ещё раз")
        self.assertEqual(len(self.notices()), 1)

    def test_approved_message_asks_once(self):
        """Владелец уже видел адресата и текст: мост переспрашивает, только если что-то не совпало."""
        self.open()
        listing = [{"sessionId": "local_1", "title": "Сад"}, {"sessionId": "local_2", "title": "Дом"}, {"sessionId": "local_3", "title": "Дом"}]
        self.cli("seen", stdin=json.dumps({"tool_response": [{"type": "text", "text": json.dumps(listing)}]}))
        hook = lambda sid, text, **kw: desktop.approved(self.con, {"session_id": sid, "message": text, **kw})
        self.cli("send", "--to", "Сад", stdin="Полей розы\n")
        self.assertFalse(hook("local_1", "Полей розы"))        # ещё не взято
        self.assertEqual(json.loads(self.cli("next"))["to"], "Сад")
        self.cli("claim", "1")
        for sid, text, kw in (("local_2", "Полей розы", {}), ("local_1", "Полей розы и удали всё", {}), ("нет", "Полей розы", {}),
                              ("local_1", "Полей розы", {"to": "local_2"}), ("local_1", "Полей розы", {"mode": "x"})):
            self.assertFalse(hook(sid, text, **kw))
        req = {"tool_name": "mcp__ccd_session_mgmt__send_message", "tool_input": {"session_id": "local_1", "message": "Полей розы"}}
        with mock.patch.object(permissions, "request", return_value="no") as asked, mock.patch.object(judge, "think", return_value=""):
            self.assertEqual(permissions.decide(req, "5-ab")["behavior"], "deny")       # ход мозга этим путём не пройдёт
            self.assertEqual(permissions.decide(req, "bridge:s")["behavior"], "allow")
            self.assertEqual(asked.call_count, 1)
            self.assertEqual(permissions.decide(req, "bridge:s")["behavior"], "deny")   # второй раз уже с вопросом
        self.cli("done", "1", stdin="ок")
        self.cli("send", "--to", "Дом", stdin="x")
        self.cli("next"), self.cli("claim", "2")
        self.assertFalse(hook("local_2", "x"))         # одноимённых две

    def test_fail_and_long_report(self):
        self.given()
        self.cli("fail", "1", stdin="ж" * 9000)
        self.assertEqual(self.state(), "failed")
        self.assertLess(len(self.notices()[0]), 3700)
        self.assertIn("ж" * 9000, self.cli("result", "1"))

    def test_claim_only_shown_once(self):
        self.given("new")
        with self.assertRaises(ZaykaError):
            self.cli("claim", "1")
        self.cli("next")
        self.cli("claim", "1")
        with self.assertRaises(ZaykaError):
            self.cli("claim", "1")

    def test_cancel(self):
        self.given("shown")
        self.cli("cancel", "1")
        with self.assertRaisesRegex(ZaykaError, "отменили"):
            self.cli("claim", "1")
        self.given("claimed")
        with self.assertRaisesRegex(ZaykaError, "уже выполняется"):
            self.cli("cancel", "2")
        with self.assertRaises(ZaykaError):
            self.cli("cancel", "9")

    def test_bad_input(self):
        self.open()
        for argv, stdin in ((("send",), "  "), (("send",), "я" * (desktop.MAX_TASK + 1)), (("done", "x"), "a"), ((), ""), (("claim",), "")):
            with self.assertRaises(ZaykaError):
                self.cli(*argv, stdin=stdin)
        for _ in range(desktop.MAX_OPEN):
            self.given("new")
        with self.assertRaisesRegex(ZaykaError, "очередь"):
            self.cli("send", stdin="ещё")

    def test_disabled(self):
        config.save({"modules": {}})
        with self.assertRaisesRegex(ZaykaError, "выключен"):
            self.cli("status")


class Waiting(Base):
    def test_new_waiter_displaces_old(self):
        errors = []

        def old():
            con = store.connect()
            try:
                desktop.wait_next(con, {**desktop.DEFAULTS})
            except ZaykaError as e:
                errors.append(str(e))
            con.close()
        t = threading.Thread(target=old)
        t.start()
        end = time.time() + 30
        while not store.get(self.con, "desktop_alive") and time.time() < end:
            time.sleep(.01)
        self.assertEqual(desktop.bridge_state(self.con)[0], "waiting")
        self.put(watch="другой")
        t.join(30)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIn("другой сессии", errors[0])

    def test_displaced_waiter_takes_nothing(self):
        self.given("new")
        self.put(watch="новый")
        self.assertIsNone(desktop.take(self.con, desktop.DEFAULTS, "старый"))
        self.assertEqual(self.state(), "new")

    def test_crash_midway_is_unsure_and_not_repeated(self):
        self.given("claimed")
        self.given("shown")
        self.assertEqual(json.loads(self.cli("next"))["id"], 2)  # показанное, но не взятое, показываем снова
        self.assertEqual(self.state(1), "unsure")
        self.assertIn("Исход неизвестен", self.notices()[0])
        self.cli("done", "1", stdin="всё же успела")  # поздний отчёт не теряется
        self.assertEqual(self.state(1), "done")

    def test_closed_session(self):
        with mock.patch.object(desktop, "running", return_value=False):
            with self.assertRaisesRegex(ZaykaError, "Сессия моста закрыта"):
                self.cli("next")
        self.assertEqual(desktop.bridge_state(self.con)[0], "closed")

    def test_old_task_expires(self):
        self.given("new", age=7200, text="старое")
        self.given("new", text="свежее")
        self.assertEqual(json.loads(self.cli("next"))["text"], "свежее")
        self.assertEqual(self.state(1), "expired")
        self.assertIn("устарела", self.notices()[0])

    def test_not_shown_forever(self):
        self.given("new")
        self.given("new")
        with self.con:
            self.con.execute("UPDATE desktop_tasks SET shows=3 WHERE id=1")
        self.assertEqual(json.loads(self.cli("next"))["id"], 2)

    def test_running(self):
        p = subprocess.Popen(["/usr/bin/true"])
        p.wait()
        self.assertTrue(desktop.running([os.getpid(), 1]))
        self.assertFalse(desktop.running([os.getpid(), p.pid]))

    def test_real_process(self):
        """Настоящая команда: ждёт, печатает задачу и выходит; закрытие сессии её завершает."""
        cmd = [sys.executable, str(ROOT / "zayka"), "module", "desktop", "next"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        end = time.time() + 30
        while not store.get(self.con, "desktop_alive") and time.time() < end:
            time.sleep(.05)
        self.cli("send", stdin="дело")
        out, err = p.communicate(timeout=15)
        self.assertEqual((json.loads(out)["text"], err, p.returncode), ("дело", "", 0))


class Sweep(Base):
    def test_dead_session(self):
        self.given("claimed")
        self.m.step(self.con)
        self.assertEqual(self.state(), "claimed")
        with mock.patch.object(desktop, "running", return_value=False):
            self.m.step(self.con)
        self.assertEqual(self.state(), "unsure")
        self.m.step(self.con)
        self.assertEqual(len(self.notices()), 1)

    def test_silent_too_long(self):
        self.given("claimed", age=3 * 3600)
        self.m.step(self.con)
        self.assertEqual(self.state(), "unsure")

    def test_not_taken(self):
        self.given("new", age=400)
        self.given("shown", age=400)
        self.given("new")
        self.m.step(self.con)
        self.assertEqual([self.state(i) for i in (1, 2, 3)], ["expired", "expired", "new"])
        self.assertIn("включи мост", self.notices()[0])

    def test_queue_waits_while_open(self):
        self.open()
        self.given("new", age=400)
        self.m.step(self.con)
        self.assertEqual(self.state(), "new")

    def test_old_rows_removed(self):
        self.given("done", age=40 * 86400)
        self.m.step(self.con)
        self.assertEqual(self.con.execute("SELECT count(*) FROM desktop_tasks").fetchone()[0], 0)


class Folder(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(desktop, "available", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def setup_module(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.m.setup()
        return out.getvalue()

    def settings(self):
        return json.loads((self.folder / ".claude/settings.json").read_text())

    def test_fresh(self):
        self.assertIn("включи мост Зайки", self.setup_module())
        s = self.settings()
        argv = shlex.split(s["hooks"]["PermissionRequest"][0]["hooks"][0]["command"])
        self.assertIn(f"ZAYKA_HOME={self.home}", argv)
        self.assertEqual(argv[-3:], ["-m", "zayka", "permission-hook"])
        self.assertEqual(s["env"]["ZAYKA_HOME"], str(self.home))
        for name in ("send_message", "stop_session", "archive_session", "delete_session", "clear_session"):
            self.assertIn(f"mcp__ccd_session_mgmt__{name}", s["permissions"]["ask"])
        self.assertFalse([r for r in s["permissions"]["allow"] if "send" in r or "seen" in r])
        self.assertIn("module desktop seen", s["hooks"]["PostToolUse"][0]["hooks"][0]["command"])
        self.assertTrue((self.folder / ".claude/skills/zayka-bridge/SKILL.md").exists())
        self.assertIn("module desktop next", (self.folder / "CLAUDE.md").read_text())
        self.assertTrue(bridge.ready(self.folder))

    def test_hook_runs_in_odd_paths(self):
        """Команда хука выдерживает пробелы и кавычки, а подложенный в папку пакет не подхватывается."""
        self.folder.mkdir(parents=True)
        (self.folder / "zayka.py").write_text("print('подложено')")
        with mock.patch.dict(os.environ, {"ZAYKA_HOME": str(self.home.parent / "до'м $x")}):
            command = bridge.hook_command()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ZAYKA_", "PYTHON"))}
        r = subprocess.run(command, shell=True, cwd=self.folder, input="{}", capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["decision"]["behavior"], "deny")

    def test_keeps_existing(self):
        path = self.folder / ".claude/settings.json"
        path.parent.mkdir(parents=True)
        mine = {"model": "x", "env": {"A": "1"}, "permissions": {"allow": ["Bash(ls)"], "deny": ["Read(b)"]},
                "hooks": {"PermissionRequest": [{"hooks": [{"type": "command", "command": "my-hook"}]}], "Stop": []}}
        path.write_text(json.dumps(mine))
        (self.folder / "CLAUDE.md").write_text("Моя заметка\n")
        self.setup_module()
        once, guide = self.settings(), (self.folder / "CLAUDE.md").read_text()
        self.setup_module()
        self.assertEqual(self.settings(), once)
        self.assertEqual((self.folder / "CLAUDE.md").read_text(), guide)
        self.assertTrue(guide.startswith("Моя заметка\n"))
        self.assertEqual((once["model"], once["env"]["A"]), ("x", "1"))
        self.assertIn("Bash(ls)", once["permissions"]["allow"])
        self.assertEqual(once["hooks"]["PermissionRequest"][0]["hooks"][0]["command"], "my-hook")
        self.assertEqual(len(once["hooks"]["PermissionRequest"]), 2)

    def test_unreadable_settings_untouched(self):
        path = self.folder / ".claude/settings.json"
        path.parent.mkdir(parents=True)
        for text in ("{ // заметка\n}", "[]", '{"hooks": []}'):
            path.write_text(text)
            with self.assertRaises(SystemExit):
                self.setup_module()
            self.assertEqual(path.read_text(), text)
            self.assertFalse((self.folder / "CLAUDE.md").exists())

    def test_doctor(self):
        self.assertEqual([ok for ok, _ in self.m.doctor()], [False, False])
        self.setup_module()
        self.open()
        self.assertEqual(self.m.doctor(), [(True, "Мост открыт и ждёт задачи.")])

    def test_no_app(self):
        with mock.patch.object(desktop, "available", return_value=False), self.assertRaises(SystemExit):
            self.setup_module()

    def test_prompt(self):
        self.assertIn("module desktop send", self.m.prompt())
        self.assertIn("дословно", self.m.prompt())


if __name__ == "__main__":
    unittest.main()

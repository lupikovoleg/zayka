"""Связь с приложением для Mac: что оно видит и меняет. Без сети, launchd и настоящих мозгов."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import unittest  # noqa: E402
from test_core_lanes import LaneBase  # noqa: E402

from zayka import app, config, routines, settings, store  # noqa: E402
from zayka.api import Limit, NotLoggedIn, Result  # noqa: E402
from zayka.brains import common  # noqa: E402
from zayka.modules import memory  # noqa: E402
from zayka.modules.places import desk  # noqa: E402


class AppTests(LaneBase):
    def setUp(self):
        super().setUp()
        for name, value in (("state", 77), ("plist", Path("/нет"))):
            p = mock.patch.object(app.service, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def ok(self, what, **kw):
        got = app.obey(self.con, {"id": 5, "do": what, "with": kw})
        self.assertNotIn("error", got, what)
        json.dumps(got)
        return got["ok"]

    def bad(self, what, **kw):
        got = app.obey(self.con, {"id": 5, "do": what, "with": kw})
        self.assertIn("error", got, what)
        self.assertFalse(self.con.in_transaction)
        return got["error"]

    # ---------- жива ли она ----------

    def test_service_between_falls_is_on(self):
        for pid, there, word in ((77, True, "on"), (0, True, "on"), (None, True, "off"), (None, False, "none")):
            with mock.patch.object(app.service, "state", return_value=pid), mock.patch.object(app.service, "plist", return_value=Path("/" if there else "/нет")):
                got = self.ok("state")
            self.assertEqual((got["service"], got["running"]), (word, False))

    def test_looping(self):
        now = time.time()
        for falls, want in (([], False), ([now - 60, now - 30], False), ([now - 70, now - 40, now - 10], True),
                            ([now - 200, now - 170, now - 140], False), ([now - 9000, now - 8000, now - 10], False)):
            with self.con:
                store.put(self.con, "crashes", falls)
            self.assertIs(self.ok("state")["looping"], want, falls)

    def test_unreached(self):
        self.assertEqual(self.ok("state")["unreached"], 0)
        with self.con:
            store.put(self.con, "poll_failed", 5)
        self.assertEqual(self.ok("state")["unreached"], 5)

    # ---------- дела ----------

    def test_tasks(self):
        rid = self.ok("save_task", name="Сводка", text="собери почту", rule="0 9 * * *", words="каждый день в 9:00")["id"]
        self.ok("save_task", id=rid, name="Сводка дня", text="собери почту коротко", rule="30 9 * * 1-5", words="по будням в 9:30")
        one, = self.ok("tasks")["tasks"]
        self.assertEqual((one["name"], one["text"], one["state"], one["rule"]), ("Сводка дня", "собери почту коротко", "on", "30 9 * * 1-5"))
        self.assertIn("слишком часто", self.bad("save_task", text="x y z", rule="* * * * *", words="всегда").lower())
        self.assertIn("не понято", self.bad("save_task", text="x y z", rule="ерунда", words="когда-то"))
        self.assertIn("прошло", self.bad("save_task", text="x y z", rule="2020-01-01 10:00", words="давно"))
        self.ok("task", id=rid, act="pause")
        self.assertIn("на паузе", self.bad("task", id=rid, act="run"))
        self.ok("task", id=rid, act="resume")
        self.ok("task", id=rid, act="remove")
        got = self.ok("tasks")
        self.assertEqual((got["tasks"], [g["id"] for g in got["gone"]]), ([], [rid]))
        self.ok("task", id=rid, act="restore")
        self.assertEqual([t["state"] for t in self.ok("tasks")["tasks"]], ["on"])
        self.bad("task", id=rid, act="restore")
        self.bad("task", id=rid, act="взорвать")

    def test_deleted_task_is_kept_for_a_month(self):
        rid = self.ok("save_task", text="собери почту", rule="0 9 * * *", words="каждый день")["id"]
        self.ok("task", id=rid, act="remove")
        with self.con:
            self.con.execute("UPDATE routines SET gone=gone-?", (routines.KEEP + 5,))
        self.assertEqual(self.ok("tasks")["gone"], [])
        self.bad("task", id=rid, act="restore")

    def test_expired_one_time_task_returns_paused(self):
        rid = self.ok("save_task", text="один раз", rule="2099-01-01 10:00", words="1 января")["id"]
        self.ok("task", id=rid, act="remove")
        with self.con:
            self.con.execute("UPDATE routines SET rule='2020-01-01 10:00'")
        self.ok("task", id=rid, act="restore")
        self.assertEqual(self.ok("tasks")["tasks"][0]["state"], "paused")
        self.assertIn("прошло", self.bad("task", id=rid, act="resume"))

    def test_runs_and_why(self):
        rid = self.ok("save_task", text="собери почту", rule="0 9 * * *", words="каждый день")["id"]
        self.ok("task", id=rid, act="run")
        routines.step(self.con)
        self.brain.name = config.load()["brain"]
        self.brain.do = mock.Mock(side_effect=Limit("У Claude кончился лимит"))
        self.app.routine_step(self.con)
        one, = self.ok("tasks")["tasks"]
        self.assertEqual((one["fails"], one["why"], [r["ok"] for r in one["runs"]]), (1, "У Claude кончился лимит", [False]))
        self.assertEqual(self.ok("state")["trouble"]["kind"], "limit")

    def test_reminders(self):
        self.assertIn("прошло", self.bad("save_reminder", text="позвонить", at=1))
        rid = self.ok("save_reminder", text="позвонить", at=time.time() + 900)["id"]
        self.ok("save_reminder", id=rid, text="позвонить Анне", at=time.time() + 600)
        self.assertEqual([r["title"] for r in self.ok("state")["soon"]], ["позвонить Анне"])
        with self.con:
            self.con.execute("UPDATE reminders SET text='купить <b>хлеб</b> &amp; соль' WHERE id=?", (rid,))
        text = lambda: self.con.execute("SELECT text FROM reminders WHERE id=?", (rid,)).fetchone()[0]
        self.assertEqual(self.ok("tasks")["reminders"][0]["text"], "купить хлеб & соль")
        self.ok("save_reminder", id=rid, text="купить хлеб & соль", at=time.time() + 700)      # сдвинули только время
        self.assertEqual(text(), "купить <b>хлеб</b> &amp; соль")
        self.ok("save_reminder", id=rid, text="если a < b", at=time.time() + 700)
        self.assertEqual(text(), "если a &lt; b")
        self.ok("drop_reminder", id=rid)
        self.assertEqual(self.ok("tasks")["reminders"], [])

    # ---------- память ----------

    def test_notes(self):
        self.ok("save_note", name="Врач", text="Стоматолог Анна\nПо вторникам")
        self.ok("save_note", name="врач", before="врач", text="Стоматолог Анна\nПо средам")
        one, = self.ok("notes")["notes"]
        self.assertEqual((one["about"], one["older"], one["rule"]), ("Стоматолог Анна", True, False))
        self.ok("restore_note", name="врач")
        self.assertIn("вторникам", self.ok("notes")["notes"][0]["text"])
        self.ok("save_note", name="зубы", before="врач", text="Стоматолог Анна", rule=True)
        self.assertEqual([(n["name"], n["rule"]) for n in self.ok("notes")["notes"]], [("зубы", True)])
        self.ok("forget", name="зубы")
        got = self.ok("notes")
        self.assertEqual((got["notes"], "зубы" in [g["name"] for g in got["gone"]]), ([], True))
        self.ok("restore_note", name="зубы")
        self.assertTrue(self.ok("notes")["notes"][0]["rule"])

    def test_notes_refuse_secrets_and_paths(self):
        self.assertIn("пароль", self.bad("save_note", name="вход", text="пароль: qwerty12"))
        self.bad("save_note", name="../config", text="что-то")
        self.ok("save_note", name="кофе", text="без сахара")
        self.assertIn("уже есть", self.bad("save_note", name="кофе", text="с сахаром"))
        self.assertEqual(memory.get("кофе").body, "без сахара")

    def test_inherit(self):
        self.ok("inherit_from", source="codex", on=True)
        self.ok("inherit_from", source="claude", on=True)
        self.ok("inherit_from", source="codex", on=False)
        self.assertEqual(self.ok("notes")["inherit"], ["claude"])

    # ---------- настройки ----------

    def test_rights(self):
        with self.con:
            store.put(self.con, "hello", False)
        settings.change(config.load(), "permissions", "level", value="free")        # в файле, без кнопки
        self.assertEqual(self.ok("rights")["level"], "ask")
        self.ok("set_rights", level="free")
        self.assertEqual(self.ok("rights")["level"], "free")
        self.assertTrue(store.get(self.con, "free"))
        self.assertFalse(self.ok("rights")["spare"])
        self.ok("set_rights", spare=True)
        self.assertTrue(self.ok("rights")["spare"])
        self.ok("set_rights", level="normal", secrets=True)
        got = self.ok("rights")
        self.assertEqual((got["level"], got["secrets"], store.get(self.con, "free")), ("normal", True, False))
        self.assertTrue(store.get(self.con, "ext:restart"))
        self.bad("set_rights", level="как угодно")

    def test_skill(self):
        self.ok("skill", name="memory", on=True)
        self.assertTrue(next(s for s in self.ok("skills")["skills"] if s["name"] == "memory")["on"])
        self.assertIn("Терминале", self.bad("skill", name="inbox", on=True))
        self.bad("skill", name="нет такого", on=True)

    def test_brain_change_keeps_the_talk(self):
        self.say("помни слово кабачок")
        self.app.worker_step(self.con)
        with self.con:
            store.put(self.con, "session:codex", "давний")
        self.ok("think_with", brain="codex")
        self.assertEqual(config.load()["brain"], "codex")
        self.brain.name, asked = "codex", []

        def do(text, session, **kw):
            asked.append((text, session))
            return Result("ок", "новый")
        self.brain.do = do
        self.say("какое слово")
        self.app.worker_step(self.con)
        self.assertIn("кабачок", asked[0][0])
        self.assertIsNone(asked[0][1])
        self.assertIsNone(store.get(self.con, "carry"))

    def test_new_forgets_both_brains(self):
        with self.con:
            store.put(self.con, "session:codex", "c")
            store.put(self.con, "session:claude", "a")
            store.put(self.con, "carry", {"new": None, "old": None})
        self.say("/new")
        self.assertEqual([store.get(self.con, k) for k in ("session:codex", "session:claude", "carry")], [None] * 3)

    def test_trouble_goes_away(self):
        good, name = self.brain.do, config.load()["brain"]
        self.brain.name = name
        self.brain.do = mock.Mock(side_effect=NotLoggedIn("войди"))
        self.say("раз")
        self.app.worker_step(self.con)
        self.assertEqual(self.ok("state")["trouble"]["kind"], "login")
        self.brain.do = good
        self.say("два")
        self.app.worker_step(self.con)
        self.assertIsNone(self.ok("state")["trouble"])

    def test_config_edits_do_not_lose_each_other(self):
        ths = [self.background(lambda con, n=n: settings.change(config.load(), "modules", f"m{n}", value={"enabled": False})) for n in range(12)]
        for th, _ in ths:
            th.join(10)
        self.assertEqual(sum(f"m{n}" in config.load()["modules"] for n in range(12)), 12)

    # ---------- просьба и остановка ----------

    def test_ask(self):
        config.set_secrets(TELEGRAM_BOT_TOKEN="1:x", OWNER_ID=1)
        iid = self.ok("ask", text="посчитай")["id"]
        self.assertEqual(self.ok("asked", id=iid)["status"], "new")
        self.app.worker_step(self.con)
        got = self.ok("asked", id=iid)
        self.assertEqual((got["status"], got["answer"]), ("done", "ответ на посчитай"))
        self.assertEqual(self.ok("state")["today"][0]["title"], "посчитай")
        self.assertEqual(self.ok("answer", id=iid)["ask"], "посчитай")
        self.bad("ask", text="  ")

    def test_stop(self):
        th = self.long()
        self.assertEqual(self.ok("state")["now"][0]["title"], "долгое дело")
        self.ok("stop")
        self.app.app_step(self.con)
        th.join(10)
        self.assertEqual(self.ok("state")["now"], [])
        self.assertFalse(store.get(self.con, "app:stop"))

    # ---------- группы ----------

    def test_groups(self):
        self.con.executescript(desk.SCHEMA)
        with self.con:
            self.con.execute("INSERT INTO places(chat,name,state,made) VALUES('-5','Маяк','on',1)")
            self.con.execute("INSERT INTO places_facts(chat,fact,who,at) VALUES('-5','Ира ведёт договоры','Ира',1)")
        self.ok("save_group", chat="-5", manner="на вы", digest={"to": "me", "hour": 21}, pause=time.time() + 3600)
        one, = self.ok("groups")["groups"]
        self.assertEqual((one["manner"], one["digest"]["hour"], one["pause"] > 0, one["facts"][0]["text"]), ("на вы", 21, True, "Ира ведёт договоры"))
        self.bad("save_group", chat="-5", state="off")
        self.bad("save_group", chat="-5", digest={"to": "всем", "hour": 3})
        self.bad("save_group", chat="-5", project="/нет такой")
        self.ok("forget_fact", id=one["facts"][0]["id"])
        self.assertEqual(self.ok("groups")["groups"][0]["facts"], [])

    def test_pair_stop(self):
        """«Назад» во время ожидания: код с прежнего экрана уже никого не сделает владельцем."""
        class Tg:
            def __init__(self, *a): pass
            def call(self, what, **kw):
                if what == "getMe":
                    return {"username": "x_bot"}
                app.asking[0] = None
                return [{"update_id": 1, "message": {"chat": {"type": "private"}, "from": {"id": 5, "first_name": "Кто-то"}, "text": shown[0]}}]
        shown = []
        with mock.patch.object(app.setup, "Telegram", Tg), mock.patch.object(app, "tell", lambda e: shown.append(e.get("code"))):
            with self.assertRaises((SystemExit, app.ZaykaError)):
                app.bot.__wrapped__(self.con, "12345:" + "a" * 35) if hasattr(app.bot, "__wrapped__") else app.bot(None, "12345:" + "a" * 35)
        self.assertNotIn("OWNER_ID", config.secrets())

    # ---------- установка из приложения ----------

    def test_settle(self):
        prefix = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with mock.patch.dict(os.environ, {"ZAYKA_PREFIX": str(prefix / "p"), "ZAYKA_BIN": str(prefix / "bin"), "PYTHONDONTWRITEBYTECODE": "1"}):
            self.assertEqual(self.ok("settle"), {"done": True})
            now = app.paths.installed()
            self.assertEqual(app.paths.version(now), app.paths.version(app.HERE))
            self.assertEqual((prefix / "p/source").read_text().strip(), app.SOURCE)
            self.assertEqual(self.ok("settle"), {"done": False})
            (now / "zayka/__init__.py").write_text('__version__ = "0.0.1"\n')       # стоит старая
            os.rename(now, now.with_name("0.0.1"))
            app.paths.link(now.with_name("0.0.1").resolve())
            (prefix / "p/from-app").unlink()                                        # поставлена из Терминала: не наша
            self.assertEqual(self.ok("settle"), {"done": False})
            (prefix / "p/from-app").touch()
            with mock.patch.object(app.install_update, "switch") as go:
                self.assertEqual(self.ok("settle"), {"done": True})
            self.assertEqual([app.paths.version(p) for p in go.call_args.args], ["0.0.1", app.paths.version(app.HERE)])

    def test_put_brain(self):
        class Brain:
            there = False
            def exe(self):
                if not Brain.there:
                    raise app.ZaykaError("нет")
            def check(self):
                raise NotLoggedIn("войди")
        with mock.patch.object(app.brains, "create", lambda *a: Brain()), mock.patch.object(app.tools, "put", lambda n: setattr(Brain, "there", True)):
            self.assertEqual(self.ok("put_brain", brain="claude")["state"], "login")
            with mock.patch.object(app.tools, "put", side_effect=AssertionError("уже стоит")):
                self.assertEqual(self.ok("put_brain", brain="claude")["state"], "login")
        self.assertIn("нет", self.bad("put_brain", brain="gemini"))

    def test_speech(self):
        files, said = config.home() / "models", []
        with config.editing() as cfg:
            cfg["voice"]["enabled"] = False

        def fake(name, show):
            files.mkdir(exist_ok=True)
            show(app.speech_files.MODELS[name][1])
            (files / name).write_text("x")
        with mock.patch.object(app.voice, "tool", return_value="/x"), mock.patch.object(app.speech_files, "download", fake), mock.patch.object(app, "tell", said.append):
            self.assertEqual(self.ok("speech"), {"on": False, "size": 575, "busy": False})
            self.ok("put_speech")
            self.assertEqual(self.ok("speech"), {"on": True, "size": 0, "busy": False})
        self.assertEqual(said[-1], {"event": "speech", "percent": 100})

    def test_put_calendar(self):
        cal = app.calendar
        with mock.patch.object(cal.app, "call", return_value={"access": "denied"}):
            self.assertIn("полный доступ", self.bad("put_calendar"))
        answers = {"request": {"access": "full"}, "calendars": {"calendars": [{"id": "1", "title": "Дом", "source": "iCloud", "writable": True}]}}
        with mock.patch.object(cal.app, "call", lambda op, **kw: answers[op]), mock.patch.object(cal, "target", side_effect=app.ZaykaError("не создать")):
            self.ok("put_calendar")
        got = config.load()["modules"]["calendar"]
        self.assertEqual((got["enabled"], got["ready"], got["calendar"]), (True, True, "iCloud/Дом"))

    def test_remove_keeps_memory(self):
        config.set_secrets(TELEGRAM_BOT_TOKEN="1:x", OWNER_ID=1)
        self.ok("save_note", name="кофе", text="без сахара")
        (config.home() / "inbox").mkdir(exist_ok=True)
        (config.home() / "inbox/mail.json").write_text("{}")
        with mock.patch.object(app.service, "main", return_value=0) as go:
            self.ok("remove")
        self.assertFalse((config.home() / "inbox/mail.json").exists())
        self.assertEqual((go.call_args.args, config.secrets(), len(memory.notes())), ((["uninstall"],), {}, 1))

    # ---------- границы ----------

    def test_unknown_and_broken(self):
        self.assertIn("новее", self.bad("чего-то"))
        self.assertIn("TypeError", self.bad("task"))
        self.assertIn("error", app.obey(self.con, ["мусор"]))

    def test_brain_cannot_drive_the_window(self):
        for line in ("zayka app", "echo '{}' | zayka app", "python3 -m zayka app"):
            self.assertTrue(common.HARD.search(line), line)
        for turn, code in (("1-aa", 1), ("", 0)):
            env = {**os.environ, "ZAYKA_TURN": turn, "ZAYKA_HOME": str(config.home())}
            r = subprocess.run([sys.executable, "-m", "zayka", "app"], input='{"id":1,"do":"tasks"}\n{"id":2,"do":"rename","with":{"name":"Ася"}}\n',
                               capture_output=True, text=True, env=env, cwd=Path(app.__file__).parents[1], timeout=60)
            self.assertEqual(r.returncode, code, r.stderr)
            if code:
                self.assertEqual(r.stdout, "")
        lines = [json.loads(x) for x in r.stdout.splitlines()]
        self.assertEqual([x.get("id") for x in lines if "id" in x], [1, 2])
        self.assertEqual((lines[0]["event"], config.load()["name"]), ("hello", "Ася"))


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        unittest.main()

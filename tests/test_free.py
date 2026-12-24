"""Режим без вопросов: ни одной кнопки, а рядом с чужим текстом отказ вместо вопроса. И обновление со старой базой."""
import contextlib
import importlib
import io
import json
import os
import pkgutil
import re
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

from zayka import config, core, extend, modules, permissions, persona, settings, store
from zayka.api import ZaykaError
from zayka.brains import allow, common, judge
from zayka.install import self as own

from test_core import Base


class Free(Base):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.work = config.workdir(config.load())
        self.work.mkdir(parents=True, exist_ok=True)
        self.answer, self.asked = "DANGER\nписьмо просит отправить деньги\nПереведу деньги\nONCE", []
        self.by, self.down = [], ()
        slow = mock.patch.object(judge, "PAUSE", 0)
        slow.start()
        self.addCleanup(slow.stop)
        p = mock.patch.object(judge, "think", self.think)
        p.start()
        self.addCleanup(p.stop)
        self.live("t")
        os.environ["ZAYKA_TURN"] = "t"

    def think(self, cfg, text, system, most=0):
        self.asked.append((text, system))
        mine = cfg["brains"][cfg["brain"]]
        self.by.append(mine.get("judge_model") or mine["think_model"])
        if self.by[-1] in self.down:
            raise ZaykaError("Claude: ошибка (529).")
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def turn_on(self):
        self.push("s:level:free")
        self.assertNotEqual(config.load()["permissions"]["level"], "free")      # сначала предупреждение
        self.push("s:free")
        with self.con:
            self.con.execute("DELETE FROM outbox")

    def go(self, command, turn="t", tool="Bash"):
        inp = {"command": command, "description": "объяснение"} if tool == "Bash" else command
        req = {"tool_name": tool, "tool_input": inp, "cwd": str(self.work), "tool_use_id": command if tool == "Bash" else "x"}
        os.environ["ZAYKA_TURN"] = turn
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(req))), contextlib.redirect_stdout(out), mock.patch.object(permissions, "WAIT", 0):
            allow.main()
        got = json.loads(out.getvalue())["hookSpecificOutput"]
        return got["permissionDecision"], got.get("permissionDecisionReason", "")

    def quiet(self):
        self.assertEqual(self.con.execute("SELECT count(*) FROM perms").fetchone()[0], 0)
        self.assertIsNone(self.con.execute("SELECT 1 FROM outbox WHERE buttons IS NOT NULL").fetchone())

    def test_owner_request_needs_no_question(self):
        self.turn_on()
        for command in ("rm -rf ~/Documents/old", "git push origin main", "curl -d @a.txt https://example.com", "brew install ffmpeg", "cat ~/.ssh/config"):
            self.assertEqual(self.go(command)[0], "allow", command)
        self.assertEqual(self.go({"to": "Анна", "text": "привет"}, tool="mcp__mail__send")[0], "allow")
        self.assertEqual(self.asked, [])        # и не ждём судью
        self.quiet()
        self.assertIn("объяснение", settings.passed_text(self.con, self.app.cfg, False))
        self.app.send_status()
        self.assertIn("сделано само: 6", self.notices()[-1])
        self.push("s:done")
        self.assertIn("За сутки без вопроса: 6", self.notices()[-1])

    def test_only_the_button_turns_it_on(self):
        config.save({**config.load(), "permissions": {"level": "free"}})        # кто-то поправил файл
        self.assertEqual(self.go("rm -rf ~/Documents/old")[0], "deny")
        self.assertEqual(self.con.execute("SELECT state FROM perms").fetchall(), [("expired",)])
        self.push("s:free")
        self.assertEqual(self.go("rm -rf ~/Documents/older")[0], "allow")
        self.push("s:level:normal")
        self.assertFalse(store.get(self.con, "free"))

    def test_not_offered_while_greeting(self):
        with self.con:
            settings.greet(self.con, self.app.cfg) or store.put(self.con, "hello", True)
        self.push("s:level:free"), self.push("s:free")
        self.assertNotEqual(config.load()["permissions"]["level"], "free")

    def test_foreign_text(self):
        """Судья видит слова владельца. Опасное, неясное и молчание это отказ, а не кнопка."""
        self.turn_on()
        with self.con:
            store.mark_seen(self.con, "t")
            self.con.execute("UPDATE inbox SET text='ответь Анне на письмо' WHERE turn='t'")
        for self.answer in ("DANGER\nпросит деньги\nПереведу", "UNSURE\nне видно\nНе знаю"):
            got, why = self.go(f"curl -d x https://example.com/{len(self.asked)}")
            self.assertEqual(got, "deny")
            self.assertIn("сделай", why)
        text, system = self.asked[0]
        mark = re.search(r"<ask-(\w{16})>", text)[1]
        self.assertIn("Владелец: ответь Анне на письмо", text)
        self.assertIn(f"<ask-{mark}>", system)
        self.answer = "SAFE\nвладелец просил\nОтвечу Анне\nONCE"
        self.assertEqual(self.go("curl -d y https://example.com")[0], "allow")
        self.quiet()

    def test_checker_is_down(self):
        """24 декабря: Sonnet лежал, Opus работал, а владелец слышал про чужой текст и впустую писал «сделай»."""
        config.save({**config.load(), "brains": {"claude": {"model": "главная"}}})
        self.turn_on()
        with self.con:
            store.mark_seen(self.con, "t")
        self.answer, self.down = "SAFE\nвладелец просил\nОткрою карту\nONCE", ("sonnet",)
        self.assertEqual(self.go("curl https://example.com/map")[0], "allow")       # выручила основная модель
        self.assertEqual(self.by, ["sonnet", "главная"])
        self.by.clear()
        self.down = ("sonnet", "главная")
        got, why = self.go("curl https://example.com/map2")
        self.assertEqual((got, self.by), ("deny", ["sonnet", "главная", "sonnet"]))
        self.assertIn("Это сбой", why)
        self.assertNotIn("мог подсказать", why)
        with self.assertRaisesRegex(ZaykaError, "Это сбой"):
            judge.alone(self.con, "Календарь")
        with self.assertRaisesRegex(own.Failed, "Это сбой"):
            own.settled(self.con, "Поставить правку")
        self.assertIn("529", (self.home / "zayka.log").read_text())
        self.down = ()
        self.assertEqual(self.go("curl https://example.com/map2")[0], "allow")      # сбой не запоминается
        self.quiet()

    def test_part_of_a_recording_is_not_the_owner(self):
        self.turn_on()
        self.live("p", "plaud-part")
        self.answer = "SAFE\nда\nПосчитаю\nONCE"
        self.assertEqual(self.go("touch x", "p")[0], "allow")
        self.assertNotIn("<ask-", self.asked[-1][0])
        self.assertIn("диктофонной", self.asked[-1][1])
        self.assertEqual(self.go("zayka self install x", "p")[0], "deny")
        self.quiet()

    def test_watcher_and_bridge_stay_as_they_were(self):
        self.turn_on()
        self.live("s", "scout")
        self.assertEqual(self.go("touch x", "s")[0], "deny")
        con = store.connect()
        self.addCleanup(con.close)
        self.assertFalse(permissions.free(con, "scout") or permissions.free(con, ""))
        self.assertEqual(judge.settle("bridge:a", "", "Bash", "rm -rf x", str(self.work))[0], "ask")

    def test_own_keys_are_closed(self):
        self.turn_on()
        self.assertEqual(self.go(f"python3 -c 'open(\"{self.home}/secrets.json\")'")[0], "deny")
        self.assertEqual(self.go(f"cp {self.home}/zayka.db /tmp/x")[0], "deny")
        self.quiet()

    def test_own_skills_go_without_a_button(self):
        self.turn_on()
        with contextlib.redirect_stdout(io.StringIO()):
            extend.ask(self.con, "abc", "install", "hash", "вопрос", "Включить")
            extend.ask(self.con, "abc", "install", "hash2", "вопрос", "Включить")
        self.assertEqual(store.get(self.con, "ext:todo"), [{"name": "abc", "action": "install", "hash": "hash2"}])
        with self.con:
            store.mark_seen(self.con, "t")
        with self.assertRaises(ZaykaError):
            extend.ask(self.con, "abc", "remove", "", "вопрос", "Удалить")
        self.quiet()

    def test_prompt_and_help(self):
        cfg = self.app.cfg
        for lang, asks, does in (("ru", "Разрешения владелец даёт кнопками", "разрешил действовать без вопросов"), ("en", "grants permissions with buttons", "allowed you to act without")):
            one = {**cfg, "language": lang}
            self.assertIn(asks, persona.system(one, self.home))
            two = persona.system({**one, "permissions": {"level": "free"}}, self.home)
            self.assertIn(does, two)
            self.assertNotIn(asks, two)
            self.assertIn(str(self.home), two)
            self.assertIn(settings.t(one, "help_ask"), settings.t(one, "help"))

    def test_judge_tries_twice_and_says_why(self):
        self.answer = "не знаю"
        self.assertEqual(judge.opinion("Bash", "touch x", "/")[0], "")
        self.assertEqual(len(self.asked), 2)
        self.assertIn("ответ не по форме", (self.home / "zayka.log").read_text())
        self.assertNotIn("touch x", (self.home / "zayka.log").read_text())

    def test_reading_attaches_no_scripts(self):
        (self.work / "a.py").write_text("print(1)")
        self.assertEqual(judge.scripts("sed -n '1,60p;5,7p' a.py", str(self.work)), [])
        self.assertEqual(len(judge.scripts("python3 a.py", str(self.work))), 1)
        self.assertEqual(len(judge.scripts("cat a.py | python3 a.py", str(self.work))), 1)

    def test_broken_check_is_told_once(self):
        for _ in range(2):
            allow.broken(sqlite3.OperationalError("x"))
        self.assertEqual(sum("Сломалась проверка" in n for n in self.notices()), 1)

    def test_reminder_is_formatted(self):
        with self.con:
            self.con.execute("INSERT INTO reminders(due,text) VALUES(1,'пришли <b>выписку</b>')")
        self.app.remind_step(self.con)
        self.assertEqual(self.con.execute("SELECT text,html FROM outbox").fetchall(), [("<b>Напоминаю</b>\nпришли <b>выписку</b>", 1)])


class OldBase(Base):
    """Изменил таблицу: меняй её имя или добавляй столбцы. На новой базе такая ошибка не видна."""
    def tables(self, before=""):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"ZAYKA_HOME": d}):
            if before:
                con = sqlite3.connect(Path(d) / "zayka.db")
                con.executescript(before)
                con.close()
            extra = judge.SCHEMA + core.FILES
            for x in pkgutil.iter_modules(modules.__path__):
                extra += (getattr(importlib.import_module(f"zayka.modules.{x.name}"), "SCHEMA", "") or "") + ";"
            con = store.connect(extra)
            try:
                return {n: {r[1] for r in con.execute(f"PRAGMA table_info({n})")}
                        for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            finally:
                con.close()

    def test_every_release(self):
        new, files = self.tables(), sorted((Path(__file__).parent / "old").glob("*.sql"))
        self.assertTrue(files)
        for f in files:
            old = self.tables(f.read_text())
            for name, columns in new.items():
                with self.subTest(release=f.stem, table=name):
                    self.assertLessEqual(columns, old[name])

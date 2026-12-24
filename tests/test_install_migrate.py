"""Перенос со старого бота на придуманных данных."""
import fcntl
import hashlib
import json
import os
import plistlib
import sqlite3
import time
from contextlib import closing
from unittest import mock

from tests.test_install import TOKEN, Base
from zayka import config, core, store
from zayka.install import migrate, service, setup, voice
from zayka.modules import memory
from zayka.voice import MODEL, VAD

OLD = """
CREATE TABLE inbox(id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT UNIQUE, text TEXT, status TEXT DEFAULT 'new',
  shows INTEGER DEFAULT 0, nagged INTEGER DEFAULT 0, created REAL, shown_at REAL DEFAULT 0);
CREATE TABLE recs(file_id TEXT PRIMARY KEY, state TEXT, first_seen REAL);
CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE approvals(nonce TEXT PRIMARY KEY, inbox_id INTEGER, action TEXT, state TEXT, created REAL);
CREATE TABLE voices(ext_id TEXT PRIMARY KEY, file_id TEXT, source TEXT, state TEXT DEFAULT 'pending', first_seen REAL);
CREATE TABLE outbox(id INTEGER PRIMARY KEY, text TEXT);
CREATE TABLE reminders(id INTEGER PRIMARY KEY, due REAL, text TEXT);
CREATE TABLE signals(id INTEGER PRIMARY KEY, kind TEXT, key TEXT UNIQUE, chat TEXT, who TEXT, title TEXT, body TEXT,
  ts REAL, created REAL, state TEXT, unread INTEGER DEFAULT 1, what TEXT, why TEXT, step TEXT, sent REAL, fb TEXT);
INSERT INTO inbox(source,ext_id,text,status,created) VALUES('text','tg:1','a','done',1),('text','tg:2','b','new',2),
  ('text','tg:3','c','claimed',3),('sentry','sentry:4','d','new',4);
INSERT INTO recs VALUES('f1','done',1);
INSERT INTO voices VALUES('tg:9','file','voice','done',1);
INSERT INTO outbox(text) VALUES('<b>привет</b>');
INSERT INTO reminders(due,text) VALUES(9e9,'позвонить');
INSERT INTO signals(id,kind,key,state,fb) VALUES(9,'mail','mail:1:0','sent','полезно');
INSERT INTO signals(id,kind,key,state) VALUES(10,'mail','mail:1:1','asked'),(11,'mail','mail:1:2','sending'),(12,'chat','chat:1:1','told');
INSERT INTO kv VALUES('offset','55'),('plaud_since','777'),('sentry_mail','{"valid": "1", "top": 5}'),
  ('sentry_ok_почта','1.5'),('sentry_ok_Telegram','2.5'),('sentry_stale_почта','3'),('sentry_pause','0'),
  ('sentry_login_at','9'),('sentry_chat','{}'),('sentry_chat_at','9'),('watch','не-json');
"""


class Migrate(Base):
    def setUp(self):
        super().setUp()
        self.src = self.dir / "home/.config/plaud-bot"
        (self.src / "models").mkdir(parents=True)
        (self.src / "venv/bin").mkdir(parents=True)
        (self.src / "venv/bin/python").write_text("")
        (self.src / "env").write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nOWNER_ID=7\n")
        (self.src / "claude.json").write_text(json.dumps({"url": "https://example.com", "token": "g" * 20}))
        (self.src / "telegram.json").write_text('{"api_id": 1, "api_hash": "тайна"}')
        (self.src / "mail.json").write_text('{"email": "a@example.com", "password": "тайна"}')
        (self.src / "lock").write_text("")
        with closing(sqlite3.connect(self.src / "personal.session")) as con, con:
            con.execute("CREATE TABLE sessions(x)")
            con.execute("INSERT INTO sessions VALUES(1)")
        with closing(sqlite3.connect(self.src / "bot.db")) as con:
            con.executescript(OLD)
        name, body = VAD, b"vad"
        (self.src / "models" / name).write_bytes(body)
        (self.src / "models" / MODEL).write_bytes(b"bad")
        self.patch(mock.patch.dict(voice.MODELS, {name: ("", 3, hashlib.sha256(body).hexdigest())}))
        code = self.dir / "code/bot.py"
        code.parent.mkdir()
        code.write_text("import os\nVOICE_PROMPT = 'Имя, Город.'  # подсказка\nraise SystemExit('код не должен выполняться')\n")
        service.plist(service.OLD_LABEL).parent.mkdir(parents=True)
        service.plist(service.OLD_LABEL).write_bytes(plistlib.dumps({"ProgramArguments": ["python3", str(code), "run"]}))
        self.find = self.patch(mock.patch.object(setup.common, "find", return_value=None))
        self.before = self.prints()

    def prints(self):
        return {str(p): (p.read_bytes() if p.is_file() else None, p.stat().st_mode, p.stat().st_mtime_ns)
                for p in [self.src, *self.src.rglob("*")]}

    def rows(self, sql):
        with closing(sqlite3.connect(config.home() / "zayka.db")) as con:
            return con.execute(sql).fetchall()

    def test_dry_run_changes_nothing(self):
        code, out = self.run_main("migrate")
        self.assertEqual(code, 0, out)
        for part in ("только план", "удалять нельзя", "Кнопки под старыми", "signals 4"):
            self.assertIn(part, out)
        for hidden in (TOKEN, "g" * 20, "тайна", "позвонить"):
            self.assertNotIn(hidden, out)
        self.assertFalse(config.home().exists())
        self.assertEqual(self.prints(), self.before)

    def test_apply_and_repeat(self):
        code, out = self.run_main("migrate", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.prints(), self.before)
        self.assertEqual(config.secrets(), {"TELEGRAM_BOT_TOKEN": TOKEN, "OWNER_ID": 7,
                                            "GATEWAY_URL": "https://example.com", "GATEWAY_TOKEN": "g" * 20})
        cfg = config.load()
        self.assertEqual((cfg["brain"], cfg["brains"]["claude"]["auth"]), ("claude", "gateway"))
        self.assertEqual(cfg["voice"]["hint"], "Имя, Город.")
        self.assertEqual(cfg["modules"], {"places": {"enabled": True}, "history": {"enabled": True}, "memory": {"enabled": True}, "plaud": {"enabled": True},
                                          "inbox": {"enabled": True, "python": str(self.src / "venv/bin/python")}})
        for name in migrate.FILES:
            self.assertEqual((config.home() / "inbox" / name).stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(config.home() / "inbox/personal.session")) as con:
            self.assertEqual(con.execute("SELECT x FROM sessions").fetchall(), [(1,)])
        self.assertTrue((config.home() / "models" / VAD).exists())
        self.assertFalse((config.home() / "models" / MODEL).exists())
        self.check_db()
        # повторный запуск: ничего не задвоил и не затёр новое
        con = store.connect()
        with con:
            store.put(con, "offset", 99)
            con.execute("DELETE FROM reminders")
        con.close()
        (config.home() / "inbox/mail.json").write_text("новое")
        code, out = self.run_main("migrate", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.rows("SELECT v FROM kv WHERE k='offset'"), [("99",)])
        self.assertEqual(self.rows("SELECT * FROM reminders"), [])
        self.assertEqual((config.home() / "inbox/mail.json").read_text(), "новое")
        self.assertEqual(config.load(), cfg)

    def check_db(self):
        self.assertEqual(self.rows("SELECT ext_id,status FROM inbox ORDER BY id"),
                         [("tg:1", "done"), ("tg:2", "new"), ("tg:3", "running")])
        self.assertEqual(self.rows("SELECT * FROM plaud_recs"), [("f1", "done", 1.0)])
        self.assertEqual(self.rows("SELECT id,state FROM inbox_signals ORDER BY id"), [(9, "sent"), (10, "new"), (11, "sent"), (12, "told")])
        self.assertEqual(self.rows("SELECT due,text FROM reminders"), [(9e9, "позвонить")])
        self.assertEqual(self.rows("SELECT text,html FROM outbox"), [("<b>привет</b>", 1)])
        self.assertEqual(dict(self.rows("SELECT k,v FROM kv")), {
            "offset": "55", "plaud_since": "777", "inbox_mail": '{"valid": "1", "top": 5}', "inbox_ok_mail": "1.5",
            "inbox_ok_chat": "2.5", "inbox_stale_mail": "3", "inbox_pause": "0", "migrated": "true", "met": "true"})

    def test_refuses_while_old_bot_lives(self):
        with open(self.src / "lock") as f:  # замок держит другой процесс
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.run_main("migrate", "--apply")
        self.assertNotEqual(code, 0)
        self.assertFalse(config.home().exists())
        (self.state / service.OLD_LABEL).write_text("")  # служба загружена, хотя замка нет
        code, out = self.run_main("migrate", "--apply")
        self.assertNotEqual(code, 0)
        self.assertIn("ещё работает", out)
        self.assertIn("launchctl bootout", out)
        self.assertEqual(self.run_main("migrate")[0], 0)  # план показать можно
        self.assertFalse(config.home().exists())
        self.assertEqual(self.prints(), self.before)

    def test_refuses_while_new_one_runs(self):
        (self.state / service.LABEL).write_text("")
        self.assertIn("новая Зайка запущена", self.run_main("migrate", "--apply")[1])

    def note(self, name, text):
        folder = self.dir / "notes"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.md").write_text(f"---\nname: {name}\ndescription: {name}\n---\n\n{text}\n")
        return str(folder)

    def names(self):
        return {n.name for n in memory.notes()}

    def test_claude_notes(self):
        self.note("чай", "Без сахара.")
        self.note("голос", "Ответ отправляй командой `bot.py reply`.")
        folder = self.note("диалог", "На простое отвечай сразу `reply`.")
        out = self.run_main("migrate", "--memory", folder)[1]
        self.assertIn("не переносится: голос.md", out)
        self.assertIn("не переносится: диалог.md", out)
        self.assertFalse(config.home().exists())
        for n in (1, 0):  # второй раз не задваивает
            code, out = self.run_main("migrate", "--memory", folder, "--apply")
            self.assertEqual(code, 0, out)
            self.assertIn(f"Перенесено: {n}", out)
        self.assertEqual(self.names(), {"чай"})
        self.assertNotEqual(self.run_main("migrate", "--memory", str(self.dir / "нет"))[0], 0)

    def test_past_dialogs(self):
        folder = self.dir / "home/.claude/projects/-x-old"
        folder.mkdir(parents=True)
        old, new, other = (f"{c * 8}-1f2a-4b3c-8d4e-5f6a7b8c9d0e" for c in "abc")
        for n, (name, text) in enumerate(((old, "bot.py watch"), (new, "bot.py reply 5"), (other, "другое"))):
            (folder / f"{name}.jsonl").write_text(json.dumps({"text": text}) + "\n")
            os.utime(folder / f"{name}.jsonl", (n + 1, n + 1))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            self.assertNotEqual(self.run_main("migrate", "--history", str(self.dir))[0], 0)
            for _ in range(2):
                code, out = self.run_main("migrate", "--history", str(folder), "--apply")
                self.assertEqual(code, 0, out)
        note, = memory.notes()
        self.assertNotEqual(note.type, memory.RULE)
        self.assertLess(note.body.index(new), note.body.index(old))
        self.assertNotIn(other, note.body)

    def test_old_project_is_not_the_owners_project(self):
        project = self.dir / "home/.claude/projects/-x-old"
        (project / "memory").mkdir(parents=True)
        (project / "memory/голос.md").write_text("Ответ командой `bot.py reply`.")
        home = str(self.dir / "home")
        for name, cwd in (("a" * 8, "/x/old"), ("b" * 8, home)):  # домашнюю папку целиком не исключаем
            (project / f"{name}.jsonl").write_text(json.dumps({"cwd": cwd, "text": "bot.py watch"}) + "\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            code, out = self.run_main("migrate", "--memory", str(project / "memory"), "--history", str(project), "--apply")
        self.assertEqual(code, 0, out)
        mods = config.load()["modules"]
        self.assertEqual(mods["scout"], {"enabled": False, "exclude": ["/x/old"]})
        self.assertEqual(len(mods["memory"]["inherit_skip"]), 1)
        self.assertNotIn("wake", mods["plaud"])
        self.assertIn("Прежние записи не разбираю", out)

    def test_trial(self):
        """Проба идёт при живом старом боте и не трогает ничего, кроме своей папки."""
        (self.state / service.OLD_LABEL).write_text("")
        folder = self.note("чай", "Без сахара.")
        there = self.dir / "trial"
        with open(self.src / "lock") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.run_main("migrate", "--memory", folder, "--trial", str(there))
        self.assertEqual(code, 0, out)
        for part in ("напоминания: 1 и 1", "команды и сообщения: 3 и 3", "сигналы почты и чатов: 4 и 4",
                     "в Telegram: совпадает", "заметок в памяти: 1", "plaud"):
            self.assertIn(part, out)
        self.assertNotIn("позвонить", out)
        self.assertEqual(self.prints(), self.before)
        self.assertFalse(config.home().exists())
        self.assertEqual({c.split()[0] for c in (self.state / "calls").read_text().splitlines()}, {"print"})
        self.assertFalse((there / "secrets.json").exists() or (there / "inbox").exists())
        self.assertEqual(there.stat().st_mode & 0o777, 0o700)
        self.assertNotEqual(self.run_main("migrate", "--trial", str(there))[0], 0)  # папка уже не пустая
        self.assertNotEqual(self.run_main("migrate", "--trial", str(self.src / "x"))[0], 0)
        self.assertEqual(self.prints(), self.before)

    def test_images_only_with_codex(self):
        self.find.return_value = "/x/codex"
        self.run_main("migrate", "--apply")
        self.assertTrue(config.load()["modules"]["images"]["enabled"])

    def test_first_run_after_move(self):
        """Прогон ядра на перенесённой базе: одно напоминание, старые сообщения не запрашиваются заново."""
        with closing(sqlite3.connect(self.src / "bot.db")) as con, con:
            con.execute("INSERT INTO reminders(due,text) VALUES(5,'полить цветы')")
        before = self.prints()
        code, out = self.run_main("migrate", "--apply")
        self.assertEqual(code, 0, out)
        for part in ("zayka service stop", f"launchctl enable {service.domain()}/{service.OLD_LABEL}", "launchctl bootstrap"):
            self.assertIn(part, out)
        tg = mock.Mock()
        tg.call.return_value = []
        app, con = core.App(config.load(), tg, mock.Mock()), store.connect(getattr(core, "FILES", ""))
        self.addCleanup(con.close)
        app.telegram_step(con)
        self.assertEqual(tg.call.call_args.kwargs["offset"], 55)
        for _ in range(3):
            app.remind_step(con)
        app.recover(con)
        texts = [r[0] for r in con.execute("SELECT text FROM outbox")]
        self.assertEqual(sum("полить цветы" in t for t in texts), 1)
        self.assertEqual([r[0] for r in con.execute("SELECT text FROM reminders WHERE due>?", (time.time(),))], ["позвонить"])
        self.assertEqual(con.execute("SELECT status FROM inbox WHERE ext_id='tg:3'").fetchone()[0], "unsure")
        self.assertEqual(con.execute("SELECT fb FROM inbox_signals WHERE id=9").fetchone()[0], "полезно")
        self.assertEqual(self.prints(), before)

    def test_other_bot_keeps_its_own_offset(self):
        config.set_secrets(TELEGRAM_BOT_TOKEN="999999:" + "b" * 35, OWNER_ID=8)
        code, out = self.run_main("migrate", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(config.secrets()["OWNER_ID"], 8)
        self.assertEqual(self.rows("SELECT v FROM kv WHERE k IN ('offset','met')"), [])

    def test_interrupted_apply_can_be_repeated(self):
        with mock.patch.object(migrate, "move_config", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_main("migrate", "--apply")[0], 130)
        self.assertEqual(self.run_main("migrate", "--apply")[0], 0)
        self.assertEqual(config.load()["brains"]["claude"]["auth"], "gateway")
        self.check_db()

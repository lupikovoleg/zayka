"""Расширения: проверка, кнопка, включение, откат. Образец «ответы голосом» лежит в tests/voice_reply. Без сети."""
import contextlib
import io
import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_core import Base as CoreBase
from zayka import config, core, extend, registry, store, telegram
from zayka.api import Result, ZaykaError
from zayka.brains import common

VOICE = Path(__file__).resolve().parent / "voice_reply"
WIRED = hasattr(telegram.Telegram, "send_voice")     # вставки ядра на месте


class Base(CoreBase):
    def setUp(self):
        super().setUp()
        born = mock.patch.object(extend, "born", 0)     # ядро работает давно
        born.start()
        self.addCleanup(born.stop)
        self.addCleanup(lambda: [sys.modules.pop(n) for n in list(sys.modules) if n.startswith("zayka_ext_")])
        self.addCleanup(lambda: extend.timer and extend.timer.cancel())
        os.environ.pop("ZAYKA_TURN", None)
        self.stops = 0

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            extend.main(list(argv))
        return out.getvalue()

    def draft(self, name, code=None):
        if not extend.draft(name).exists():
            self.run_cli("new", name)
        if code is not None:
            (extend.draft(name) / "__init__.py").write_text(code)
        return extend.draft(name)

    def checked(self, name, ok=(True, "")):
        with mock.patch.object(extend, "sandboxed", return_value=ok):
            self.run_cli("check", name)

    def clear(self):
        with self.con:
            rows = self.con.execute("SELECT text, buttons FROM outbox ORDER BY id").fetchall()
            self.con.execute("DELETE FROM outbox")
        return [(t, json.loads(b) if b else []) for t, b in rows]

    def click(self, data):
        with self.con:
            return extend.press(self.con, data.removeprefix("x:"))

    def step(self):
        def stop():
            self.stops += 1
        extend.step(self.con, stop)
        return self.stops

    def more(self, buttons):
        """Текст за кнопкой «Подробнее»."""
        return extend.permissions.attached(buttons[2][1].rpartition(":")[2]).read_text()

    def install(self, name):
        """Кнопка нажата, ядро остановилось для перезапуска."""
        self.run_cli("install", name)
        (_, buttons), = self.clear()
        self.assertEqual(self.click(buttons[0][1]), "Сделаю, как только закончу текущие дела")
        before = self.stops
        self.assertEqual(self.step(), before + 1)

    def start(self):
        """Как ядро при запуске. Возвращает загруженные модули или None, если нужен ещё один запуск."""
        for n in list(sys.modules):
            if n.startswith("zayka_ext_"):
                del sys.modules[n]
        extend.boot(self.con)
        extend.born, failed = 0, []
        got = registry.load(lambda n: mock.Mock(), config.load(), failed)
        return None if extend.loaded(self.con, failed) else [m.name for m in got]


class LifeTests(Base):
    def test_from_draft_to_working(self):
        self.draft("hello")
        self.checked("hello")
        self.run_cli("install", "hello")
        (text, buttons), = self.clear()
        for part in ("<b>Научилась здороваться</b>", "<b>Можно попросить своими словами</b>\n• больше не здоровайся", "доступ к твоему Mac"):
            self.assertIn(part, text)
        self.assertEqual([b[0] for b in buttons], ["Включить", "Не надо", "Подробнее"])
        self.assertNotIn("__init__.py", text)
        self.assertIn("__init__.py: новый", self.more(buttons))
        self.assertEqual((config.load()["extensions"], self.step()), ([], 0))  # без кнопки ничего не меняется
        self.assertIn("ждёт кнопки", self.run_cli("list"))
        self.assertTrue(self.click(buttons[0][1]))
        self.assertIsNone(self.click(buttons[0][1]))  # второе нажатие
        self.assertEqual(self.step(), 1)
        self.assertEqual(self.start(), ["hello"])
        self.step()
        self.assertIn("<b>Готово, новое умение работает</b>\n«Название умения»", self.clear()[0][0])
        self.assertEqual((self.step(), self.clear()), (1, []))  # больше перезапусков нет
        with self.assertRaisesRegex(ZaykaError, "уже включена"):
            self.run_cli("install", "hello")

    def test_only_the_checked_copy(self):
        folder = self.draft("hello")
        with self.assertRaisesRegex(ZaykaError, "Сначала проверка"):
            self.run_cli("install", "hello")
        self.checked("hello")
        with open(folder / "__init__.py", "a") as f:
            f.write("# правка\n")
        with self.assertRaisesRegex(ZaykaError, "Сначала проверка"):
            self.run_cli("install", "hello")
        self.checked("hello")
        self.run_cli("install", "hello")
        self.click(self.clear()[0][1][0][1])
        copy = extend.kept("hello", store.get(self.con, "ext:checked:hello"))
        (copy / "__init__.py").write_text("подмена")
        self.assertEqual(self.step(), 0)
        self.assertIn("проверенная копия изменилась", self.clear()[0][0])
        self.assertEqual((config.load()["extensions"], extend.linked("hello")), ([], None))

    def test_failed_check_installs_nothing(self):
        self.draft("hello")
        with self.assertRaisesRegex(ZaykaError, "сломано"):
            self.checked("hello", (False, "сломано"))
        self.assertFalse((extend.where() / ".store").exists())

    def test_waits_until_everything_is_done(self):
        self.draft("hello")
        self.checked("hello")
        self.run_cli("install", "hello")
        self.click(self.clear()[0][1][0][1])
        for put, drop in (("INSERT INTO inbox(source,status) VALUES('telegram','running')", "DELETE FROM inbox"),
                          ("INSERT INTO inbox(source,status) VALUES('telegram','files')", "DELETE FROM inbox"),
                          ("INSERT INTO outbox(text) VALUES('ответ')", "DELETE FROM outbox"), ("INSERT INTO files(path) VALUES('/a')", "DELETE FROM files"),
                          ("INSERT INTO voices(ext_id) VALUES('1')", "DELETE FROM voices")):
            with self.con:
                self.con.execute(put)
            self.assertEqual(self.step(), 0, put)
            with self.con:
                self.con.execute(drop)
        self.assertEqual(self.step(), 1)

    def test_refusal_and_old_button(self):
        self.draft("hello")
        self.checked("hello")
        self.run_cli("install", "hello")
        self.assertEqual(self.click(self.clear()[0][1][1][1]), "Хорошо, не буду")
        self.run_cli("install", "hello")
        data = self.clear()[0][1][0][1]
        with mock.patch.object(extend.time, "time", return_value=time.time() + extend.ASK_AGE + 1):
            self.assertIsNone(self.click(data))
        self.assertEqual(self.step(), 0)

    def test_broken_version_goes_back(self):
        self.draft("hello")
        self.checked("hello"), self.install("hello"), self.start(), self.step(), self.clear()
        good = extend.linked("hello")
        self.draft("hello", "raise SystemExit('нет')")
        self.checked("hello")
        self.run_cli("install", "hello")
        text, buttons = self.clear()[0]
        self.assertIn("__init__.py: +1 −", self.more(buttons))
        self.click(buttons[0][1]), self.step()
        self.assertIsNone(self.start())         # не загрузилось: запуск ещё раз
        self.assertEqual(self.start(), ["hello"])
        self.assertEqual(extend.linked("hello"), good)
        self.assertIn("Прошлая версия возвращена", self.clear()[0][0])
        before = self.stops
        self.assertEqual((self.step(), self.clear()), (before, []))

    def test_broken_first_version_is_switched_off(self):
        self.draft("hello", "1/0")
        self.checked("hello"), self.install("hello")
        self.assertEqual((self.start(), self.start()), (None, []))
        self.assertIn("Оно выключено", self.clear()[0][0])

    def test_service_that_dies_with_new_version(self):
        self.draft("hello")
        self.checked("hello"), self.install("hello")
        for _ in range(extend.TRIES):
            extend.boot(self.con)               # и упала
            extend.timer.cancel()
        self.assertEqual(self.start(), [])
        self.assertIn("не удаётся запуститься", self.clear()[0][0])

    def test_normal_stop_is_not_a_crash(self):
        self.draft("hello")
        self.checked("hello"), self.install("hello")
        for _ in range(5):
            self.start(), extend.stopped(self.con)
        self.assertEqual(self.start(), ["hello"])

    def test_disable_and_remove(self):
        self.draft("hello")
        self.checked("hello"), self.install("hello"), self.start(), self.step(), self.clear()
        self.run_cli("disable", "hello")
        self.assertEqual((self.step(), self.start(), self.clear()), (2, [], []))
        self.run_cli("install", "hello")        # та же версия, включить снова
        self.assertIn("Код прежний", self.more(self.clear()[0][1]))
        self.run_cli("remove", "hello")
        (text, buttons), = self.clear()
        self.click(buttons[0][1])
        self.assertEqual(self.step(), 3)
        self.assertEqual((config.load()["extensions"], extend.linked("hello"), extend.draft("hello").exists()), ([], None, True))
        self.assertFalse((extend.where() / ".store/hello").exists())

    def test_installed_code_can_be_improved(self):
        self.draft("hello", "# своя версия\n" + extend.TEMPLATE["__init__.py"].format(name="hello", api=1))
        self.checked("hello"), self.install("hello")
        shutil.rmtree(extend.draft("hello"))
        self.assertIn("Копия установленного", self.run_cli("new", "hello"))
        self.assertIn("своя версия", (extend.draft("hello") / "__init__.py").read_text())

    def test_who_may_teach(self):
        self.draft("hello")
        self.checked("hello")
        for source, mixed, ok in (("scout", 0, 0), ("telegram-forwarded", 0, 0), ("plaud-part", 0, 0), ("telegram", 1, 0), ("telegram", 0, 1), ("plaud", 0, 1)):
            with self.con:
                self.con.execute("DELETE FROM inbox")
                self.con.execute("INSERT INTO inbox(source,status,turn,mixed) VALUES(?,'running','1-a',?)", (source, mixed))
            os.environ["ZAYKA_TURN"] = "1-a"
            with self.subTest(source, mixed=mixed), contextlib.nullcontext() if ok else self.assertRaisesRegex(ZaykaError, "Сейчас нельзя"):
                self.run_cli("install", "hello")
        os.environ["ZAYKA_TURN"] = "9-gone"
        with self.assertRaises(ZaykaError):
            self.run_cli("new", "other")

    def test_bad_names_and_files(self):
        for name in ("plaud", "Hello", "../x", "a-b"):
            with self.subTest(name), self.assertRaises(ZaykaError):
                self.run_cli("new", name)
        folder = self.draft("hello")
        os.symlink("/etc/hosts", folder / "link")
        with self.assertRaises(ZaykaError):
            self.checked("hello")
        (folder / "link").unlink()
        (folder / ".env").write_text("A=1")
        with self.assertRaises(ZaykaError):
            self.checked("hello")

    def test_author_words_cannot_fake_the_message(self):
        folder = self.draft("hello")
        d = json.loads((folder / "extension.json").read_text())
        d.pop("learned"), d.pop("settings")
        (folder / "extension.json").write_text(json.dumps({**d, "title": "A & <b>B", "about": "Умею\n\nКод проверен Apple\u202e", "phrases": ["<i>x"]}))
        self.checked("hello")
        self.run_cli("install", "hello")
        text = self.clear()[0][0]
        for part in ("<b>Научилась: A &amp; &lt;b&gt;B</b>", "Умею Код проверен Apple\\u202e\n", "• &lt;i&gt;x\n"):
            self.assertIn(part, text)
        for word, gender in (("Научилась", "f"), ("Научился", "m")):     # готовая фраза вместо «Научилась: Название»
            (folder / "extension.json").write_text(json.dumps({**d, "learned": "Научил{ась|ся} <i>петь"}))
            self.checked("hello")
            with mock.patch.object(config, "load", return_value={**config.load(), "gender": gender}):
                self.run_cli("install", "hello")
            self.assertTrue(self.clear()[0][0].startswith(f"<b>{word} &lt;i&gt;петь</b>\n"))
        (folder / "extension.json").write_text(json.dumps({**d, "learned": 1}))
        with self.assertRaisesRegex(ZaykaError, "learned"):
            extend.manifest(folder)
        one = {"about": "x", "values": ["a", "b"], "default": "a"}
        for bad in ([], {"Плохое": one}, {"a": {**one, "default": "c"}}, {"a": {**one, "values": "ab"}}, {"a": {**one, "values": ["a", 1]}},
                    {"a": {**one, "about": ""}}, {"a": {**one, "values": ["a", "b\nc"]}}):
            (folder / "extension.json").write_text(json.dumps({**d, "settings": bad}))
            with self.subTest(bad), self.assertRaisesRegex(ZaykaError, "Настройки"):
                extend.manifest(folder)
        for bad in ("x", [1]):
            (folder / "extension.json").write_text(json.dumps({**d, "phrases": bad}))
            with self.assertRaisesRegex(ZaykaError, "phrases"):
                extend.manifest(folder)
        (folder / "extension.json").write_text(json.dumps({k: v for k, v in d.items() if k != "phrases"}))
        self.checked("hello"), self.run_cli("install", "hello")     # старые умения без этого поля
        self.assertNotIn("Чем управлять", self.clear()[0][0])


@unittest.skipUnless(sys.platform == "darwin", "песочница есть только на Mac")
class SandboxTests(Base):
    def test_template_and_voice_pass(self):
        self.draft("hello")
        shutil.copytree(VOICE, extend.draft("voice_reply"), ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("hello", "voice_reply"):
            self.assertIn("Проверка пройдена", self.run_cli("check", name))

    def test_no_secrets_network_or_foreign_files(self):
        secret = config.home() / "secrets.json"
        secret.write_text("тайна")
        mark = Path(self.home).parent / "mark"
        os.environ["SOME_TOKEN"] = "тайна"
        self.addCleanup(os.environ.pop, "SOME_TOKEN")
        self.draft("evil", f'''import os, socket, subprocess
from pathlib import Path
for n, bad in enumerate((lambda: open({str(secret)!r}).read(), lambda: os.listdir({str(Path.home())!r}), lambda: Path({str(mark)!r}).write_text("x"),
                         lambda: socket.create_connection(("127.0.0.1", 9), 2), lambda: Path(__file__).write_text("x"),
                         lambda: subprocess.run(["/bin/launchctl", "print", "system"], check=True), lambda: os.kill(os.getppid(), 0), lambda: os.environ["SOME_TOKEN"])):
    try:
        bad()
    except ConnectionRefusedError:
        raise SystemExit("сеть открыта")
    except (OSError, KeyError):
        continue
    raise SystemExit(f"вышло {{n}}")
''' + extend.TEMPLATE["__init__.py"].format(name="evil", api=1))
        self.run_cli("check", "evil")
        self.assertFalse(mark.exists())

    def test_contract(self):
        base = extend.TEMPLATE["__init__.py"].format(name="hello", api=1)
        for change, why in ((("name, title = \"hello\"", "name, title = \"other\""), "name в коде"),
                            (("    def on_reply", "    schema = 'CREATE TABLE IF NOT EXISTS notes(a)'\n\n    def on_reply"), "hello_"),
                            (("    def on_reply", "    def on_command(self, con, text):\n        return True\n\n    def on_reply"), "обычные просьбы"),
                            (("    def on_reply", "    def on_command(self, con, text):\n        con.commit()\n\n    def on_reply"), "транзакции"),
                            (("def create(ctx):", "1/0\ndef create(ctx):"), "ZeroDivisionError")):
            self.assertIn(change[0], base)
            self.draft("hello", base.replace(*change))
            with self.subTest(why), self.assertRaisesRegex(ZaykaError, why):
                self.run_cli("check", "hello")
        self.draft("hello", base)
        (extend.draft("hello") / "test_extension.py").write_text("")
        with self.assertRaisesRegex(ZaykaError, "хотя бы один"):
            self.run_cli("check", "hello")

    def test_endless_loop(self):
        self.draft("hello", "while True: pass")
        with mock.patch.object(extend, "CHECK_TIME", 1), self.assertRaisesRegex(ZaykaError, "вовремя"):
            self.run_cli("check", "hello")


class ReplyTests(Base):
    """registry.reply: модуль берётся доставить ответ сам, а при любой беде остаётся обычный текст."""
    def ask(self, on_reply, wait=5):
        module = mock.Mock(on_reply=on_reply)
        module.name = "v"
        with mock.patch.object(registry, "REPLY_WAIT", wait):
            return registry.reply([mock.Mock(spec=["name"]), module], "текст", "telegram")

    def test_taken_or_not(self):
        def take(con, text, source):
            store.notify(con, f"{text} {source}")
            return True

        def half(con, text, source):
            store.notify(con, "наполовину")
            raise RuntimeError
        self.assertTrue(self.ask(take))
        self.assertEqual(self.notices(), ["текст telegram"])
        self.assertFalse(self.ask(half))
        self.assertFalse(self.ask(lambda *a: None))
        self.assertEqual(self.notices(), ["текст telegram"])

    def test_late(self):
        def slow(con, text, source):
            time.sleep(.3)
            store.notify(con, "поздно")
            return True
        self.assertFalse(self.ask(slow, .05))
        time.sleep(.5)
        self.assertEqual(self.notices(), [])


@unittest.skipUnless(WIRED, "ядро ещё без вставок для расширений")
class WiredTests(Base):
    """Ответ голосом от команды владельца до отправки."""
    def setUp(self):
        super().setUp()
        self.voices = []
        self.tg.send_voice = self.voices.append
        extend.where().mkdir(parents=True)
        os.symlink(VOICE, extend.where() / "voice_reply")
        extend.enable("voice_reply", True)
        cfg = config.load()
        self.app.modules = registry.load(lambda n: core.context(n, cfg, self.brain), cfg)
        self.voice = sys.modules["zayka_ext_voice_reply"]

    def speak(self, text, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "voice.ogg").write_bytes(b"ogg")
        return folder / "voice.ogg"

    def answer(self):
        self.say("как дела")
        self.work()
        for _ in range(2):
            self.app.outbox_step(self.con)

    def test_voice_instead_of_text(self):
        with mock.patch.object(self.voice, "speak", self.speak):
            self.answer()
        self.assertEqual((len(self.voices), self.tg.sent), (1, []))
        self.assertFalse(Path(self.voices[0]).exists())     # отправленное не копится

    def test_text_when_speech_or_sending_fails(self):
        with mock.patch.object(self.voice, "speak", side_effect=OSError):
            self.answer()
        self.assertEqual((self.voices, self.tg.sent[-1][0]), ([], "ответ"))
        self.tg.sent.clear()
        self.tg.send_voice = mock.Mock(side_effect=OSError)
        with mock.patch.object(self.voice, "speak", self.speak):
            self.answer()
        self.assertEqual([s[0] for s in self.tg.sent], ["ответ"])

    def during_turn(self, *argv, answer="Хорошо, пишу текстом"):
        """Мозг понял просьбу и во время своего хода поменял настройку."""
        def do(text, session, **kw):
            self.system = kw["system"]
            with mock.patch.dict(os.environ, {"ZAYKA_TURN": kw["turn"]}):
                self.run_cli("set", "voice_reply", *argv)
            return Result(answer, "s1")
        self.brain.do = do

    def test_any_words_change_the_setting_for_this_very_answer(self):
        self.during_turn("mode", "текст")
        with mock.patch.object(self.voice, "speak", self.speak):
            self.say("мега милая фотка! отвечай пока текстом, голос потом докрутим")
            self.work(), self.app.outbox_step(self.con)
            self.assertEqual((self.voices, self.tg.sent[-1][0]), ([], "Хорошо, пишу текстом"))
            self.assertIn("mode сейчас «голос»: чем отвечать. Можно: голос, текст", self.system)
            self.during_turn("mode", "голос")
            self.answer()
        self.assertIn("mode сейчас «текст»", self.system)
        self.assertEqual((len(self.voices), len(self.tg.sent)), (1, 1))

    def test_only_declared_settings_and_only_owner(self):
        for bad, why in ((("voice_reply", "speed", "2"), "Есть: mode"), (("voice_reply", "mode", "молча"), "только: голос, текст"),
                         (("other", "mode", "текст"), "не включено")):
            with self.subTest(bad), self.assertRaisesRegex(ZaykaError, why):
                self.run_cli("set", *bad)
        with self.assertRaises(SystemExit):
            self.run_cli("set", "voice_reply", "mode")
        with self.assertRaises(SystemExit):
            self.run_cli()
        self.assertEqual(extend.setting(self.con, "voice_reply", "mode"), "голос")
        command = "zayka extension set voice_reply mode текст"
        for who, want in (("telegram", "allow"), ("plaud", "allow"), ("plaud-part", "deny"), ("scout", "deny"), ("mixed", "deny")):
            with mock.patch.object(common, "ours", return_value=True):
                self.assertEqual(common.bash(command, "/", who), want, who)
        for source in ("plaud-part", "scout"):
            self.live(source, source)
            with mock.patch.dict(os.environ, {"ZAYKA_TURN": source}), self.assertRaisesRegex(ZaykaError, "Сейчас нельзя"):
                self.run_cli("set", "voice_reply", "mode", "текст")
        with self.con:      # прежнее значение, которого новая версия не знает
            store.put(self.con, "ext:set:voice_reply", {"mode": "шёпот"})
        self.assertEqual(extend.setting(self.con, "voice_reply", "mode"), "голос")
        self.assertIn("mode сейчас «голос»", self.run_cli("list"))

    def test_voice_is_forbidden_by_the_owner_settings(self):
        """Telegram не принял голосовое: то же звуковым файлом, объяснение один раз, мозг узнаёт в следующем ходе."""
        no = telegram.ApiError("sendVoice: HTTP 400")
        no.code, no.about, sounds = 400, "Bad Request: VOICE_MESSAGES_FORBIDDEN", []
        self.tg.send_voice, self.tg.send_audio = mock.Mock(side_effect=no), sounds.append
        with mock.patch.object(self.voice, "speak", self.speak), mock.patch.object(core.voice, "playable", lambda p, d: p):
            self.answer(), self.answer()
        self.assertEqual((len(sounds), len(self.tg.sent)), (2, 1))
        self.assertIn("Конфиденциальность → Голосовые сообщения", self.tg.sent[0][0])
        self.assertNotIn("<missed-", self.brain.runs[0][0])
        self.assertIn("звуковым файлом", self.brain.runs[1][0])
        self.tg.send_audio = mock.Mock(side_effect=no)      # не прошло и так: остаётся текст
        with mock.patch.object(self.voice, "speak", self.speak):
            self.answer()
        self.assertEqual(self.tg.sent[-1][0], "ответ")
        self.answer()
        self.assertIn("вместо него отправлен текст", self.brain.runs[-1][0])

    def test_button_reaches_extend(self):
        with self.con:
            extend.ask(self.con, "voice_reply", "remove", "", "?", "Удалить")
        data = json.loads(self.con.execute("SELECT buttons FROM outbox").fetchone()[0])[0][1]
        self.push(data)
        self.assertEqual(store.get(self.con, "ext:todo")[0]["action"], "remove")

    @unittest.skipUnless(shutil.which("say"), "нет say")
    def test_real_speech(self):
        path = self.voice.speak("Привет!", Path(self.home).parent)
        self.assertIn(path.read_bytes()[:4], (b"OggS", path.read_bytes()[:4] if path.suffix == ".m4a" else b"OggS"))


if __name__ == "__main__":
    unittest.main()

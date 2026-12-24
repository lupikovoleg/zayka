"""Мозг Codex с поддельным app-server."""
import base64
import json
import os
import shlex
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from zayka import persona, store
from zayka.api import NotLoggedIn, ZaykaError
from zayka.brains import Cancelled, codex, common, create

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_brain_fakes import Base, unittest  # noqa: E402


class CodexTest(Base):
    def brain(self, **cfg):
        return create("codex", {"sandbox": "read-only", **cfg}, {"TELEGRAM_BOT_TOKEN": "tg-secret"})

    def sent(self, method=None):
        got = [json.loads(x) for x in self.log.read_text().splitlines()]
        return [m["params"] for m in got if m.get("method") == method] if method else \
            {m["id"]: m.get("result", m.get("error")) for m in got if "method" not in m}

    def test_run_and_resume(self):
        b = self.brain(model="gpt")
        r = self.go(b)
        self.assertEqual((r.text, r.session_id, r.tokens), ("привет", "t1", 7))
        opts = self.sent("thread/start")[0]
        self.assertEqual([opts[k] for k in ("approvalPolicy", "approvalsReviewer", "sandbox", "model")],
                         ["untrusted", "user", "read-only", "gpt"])
        self.assertTrue(opts["developerInstructions"].startswith("Ты Зайка"))
        self.go(b, sid="t1")
        self.assertFalse(self.sent("thread/inject_items"))      # инструкции те же
        self.go(b, sid="t1", system="Новое")
        self.assertIn("Новое", json.dumps(self.sent("thread/inject_items"), ensure_ascii=False))
        self.assertEqual(self.sent("thread/resume")[0]["threadId"], "t1")
        for p in self.sent("thread/start") + self.sent("thread/resume"):    # память у Зайки своя
            self.assertIs(p["config"]["features.memories"], False)
        self.assertEqual(self.go(b, "я" * 500_000).text, "500000")

    def test_correction_goes_into_the_running_turn(self):
        for mode, left in (("steer", 0), ("late steer", 1)):
            with self.subTest(mode):
                self.live("7-abc")
                con = store.connect()
                self.assertTrue(store.correct(con, "без марта"))
                self.mode(mode)
                r = self.go(self.brain(), turn="7-abc")
                p = self.sent("turn/steer")[-1]
                self.assertEqual((p["threadId"], p["expectedTurnId"]), ("t1", "u1"))
                self.assertIn(f"<owner-{store.owner_mark(con)}>\nбез марта\n", r.text if left == 0 else p["input"][0]["text"])
                self.assertEqual(con.execute("SELECT count(*) FROM corrections WHERE NOT given").fetchone()[0], left)
                with con:
                    con.execute("DELETE FROM corrections"), con.execute("DELETE FROM inbox")
                con.close()

    def test_same_action_once(self):
        self.mode("twice")
        asks = []
        self.go(self.brain(), ask=lambda a: asks.append(a) or ("yes" if a.body == "touch a" else "expired"))
        self.assertEqual([a.body for a in asks], ["touch a", "rm b"])
        self.assertEqual(asks[0].act, ("bash", "touch a"))      # «в этом деле» предлагает ядро, и только для обычных команд
        self.assertEqual(asks[0].key, "i1")
        self.assertNotEqual(asks[1].key, "i1")
        self.assertEqual([self.sent()[i]["decision"] for i in "abc"], ["accept", "accept", "decline"])

    def test_broken_ask_is_refusal(self):
        self.mode("twice")
        self.go(self.brain(), ask=lambda a: 1 / 0)
        self.assertEqual({self.sent()[i]["decision"] for i in "abc"}, {"decline"})

    def test_file_change(self):
        self.mode("file")
        asks = []
        self.go(self.brain(), ask=lambda a: asks.append(a) or "yes")
        self.assertEqual([(a.tool, a.body) for a in asks], [("Изменение файлов", "Создать /w/n.txt\n+привет")])
        self.assertEqual(asks[0].act, ())
        self.assertEqual([self.sent()[i]["decision"] for i in "ab"], ["accept", "decline"])

    def test_other_requests_refused(self):
        self.mode("others")
        self.go(self.brain(), ask=lambda a: self.fail("не должны спрашивать"))
        s = self.sent()
        self.assertEqual(s["o0"]["permissions"], {})
        self.assertEqual(s["o1"], {"answers": {}})
        self.assertEqual(s["o2"]["action"], "decline")
        self.assertIs(s["o3"]["success"], False)
        self.assertIn("denied", s["o4"]["decision"])
        self.assertIn("denied", s["o5"]["decision"])
        self.assertEqual({s["o6"]["code"], s["o7"]["code"]}, {-32601})

    def test_waiting_owner(self):
        """Пока владелец думает, предел хода стоит, а отмена работает."""
        self.mode("twice")
        with mock.patch.object(codex.Server.__init__, "__defaults__", (None, lambda: False, 0.5, "")):
            self.assertEqual(self.go(self.brain(), ask=lambda a: time.sleep(0.3) or "yes").text, "привет")
        asked, free = threading.Event(), threading.Event()
        self.addCleanup(free.set)
        start = time.monotonic()
        with self.assertRaises(Cancelled), mock.patch.object(codex, "FAREWELL", 0.1):
            self.go(self.brain(), ask=lambda a: asked.set() or free.wait(60) or "no", cancelled=asked.is_set)
        self.assertLess(time.monotonic() - start, 8)

    def test_think(self):
        r = self.brain().think("письмо", system="Разбери")
        self.assertEqual((r.text, r.session_id, r.tokens), ("письмо", None, 7))
        opts = self.sent("thread/start")[0]
        self.assertEqual((opts["ephemeral"], opts["config"]["permissions"]["zayka"]["extends"], opts["baseInstructions"]),
                         (True, ":read-only", "Разбери"))
        self.assertIs(opts["config"]["features.shell_tool"], False)
        self.assertEqual(opts["config"]["permissions"]["zayka"]["filesystem"][str(Path.home())], "deny")
        self.assertEqual(opts["config"]["mcp_servers"], {"mail": {"enabled": False}})
        self.mode("list")
        self.assertEqual(self.brain().think("x", system="").text, "x")
        self.mode("tool")
        with self.assertRaisesRegex(ZaykaError, "инструмент"):
            self.brain().think("x", system="")
        self.mode("twice")
        self.brain().think("x", system="")
        self.assertEqual({self.sent()[i]["decision"] for i in "abc"}, {"decline"})

    def test_think_images(self):
        gif = b"GIF89a1"
        self.assertEqual(self.brain().think("что тут?", system="", images=[gif, b"RIFF1234WEBP"]).text, "что тут?")
        said, *pics = self.sent("turn/start")[0]["input"]
        self.assertEqual(said, {"type": "text", "text": "что тут?"})
        self.assertEqual(pics[0], {"type": "image", "url": "data:image/gif;base64," + base64.b64encode(gif).decode()})
        self.assertTrue(pics[1]["url"].startswith("data:image/webp;"))
        config = self.sent("thread/start")[0]["config"]
        self.assertEqual(config["permissions"]["zayka"]["filesystem"][str(Path.home())], "deny")
        self.assertIs(config["features.view_image"], False)
        self.mode("tool")
        with self.assertRaisesRegex(ZaykaError, "инструмент"):
            self.brain().think("x", system="", images=[gif])
        self.mode("")
        self.log.unlink()
        with self.assertRaisesRegex(ZaykaError, "PNG"):
            self.brain().think("x", system="", images=[b"/etc/passwd"])
        self.assertFalse(self.log.exists())

    def test_think_needs_profile(self):
        self.mode("old")
        with self.assertRaisesRegex(ZaykaError, "запрет чтения"):
            self.brain().think("x", system="")
        self.assertFalse(self.sent("turn/start"))

    def test_think_model(self):
        for cfg, run, think in (({"model": "big", "think_model": "small"}, "big", "small"),
                                ({"model": "big", "think_model": ""}, "big", "big"), ({}, None, None)):
            self.log.unlink(missing_ok=True)
            self.go(self.brain(**cfg))
            self.brain(**cfg).think("x", system="")
            self.assertEqual([p.get("model") for p in self.sent("thread/start")], [run, think])

    def test_own_command_unasked(self):
        self.mode("cmd")
        for tail, asked in (("remind '2030-01-01 10:00' хлеб", 0), ('remind now "$HOME"', 1)):
            os.environ["FAKE_CMD"] = shlex.join(["/bin/zsh", "-lc", f"{persona.cli_command()} {tail}"])
            self.log.unlink(missing_ok=True)
            asks = []
            self.go(self.brain(sandbox="workspace-write"), ask=lambda a: asks.append(a) or "no")
            self.assertEqual(len(asks), asked)
            self.assertEqual(self.sent()["a"]["decision"], "decline" if asked else "accept")
        opts = self.sent("thread/start")[0]     # команда выходит из песочницы сама, папка с секретами в неё не входит
        self.assertIn("require_escalated", opts["developerInstructions"])
        self.assertNotIn(str(self.dir / "home"), json.dumps(opts))

    def test_scout_and_recorded_words(self):
        """Сторожу отказ без вопроса. Слова из середины записи: чтение свободно, запись закрыта и в рабочей папке."""
        self.mode("cmd")
        self.live("1-a", "scout"), self.live("2-b", "plaud-part"), self.live("3-c")
        for turn, cmd, asked, answer, box in (("1-a", "touch x", 0, "decline", "read-only"), ("1-a", "ls", 0, "accept", "read-only"),
                                              ("2-b", "touch x", 1, "accept", "read-only"), ("2-b", "ls", 0, "accept", "read-only"),
                                              ("3-c", "touch x", 1, "accept", "workspace-write")):
            os.environ["FAKE_CMD"] = shlex.join(["/bin/zsh", "-lc", cmd])
            self.log.unlink(missing_ok=True)
            asks = []
            with self.subTest(turn=turn, cmd=cmd), mock.patch.object(common.safe, "free", return_value=True):
                self.go(self.brain(sandbox="workspace-write"), ask=lambda a: asks.append(a) or "yes", turn=turn)
                self.assertEqual((len(asks), self.sent()["a"]["decision"], self.sent("thread/start")[0]["sandbox"]), (asked, answer, box))

    def test_personal_things_are_off(self):
        self.go(self.brain(effort="high"))
        conf = self.sent("thread/start")[0]["config"]
        self.assertEqual((conf["mcp_servers"], conf["features.hooks"], conf["features.apps"], conf["model_reasoning_effort"]),
                         ({"mail": {"enabled": False}}, False, False, "high"))
        self.log.unlink()
        self.go(self.brain(personal=True))
        conf = self.sent("thread/start")[0]["config"]
        self.assertEqual(("mcp_servers" in conf, conf["features.hooks"]), (False, False))

    def test_personal_rules_never_apply(self):
        """Правила allow из ~/.codex/rules выполняли бы команды без вопроса: Codex получает папку без них."""
        mine = self.dir / "codex-home"
        (mine / "rules").mkdir(parents=True)
        self.assertIsNone(self.brain().home())
        (mine / "rules/default.rules").write_text("prefix_rule(pattern=['rm'])")
        with self.assertRaisesRegex(ZaykaError, "правила"):
            self.go(self.brain(personal=True))
        (mine / "auth.json").write_text("{}")
        home = Path(self.brain().home())
        self.assertEqual(sorted(os.listdir(home)), ["auth.json", "config.toml"])
        self.assertEqual(os.readlink(home / "auth.json"), str(mine / "auth.json"))
        self.assertEqual(self.go(self.brain()).text, "привет")
        # Codex обновил вход и заменил ссылку файлом: новый вход не теряется, а старый не возвращается.
        for new, age, want in (("новый", 0, "новый"), ("старый", 1000, "новый")):
            (home / "auth.json").unlink()
            (home / "auth.json").write_text(new)
            os.utime(home / "auth.json", (time.time() - age,) * 2)
            if not age:
                os.utime(mine / "auth.json", (time.time() - 500,) * 2)
            self.brain().home()
            self.assertEqual(((mine / "auth.json").read_text(), (home / "auth.json").is_symlink()), (want, True))
        self.assertEqual((home / "auth.old.json").read_text(), "старый")

    def test_errors(self):
        for mode, kind in (("out", NotLoggedIn), ({"codexErrorInfo": "unauthorized", "message": "СЕКРЕТ"}, NotLoggedIn),
                           ({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}}, "message": ""}, NotLoggedIn),
                           ({"codexErrorInfo": "other", "message": "СЕКРЕТ unauthorized"}, ZaykaError),
                           ("lost", ZaykaError), ("locked", ZaykaError), ("die", ZaykaError)):
            self.mode(mode)
            with self.subTest(mode), self.assertRaises(ZaykaError) as e:
                self.go(self.brain(), sid="t1")
            self.assertIs(type(e.exception), kind)
            self.assertNotIn("СЕКРЕТ", str(e.exception))
            # повторить команду можно, только когда ход точно не начинался
            self.assertIs(getattr(e.exception, "session_lost", False), mode == "lost")

    def test_cancel_and_check(self):
        self.stops(self.brain())
        self.mode("")
        self.assertIn("plus", self.brain().check())
        self.assertNotIn("СЕКРЕТ", self.brain().check())


if __name__ == "__main__":
    unittest.main()

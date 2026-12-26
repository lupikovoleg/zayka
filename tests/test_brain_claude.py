"""Мозг Claude с поддельной программой."""
import base64
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

from zayka.api import Limit, NotLoggedIn, ZaykaError
from zayka.brains import common, create

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_brain_fakes import Base, unittest  # noqa: E402


class ClaudeTest(Base):
    def brain(self, auth="login", **cfg):
        return create("claude", {"auth": auth, **cfg}, {
            "TELEGRAM_BOT_TOKEN": "tg-secret", "OWNER_ID": 1, "ANTHROPIC_API_KEY": "api-key", "GATEWAY_URL": "http://gw", "GATEWAY_TOKEN": "gw-token"})

    def seen(self):
        return json.loads(self.log.read_text())

    def test_run(self):
        r = self.go(self.brain(model="opus", setting_sources="user", mcp=True), sid="old")
        self.assertEqual((r.session_id, r.tokens), ("s1", 12))
        said = self.seen()["text"]
        self.assertTrue("Ты Зайка" in said and said.endswith("привет"))     # разговор начат с другими инструкциями: говорим один раз
        r = self.go(self.brain(model="opus", setting_sources="user", mcp=True), sid="s1")
        self.assertEqual((r.text, r.session_id, r.tokens), ("привет", "s1", 12))
        self.go(self.brain(model="opus", setting_sources="user", mcp=True), sid="old")
        s = self.seen()
        arg = lambda name: s["argv"][s["argv"].index(name) + 1]
        self.assertEqual([arg(a) for a in ("--resume", "--model", "--setting-sources", "--permission-mode")],
                         ["old", "opus", "user", "manual"])
        self.assertNotIn("Ты Зайка", s["argv"])         # аргументы видны всем программам компьютера
        self.assertEqual((s["env"]["FAKE_SYSTEM"], s["env"]["FAKE_RIGHTS"]), ("Ты Зайка", "0o600"))
        self.assertFalse(Path(arg("--append-system-prompt-file")).exists())
        self.assertNotIn("--strict-mcp-config", s["argv"])
        self.assertEqual(Path(s["cwd"]).resolve(), self.work)
        hook = json.loads(arg("--settings"))["hooks"]["PermissionRequest"][0]["hooks"][0]
        self.assertGreater(hook["timeout"], 3600)
        self.assertIn("permission-hook", hook["command"])
        deny = json.loads(arg("--settings"))["permissions"]["deny"]
        self.assertIn(f"Read(/{self.dir}/home/**)", deny)
        self.assertIn(f"Edit(/{self.dir}/home/**)", deny)
        self.go(self.brain())
        s = self.seen()
        self.assertIn("--strict-mcp-config", s["argv"])     # без разрешения владельца его MCP не подключаем

    def test_env(self):
        self.go(self.brain())
        env = self.seen()["env"]
        self.assertNotIn("tg-secret", json.dumps(env))
        for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE", "CLAUDE_CODE_OAUTH_TOKEN"):
            self.assertNotIn(k, env)
        self.assertEqual(env["ZAYKA_HOME"], str(self.dir / "home"))
        self.assertTrue(env["ZAYKA_TURN"])
        self.assertNotIn("ZAYKA_TURN", os.environ)
        self.go(self.brain("api_key"), turn="turn-7")
        env = self.seen()["env"]
        self.assertEqual((env["ZAYKA_TURN"], env["ANTHROPIC_API_KEY"]), ("turn-7", "api-key"))
        self.go(self.brain("gateway"))
        env = self.seen()["env"]
        self.assertEqual((env["ANTHROPIC_BASE_URL"], env["ANTHROPIC_AUTH_TOKEN"]), ("http://gw", "gw-token"))
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_no_default_gateway(self):
        for auth in ("gateway", "api_key"):
            with self.assertRaises(NotLoggedIn):
                self.go(create("claude", {"auth": auth}, {}))
        self.assertFalse(self.log.exists())

    def test_think(self):
        text = "пиши на a@b.ru и @/etc/passwd"
        os.environ["ZAYKA_TURN"] = "turn-7"
        r = self.brain().think(text, system="Разбери")
        self.assertEqual((r.text, r.session_id), (text, None))
        s = self.seen()
        self.assertNotIn("@/", s["text"])       # иначе Claude Code сам вложит файл
        self.assertEqual(s["argv"][s["argv"].index("--tools") + 1], "")
        for a in ("--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(a, s["argv"])
        self.assertNotIn("--settings", s["argv"])
        self.assertNotIn("ZAYKA_TURN", s["env"])
        self.assertFalse(Path(s["cwd"]).exists())

    def test_think_images(self):
        png, jpg = b"\x89PNG\r\n\x1a\n1", b"\xff\xd8\xff2"
        r = self.brain(think_model="sonnet").think("что тут? @/etc/passwd", system="Разбери", images=[png, jpg])
        self.assertEqual((r.session_id, r.tokens), (None, 12))
        s = self.seen()
        self.assertNotIn("@/", s["text"])
        self.assertEqual(s["text"].count("\n"), 1)
        *pics, said = json.loads(s["text"])["message"]["content"]
        self.assertEqual([(p["source"]["media_type"], base64.b64decode(p["source"]["data"])) for p in pics], [("image/png", png), ("image/jpeg", jpg)])
        self.assertTrue(said["text"].startswith("что тут?"))
        arg = lambda name: s["argv"][s["argv"].index(name) + 1]
        self.assertEqual([arg(a) for a in ("--input-format", "--output-format", "--tools", "--setting-sources", "--model")],
                         ["stream-json", "stream-json", "", "", "sonnet"])
        for a in ("--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(a, s["argv"])
        self.brain().think("x", system="")      # без картинок всё по-прежнему
        s = self.seen()
        self.assertEqual((s["text"], arg("--output-format"), "--input-format" in s["argv"]), ("x", "json", False))
        self.log.unlink()
        for bad in b"<svg/>", b"RIFF1234WAVE", b"":
            with self.subTest(bad), self.assertRaisesRegex(ZaykaError, "PNG"):
                self.brain().think("x", system="", images=[bad])
        self.assertFalse(self.log.exists())

    def test_think_timeout(self):
        self.mode("sleep")
        with self.assertRaisesRegex(ZaykaError, "вовремя"):
            self.brain().think("x", system="", timeout=0.3)

    def test_errors(self):
        for mode, kind in (({"api_error": "no_credential", "result": "СЕКРЕТ"}, NotLoggedIn),
                           ({"api_error_status": 401, "result": "СЕКРЕТ"}, NotLoggedIn),
                           ({"api_error_status": 429, "result": "СЕКРЕТ Please run /login"}, Limit),
                           ("junk", ZaykaError)):
            self.mode(mode)
            with self.subTest(mode), self.assertRaises(ZaykaError) as e:
                self.go(self.brain())
            self.assertIs(type(e.exception), kind)
            self.assertNotIn("СЕКРЕТ", str(e.exception))
        self.mode("")
        self.assertIn("/login", self.go(self.brain(), "Not logged in · Please run /login").text)

    def test_big_text_and_cancel(self):
        self.assertEqual(self.go(self.brain(), "я" * 2_000_000).text, "2000000")
        self.stops(self.brain())

    def test_waiting_is_free(self):
        """Ожидание владельца не считается, а обычная работа считается."""
        with mock.patch.object(common, "LOOK", 0.05):
            p = common.spawn(["/bin/sleep", "1"], self.work, dict(os.environ))
            common.communicate(p, "", lambda: False, 0.3, waiting=lambda: True)
            self.assertEqual(p.returncode, 0)
            p = common.spawn(["/bin/sleep", "30"], self.work, dict(os.environ))
            with self.assertRaisesRegex(ZaykaError, "вовремя"):
                common.communicate(p, "", lambda: False, 0.3, waiting=lambda: False)

    def test_long_work_is_not_cut(self):
        """После предела живую команду не трогаем, а замолчавшую останавливаем."""
        with mock.patch.object(common, "QUIET", .4):
            busy = common.spawn(["/bin/sh", "-c", "i=0; while [ $i -lt 900000 ]; do i=$((i+1)); done"], self.work, dict(os.environ))
            with mock.patch.object(common.Patience, "work", side_effect=range(0, 1000, 2)):
                common.communicate(busy, "", lambda: False, 0.1, alive=True)
            self.assertEqual(busy.returncode, 0)
            idle = common.spawn(["/bin/sleep", "30"], self.work, dict(os.environ))
            with self.assertRaisesRegex(ZaykaError, "вовремя"):
                common.communicate(idle, "", lambda: False, 0.1, alive=True)
        p = common.spawn(["/bin/sh", "-c", "while :; do :; done"], self.work, dict(os.environ))
        self.addCleanup(common.stop, p)
        time.sleep(.5)
        self.assertGreater(common.Patience(1, p.pid).work(), 0)

    def test_effort(self):
        self.go(self.brain(effort="max"))
        argv = self.seen()["argv"]
        self.assertEqual(argv[argv.index("--effort") + 1], "max")
        self.go(self.brain())
        self.assertNotIn("--effort", self.seen()["argv"])

    def test_session_lost(self):
        """Только когда ход точно не начинался."""
        for mode, sid, lost in (("lost", "old", True), ("late", "old", False), ("junk", "old", False), ("late", None, False),
                                ({"result": "No conversation found with session ID: old"}, "old", False)):
            self.mode(mode)
            with self.subTest(mode), self.assertRaises(ZaykaError) as e:
                self.go(self.brain(), sid=sid)
            self.assertIs(getattr(e.exception, "session_lost", False), lost)

    def test_think_model(self):
        def model():
            argv = self.seen()["argv"]
            return argv[argv.index("--model") + 1] if "--model" in argv else None
        for cfg, run, think in (({"model": "opus", "think_model": "sonnet"}, "opus", "sonnet"),
                                ({"model": "opus", "think_model": ""}, "opus", "opus"), ({}, None, None)):
            self.go(self.brain(**cfg))
            self.assertEqual(model(), run)
            self.brain(**cfg).think("x", system="")
            self.assertEqual(model(), think)

    def test_check(self):
        with self.assertRaises(NotLoggedIn):
            self.brain().check()
        self.mode("in")
        self.assertIn("выполнен", self.brain().check())


if __name__ == "__main__":
    unittest.main()

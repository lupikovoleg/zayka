"""Ключ, чужие сервисы и выбор модели: сначала проба, потом запись. Сервис здесь свой, на этом же компьютере."""
import contextlib
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mock_gate import Gate  # noqa: E402
import test_app  # noqa: E402
from test_brain_fakes import Base, unittest  # noqa: E402
from test_core_lanes import LaneBase  # noqa: E402

from zayka import app, brains, config, store  # noqa: E402
from zayka.api import Limit, NotLoggedIn, ZaykaError  # noqa: E402
from zayka.brains import codex, links  # noqa: E402

KEY = "dummy-key"


class LinksTest(unittest.TestCase):
    def test_address(self):
        for brain, text, want in (("claude", " https://openrouter.ai/api/v1/ ", "https://openrouter.ai/api"), ("claude", "https://a.b/v1/messages", "https://a.b"),
                                  ("codex", "https://openrouter.ai/api/v1/responses", "https://openrouter.ai/api/v1"), ("codex", "http://127.0.0.1:8/v1", "http://127.0.0.1:8/v1")):
            self.assertEqual(links.clean(brain, text), want)
        for bad in ("http://a.b", "a.b", "https://u:p@a.b", "https://a.b?key=1", "https://a.b:порт", "ftp://a.b", ""):
            with self.assertRaises(ZaykaError, msg=bad):
                links.clean("claude", bad)

    def test_list(self):
        g = Gate()
        self.addCleanup(g.close)
        self.assertEqual(links.listed(g.url + "/v1", KEY), [{"id": "claude-mock", "title": "Mock"}])
        self.assertEqual(links.listed("http://127.0.0.1:1/v1", KEY), [])


class BrainLinks(Base):
    def codex(self, **cfg):
        return brains.create("codex", {"auth": "gateway", "model": "own/model", "sandbox": "read-only", **cfg}, {"CODEX_GATEWAY_URL": "https://gate/v1", "CODEX_GATEWAY_TOKEN": "gate-secret"})

    def sent(self, method):
        return [m["params"] for m in map(json.loads, self.log.read_text().splitlines()) if m.get("method") == method]

    def test_codex_service_goes_with_every_talk(self):
        b = self.codex()
        self.mode("out")        # своего входа нет, и он не нужен
        self.go(b)
        self.go(b, sid="t1")
        b.think("x", system="y")
        for p in self.sent("thread/start") + self.sent("thread/resume"):
            self.assertEqual((p["modelProvider"], p["model"]), ("zayka", "own/model"))
            self.assertEqual(p["config"]["model_providers"]["zayka"]["base_url"], "https://gate/v1")
            self.assertEqual(p["config"]["shell_environment_policy"], {"filters": {codex.GATE: "exclude"}})
        self.assertNotIn("gate-secret", self.log.read_text())
        self.assertNotIn("modelProvider", brains.create("codex", {}, {}).options("/", "m"))

    def test_codex_talk_of_another_service_is_lost(self):
        for error, lost in (({"code": -32600, "message": "Cannot change this thread's model provider from a to b on resume."}, True),
                            ({"code": -32600, "message": "x", "data": {"type": "modelProviderNotConfigured"}}, True), ({"code": -32600, "message": "x"}, False)):
            self.assertEqual(codex.RpcError("thread/resume", error).lost, lost)

    def test_codex_errors(self):
        for info, kind in (("usageLimitExceeded", Limit), ({"responseTooManyFailedAttempts": {"httpStatusCode": 429}}, Limit), ({"x": {"httpStatusCode": 401}}, NotLoggedIn)):
            self.assertIsInstance(codex.failure({"codexErrorInfo": info}), kind)
        self.assertEqual(str(codex.failure({"codexErrorInfo": {"x": {"httpStatusCode": 404}}}, links.REFUSED)), links.UNKNOWN)

    def test_probe_needs_the_word(self):
        """Поддельная модель повторяет просьбу, а файл не открывает: такого мало."""
        for b in (self.codex(), brains.create("claude", {"auth": "gateway", "model": "a/b"}, {"GATEWAY_URL": "https://gate", "GATEWAY_TOKEN": "gate-secret"})):
            with self.assertRaisesRegex(ZaykaError, "не умеет открывать файлы"):
                b.probe()
            with mock.patch.object(links, "riddle", lambda: contextlib.nullcontext((str(self.work), "привет", "привет"))):
                b.probe()

    def test_foreign_names_replace_claude_ones(self):
        env = brains.create("claude", {"auth": "gateway", "model": "a/b"}, {"GATEWAY_URL": "https://g", "GATEWAY_TOKEN": "t"}).env()
        self.assertEqual({env[f"ANTHROPIC_DEFAULT_{a}_MODEL"] for a in ("OPUS", "SONNET", "HAIKU")}, {"a/b"})
        env = brains.create("claude", {"auth": "gateway", "model": "opus"}, {"GATEWAY_URL": "https://g", "GATEWAY_TOKEN": "t"}).env()
        self.assertNotIn("ANTHROPIC_DEFAULT_OPUS_MODEL", env)

    def test_claude_names_stay_when_list_is_silent(self):
        with mock.patch("zayka.brains.claude.LIST", .5):
            got = brains.create("claude", {}, {}).models()       # поддельный claude на такой вопрос не отвечает
        self.assertEqual([m["id"] for m in got["models"]], ["opus", "sonnet", "haiku"])


class ConnectTest(LaneBase):
    ok, bad = test_app.AppTests.ok, test_app.AppTests.bad

    def setUp(self):
        super().setUp()
        for name, value in (("state", 77), ("plist", Path("/нет"))):
            p = mock.patch.object(app.service, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.probes, self.fail = [], {}

        def create(name, cfg, sec):
            def probe(model=None):
                self.probes.append((name, cfg["auth"], model or cfg["model"], {k: v for k, v in sec.items() if v == KEY}))
                if e := self.fail.get(model or cfg["model"]):
                    raise e
            return mock.Mock(probe=probe, check=mock.Mock(side_effect=self.fail.get("check"), return_value="ok"), exe=lambda: "/usr/bin/false", env=dict)
        p = mock.patch.object(app.brains, "create", create)
        p.start()
        self.addCleanup(p.stop)

    def test_connect(self):
        with self.con:
            for k, v in (("session:codex", "c"), ("session:claude", "a"), ("epoch", "e1"), ("seen_in", ["e1"]), ("web_in", ["e0"])):
                store.put(self.con, k, v)
        self.ok("connect", brain="codex", kind="gateway", url="https://g/v1", key=KEY, model="a/b")
        cfg = config.load()["brains"]["codex"]
        self.assertEqual((cfg["auth"], cfg["model"], config.secrets()["CODEX_GATEWAY_URL"]), ("gateway", "a/b", "https://g/v1"))
        self.assertEqual((store.get(self.con, "session:codex"), store.get(self.con, "session:claude")), (None, "a"))
        self.assertNotEqual(store.get(self.con, "epoch"), "e1")
        self.assertEqual((store.get(self.con, "seen_in"), store.get(self.con, "web_in")), ([store.get(self.con, "epoch")], ["e0"]))     # чужое в разговоре помним
        got = self.ok("state")
        self.assertEqual((got["links"]["codex"], got["models"]["codex"]), ("gateway", "a/b"))
        self.assertNotIn("https://g", str(got))

    def test_owner_sees_the_link_but_not_the_key(self):
        self.ok("connect", brain="claude", kind="gateway", url="https://g/v1", key=KEY, model="opus")
        got = self.ok("link", brain="claude")
        self.assertEqual(got, {"kind": "gateway", "model": "opus", "url": "https://g", "key": True, "api": False})
        self.assertNotIn(KEY, str(got))
        self.assertFalse(self.ok("link", brain="codex")["key"])
        self.ok("connect", brain="claude", kind="gateway", url="https://g/", model="sonnet")       # тот же адрес: ключ прежний
        self.assertEqual((config.load()["brains"]["claude"]["model"], config.secrets()["GATEWAY_TOKEN"]), ("sonnet", KEY))
        before = config.load(), config.secrets()
        self.assertIn("Впиши ключ", self.bad("connect", brain="claude", kind="gateway", url="https://other", model="sonnet"))
        self.assertIn("Впиши ключ", self.bad("service_models", brain="claude", url="https://other"))
        self.assertIn("Впиши ключ", self.bad("connect", brain="claude", kind="api_key"))
        self.assertEqual((config.load(), config.secrets()), before)

    def test_updates_of_core_and_app_are_separate(self):
        said = [{"tag_name": "v0.4.0", "body": "## Новое\n- окно", "assets": [{"name": "Zayka.dmg", "browser_download_url": "https://github.com/a/b/Zayka.dmg"}]},
                {"tag_name": "v0.5.0", "body": "**ядро**", "assets": []}, {"tag_name": "v0.9.0", "prerelease": True, "assets": [{"name": "x.dmg", "browser_download_url": "https://github.com/a/b/x.dmg"}]},
                {"tag_name": "v0.8.0", "assets": [{"name": "x.dmg", "browser_download_url": "https://evil/x.dmg"}]}]
        from zayka import news
        from zayka.install import paths, update
        with mock.patch.object(update, "source", return_value="https://github.com/a/b"), mock.patch.object(update, "releases", return_value=["0.4.0", "0.5.0"]), \
                mock.patch.object(news, "running", return_value=Path("/x")), mock.patch.object(paths, "version", return_value="0.2.0"), mock.patch.object(news, "told", return_value=said):
            got = self.ok("versions", app="0.3.0", look=True)
            self.assertEqual((got["new"], got["notes"], got["app"]["version"], got["app"]["notes"]), ("0.5.0", "ядро", "0.4.0", "Новое\n• окно"))
            self.assertTrue(got["looked"])
            self.assertEqual(self.ok("versions", app="0.4.0")["app"], {})
            with mock.patch.object(update, "releases", side_effect=update.Later("git")):
                said = self.bad("versions", app="0.3.0", look=True)
                self.assertTrue("интернет" in said, said)
        self.bad("usage", days=8)
        self.assertEqual(self.ok("usage", days=7)["days"], [])

    def test_failed_probe_changes_nothing(self):
        config.set_secrets(GATEWAY_URL="https://old", GATEWAY_TOKEN="old-token")
        before = config.load(), config.secrets()
        self.fail["bad"] = NotLoggedIn("Сервис не принял ключ.")
        self.assertIn("не принял", self.bad("connect", brain="claude", kind="gateway", url="https://g", key=KEY, model="bad"))
        self.bad("connect", brain="codex", kind="gateway", url="https://g/v1", key=KEY)        # без модели
        self.bad("connect", brain="codex", kind="api_key", key=KEY)
        self.assertEqual((config.load(), config.secrets()), before)

    def test_quick_model_is_optional(self):
        self.fail["sonnet"] = ZaykaError("нет такой")
        self.ok("connect", brain="claude", kind="gateway", url="https://g", key=KEY, model="opus")
        self.assertEqual(config.load()["brains"]["claude"]["think_model"], "")
        self.fail.clear()
        self.ok("connect", brain="claude", kind="api_key", key=KEY)
        self.assertEqual((config.load()["brains"]["claude"]["think_model"], config.secrets()["ANTHROPIC_API_KEY"]), ("sonnet", KEY))

    def test_model(self):
        self.ok("think_with", model="gpt-6.2-sol", of="codex")
        self.assertEqual((config.load()["brains"]["codex"]["model"], config.load()["brain"], self.probes), ("gpt-6.2-sol", "claude", []))
        self.ok("connect", brain="claude", kind="gateway", url="https://g", key=KEY, model="opus")
        self.fail["typo/x"] = ZaykaError("Сервис не знает такой модели.")
        self.assertIn("не знает", self.bad("think_with", model="typo/x"))
        self.assertEqual(config.load()["brains"]["claude"]["model"], "opus")
        self.bad("think_with", model="a b; rm")
        self.bad("think_with", brain="кто-то")

    def test_back_to_the_plan_only_after_sign_in(self):
        self.ok("connect", brain="claude", kind="gateway", url="https://g", key=KEY, model="a/b")
        self.fail["check"] = NotLoggedIn("войди")
        self.assertEqual(self.ok("login", brain="claude")["state"], "login")
        self.assertEqual(config.load()["brains"]["claude"]["auth"], "gateway")
        self.fail.clear()
        self.assertEqual(self.ok("login", brain="claude")["state"], "ok")
        cfg = config.load()["brains"]["claude"]
        self.assertEqual((cfg["auth"], cfg["model"], cfg["think_model"]), ("login", "", "sonnet"))


if __name__ == "__main__":
    unittest.main()

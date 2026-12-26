"""Несколько ящиков и смена аккаунта Telegram из приложения. Почта и Telegram здесь понарошку, наружу тесты не ходят."""
import contextlib
import imaplib
import io
import json
import os
import sys
import threading
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_app import AppTests as _App  # noqa: E402
from test_core import unittest  # noqa: E402
from test_module_mail import Imap  # noqa: E402

from zayka import app, config, settings, store  # noqa: E402
from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts, sentry, setup  # noqa: E402

ok, bad = _App.ok, _App.bad
FAKE = r"""
import json, sys
def hear(): return json.loads(sys.stdin.readline())
def tell(**k): print(json.dumps(k), flush=True)
ask = hear()
if ask["phone"].endswith("0000"): tell(error="нет такого номера"); sys.exit()
if ask["phone"].endswith("9999"): sys.exit()
tell(ask="code")
while hear()["code"] != "12345": tell(ask="code", wrong="не тот код")
tell(ask="password")
while hear()["password"] != "sesame": tell(ask="password", wrong="не тот пароль")
tell(done="Анна @anna", same=False)
"""


class Boxes(_App):
    """Наследуем только подготовку: сами тесты приложения идут в своём файле."""
    def setUp(self):
        super().setUp()
        self.con.executescript(sentry.SCHEMA)
        self.hosts = {}
        p = mock.patch.object(accounts.imaplib, "IMAP4_SSL", side_effect=self.dial)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(app.obey, self.con, {"id": 1, "do": "tg_stop", "with": {}})

    def dial(self, host, port, ssl_context, timeout):
        if host not in self.hosts:
            raise ConnectionRefusedError
        return imaplib.IMAP4("127.0.0.1", self.hosts[host].server_address[1], timeout)

    def serve(self, host, box, user):
        srv = self.hosts[host] = Imap(box, users=(user,))
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def file(self):
        return json.loads((config.home() / "inbox/mail.json").read_text())

    def two(self):
        self.serve("imap.yandex.ru", {5: "", 7: ""}, "a@ya.ru")
        self.serve("imap.gmail.com", {5: "", 9: ""}, "b@gmail.com")
        accounts.save_private(config.home() / "inbox/mail.json", {"email": "a@ya.ru", "password": "old-secret"})   # файл прежней версии
        self.ok("mail_add", email="b@gmail.com", password="ab cd ef", service="gmail")
        return self.file()["more"][0]["tag"]

    def run_mail(self, *argv, ask=None):
        out, code = io.StringIO(), None
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(json.dumps(ask))), mock.patch.object(accounts.time, "sleep"):
            try:
                accounts.main(list(argv))
            except SystemExit as e:
                code = e.code
        return out.getvalue(), code

    # ---------- почта ----------

    def test_second_box_keeps_the_first(self):
        tag = self.two()
        got = self.file()
        self.assertEqual((got["email"], got["password"]), ("a@ya.ru", "old-secret"))
        self.assertEqual((got["more"][0]["email"], got["more"][0]["password"], len(tag)), ("b@gmail.com", "abcdef", 8))
        seen = self.ok("accounts")
        self.assertEqual([(m["email"], m["service"]) for m in seen["mail"]], [("a@ya.ru", "Яндекс"), ("b@gmail.com", "Gmail или почта домена в Google")])
        self.assertNotIn("secret", json.dumps(seen))
        self.assertNotIn("abcdef", json.dumps(seen))
        self.assertTrue(settings.is_on(config.load(), "inbox"))

    def test_same_address_only_renews_the_password(self):
        tag = self.two()
        self.ok("mail_add", email="b@gmail.com", password="new one", service="gmail")
        more, = self.file()["more"]
        self.assertEqual((more["password"], more["tag"]), ("newone", tag))

    def test_wrong_input_changes_nothing(self):
        self.two()
        before = self.file()
        for kw in ({"email": "x", "password": "p", "service": "gmail"}, {"email": "c@gmail.com", "password": "p", "service": "нет"},
                   {"email": "c@d.ru", "password": "p"}, {"email": "c@d.ru", "password": "p", "host": "a b"}, {"email": "c@d.ru", "password": "p", "host": "a.b", "port": "x"},
                   {"email": "c@gmail.com", "password": "пароль", "service": "gmail"}, {"email": "c@gmail.com", "password": "p", "service": "gmail"},
                   {"email": "c@d.ru", "password": "p", "host": "silent.example"}):
            self.bad("mail_add", **kw)
        self.assertEqual(self.file(), before)

    def test_list_marks_the_box_and_read_needs_the_mark(self):
        tag = self.two()
        out, code = self.run_mail("mail-search", "hello")
        self.assertIsNone(code)
        self.assertIn("main:7", out)
        self.assertIn(f"{tag}:9", out)
        self.assertIn("Hello", self.run_mail("mail-read", f"{tag}:9")[0])
        self.assertIn("целиком", self.run_mail("mail-read", "9")[1])
        self.assertIsNotNone(self.run_mail("mail-read", "deadbeef:9")[1])
        del self.hosts["imap.gmail.com"]
        out, code = self.run_mail("mail-list")
        self.assertIsNone(code)
        self.assertIn("main:7", out)
        self.assertIn("Ящик b@gmail.com: почта не ответила", out)

    def test_scan_reads_every_box_on_its_own(self):
        tag = self.two()
        ctx = mock.Mock(home=config.home(), config={})
        m = inbox.create(ctx)
        def read(cmd, ask):
            out, code = self.run_mail(cmd, ask=ask)
            if code:
                raise sentry.ScanError(code)
            return json.loads(out)
        with mock.patch.object(m, "read", side_effect=read):
            self.assertEqual(m.scan_mail(self.con), [])
            self.assertEqual(self.con.execute("SELECT count(*) FROM inbox_signals").fetchone()[0], 0)     # первый раз только точка отсчёта
            self.assertEqual((store.get(self.con, "inbox_mail")["top"], store.get(self.con, "inbox_mail:" + tag)["top"]), (7, 9))
            self.hosts["imap.gmail.com"].box[12] = ""
            del self.hosts["imap.yandex.ru"]
            self.assertEqual(len(m.scan_mail(self.con)), 1)
            self.assertEqual([tuple(r) for r in self.con.execute("SELECT key, chat FROM inbox_signals")], [(f"mail:{tag}-1:12", "b@gmail.com")])
            self.ok("mail_drop", email="a@ya.ru")       # второй стал первым и помнит своё место
            self.assertEqual((self.file()["email"], "more" in self.file()), ("b@gmail.com", False))
            self.assertEqual(store.get(self.con, "inbox_mail")["top"], 12)
            self.assertIsNone(store.get(self.con, "inbox_mail:" + tag))
            self.assertEqual(m.scan_mail(self.con), [])
            self.assertEqual(self.con.execute("SELECT count(*) FROM inbox_signals WHERE state='new'").fetchone()[0], 1)
            self.ok("mail_drop", email="b@gmail.com")
        self.assertFalse((config.home() / "inbox/mail.json").exists())
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox_signals WHERE state='new'").fetchone()[0], 0)
        self.assertFalse(settings.is_on(config.load(), "inbox"))
        self.bad("mail_drop", email="b@gmail.com")

    # ---------- Telegram ----------

    def fake(self):
        for p in (mock.patch.object(setup, "library", return_value=sys.executable), mock.patch.object(sentry, "accounts_cmd", return_value=[sys.executable, "-c", FAKE])):
            p.start()
            self.addCleanup(p.stop)

    KEYS = {"api_id": "123", "api_hash": "0" * 32}

    def test_telegram_by_steps(self):
        self.fake()
        store.put(self.con, "inbox_me", 5)
        self.con.commit()
        self.assertEqual(self.ok("tg_start", phone="+7 (900) 111-22-33", **self.KEYS)["next"], "code")
        got = self.ok("tg_answer", code="1")
        self.assertEqual((got["next"], got["wrong"]), ("code", "не тот код"))
        self.assertEqual(self.ok("tg_answer", code="12 345")["next"], "password")
        self.assertEqual(self.ok("tg_answer", password="no")["wrong"], "не тот пароль")
        self.assertEqual(self.ok("tg_answer", password="sesame"), {"next": "done", "wrong": "", "name": "Анна @anna"})
        self.assertIsNone(app.Entry.now)
        self.assertIsNone(store.get(self.con, "inbox_me"))
        self.assertTrue(settings.is_on(config.load(), "inbox"))

    def test_telegram_refusals(self):
        self.fake()
        self.bad("tg_start", phone="+79001112233")          # ключей ещё нет
        self.bad("tg_start", phone="89001112233", **self.KEYS)
        self.bad("tg_start", phone="+79001112233", api_id="12", api_hash="короткий")
        self.assertEqual(self.bad("tg_start", phone="+79001110000", **self.KEYS), "нет такого номера")
        self.assertIn("заново", self.bad("tg_start", phone="+79001119999", **self.KEYS))
        self.assertIn("заново", self.bad("tg_answer", code="1"))
        self.ok("tg_start", phone="+79001112233", **self.KEYS)
        p = app.Entry.now.p
        self.ok("tg_stop")
        self.assertIsNotNone(p.poll())
        self.assertIn("заново", self.bad("tg_answer", code="12345"))

    def test_telegram_drop(self):
        self.fake()
        d = config.home() / "inbox"
        accounts.save_private(d / "telegram.json", {"api_id": 1, "api_hash": "secret", "name": "Анна"})
        (d / "personal.session").write_text("x")
        got = self.ok("accounts")
        self.assertEqual((got["telegram"], got["name"], got["keys"]), (True, "Анна", True))
        self.assertNotIn("secret", json.dumps(got))
        with mock.patch.object(app.subprocess, "run") as run:
            self.ok("tg_drop")
        self.assertEqual(run.call_args[0][0][-1], "tg-logout")
        self.assertEqual(list(d.iterdir()), [])


for _name in [n for n in dir(_App) if n.startswith("test")]:
    setattr(Boxes, _name, None)
del _App

if __name__ == "__main__":
    unittest.main()

"""Капризы разных почтовых серверов и подключение почты.

Почтовый сервер понарошку слушает только этот компьютер, наружу тесты не ходят."""
import contextlib
import imaplib
import io
import json
import re
import socketserver
import ssl
import stat
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_common import Base  # noqa: E402

from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts, providers, setup  # noqa: E402

LETTER = b"From: a@b.ru\r\nSubject: Hi\r\n\r\nHello"


class Imap(socketserver.ThreadingTCPServer):
    """Крошечный IMAP. box: {uid: флаги}."""
    allow_reuse_address = daemon_threads = True

    def __init__(self, box, users=("a@b.ru",), partial=True, busy=False):
        self.box, self.users, self.partial, self.busy, self.log = box, users, partial, busy, []
        super().__init__(("127.0.0.1", 0), ImapTalk)


class ImapTalk(socketserver.StreamRequestHandler):
    def say(self, *lines):
        for x in lines:
            self.wfile.write(x.encode() + b"\r\n")

    def handle(self):
        srv = self.server
        self.say("* OK hi")
        while line := self.rfile.readline():
            tag, cmd, rest = (line.decode().strip().split(" ", 2) + [""])[:3]
            while m := re.search(r"\{(\d+)\}$", rest):
                self.say("+ ok")
                rest = rest[:m.start()] + self.rfile.read(int(m[1])).decode() + self.rfile.readline().decode().strip()
            srv.log.append((cmd, rest))
            self.say(f"{tag} {self.answer(srv, cmd.upper(), rest) or 'OK done'}")
            if cmd.upper() == "LOGOUT":
                return

    def answer(self, srv, cmd, rest):
        if cmd == "CAPABILITY":
            self.say("* CAPABILITY IMAP4rev1")
        elif cmd == "LOGIN":
            if srv.busy:
                return "NO [UNAVAILABLE] Too many simultaneous connections"
            if rest.split()[0].strip('"') not in srv.users:
                return "NO [AUTHENTICATIONFAILED] Invalid credentials"
        elif cmd == "EXAMINE":
            self.say(f"* {len(srv.box)} EXISTS", "* OK [UIDVALIDITY 1] ok",
                     f"* OK [UIDNEXT {max(srv.box, default=40) + 1}] ok")
        elif cmd == "UID" and not srv.box:  # часть серверов ругается на номера в пустой папке
            return "BAD invalid message number"
        elif cmd == "UID" and rest.startswith("SEARCH"):
            m, top = re.match(r"SEARCH UID (\d+):\*", rest), max(srv.box)
            uids = [u for u in srv.box if u >= int(m[1])] or [top] if m else [top]
            self.say("* SEARCH " + " ".join(map(str, uids)))
        elif cmd == "UID":
            _, ids, what = rest.split(" ", 2)
            for u in map(int, ids.split(",")):
                if u not in srv.box or "<0." in what and not srv.partial:
                    continue
                if "BODY" in what:  # флаги после письма: так делают некоторые серверы
                    self.say(f"* 1 FETCH (UID {u} BODY[] {{{len(LETTER)}}}", LETTER.decode() + f" FLAGS ({srv.box[u]}))")
                else:
                    self.say(f"* 1 FETCH (FLAGS ({srv.box[u]}) UID {u})")


class ImapBase(Base):
    package = inbox

    def serve(self, box, **k):
        srv = Imap(box, **k)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        p = mock.patch.object(accounts.imaplib, "IMAP4_SSL", side_effect=lambda host, port, ssl_context, timeout:
                              imaplib.IMAP4("127.0.0.1", srv.server_address[1], timeout))
        self.ssl = p.start()
        self.addCleanup(p.stop)
        return srv


class ServerTests(ImapBase):
    def scan(self, after=None, valid=None, check=(), **conf):
        accounts.save_private(self.home / "inbox/mail.json", {"email": "a@b.ru", "password": "x", **conf})
        ask, out = json.dumps({"after": after, "valid": valid, "check": list(check)}), io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(ask)):
            accounts.main(["mail-scan"])
        return json.loads(out.getvalue())

    def test_first_run_then_only_new_and_folder_stays_readonly(self):
        srv = self.serve({5: "", 7: r"\Seen"})
        first = self.scan()
        self.assertEqual((first["valid"], first["top"], first["new"]), ("1", 7, []))
        got = self.scan(5, "1", [5, 6])
        self.assertEqual([(m["uid"], m["subject"], m["text"], m["seen"]) for m in got["new"]], [(7, "Hi", "Hello", True)])
        self.assertEqual(got["seen"], [6])  # удалённое считаем увиденным
        self.assertEqual(self.scan(7, "1")["new"], [])  # «8:*» возвращает последнее письмо
        self.assertNotIn("SELECT", [c for c, _ in srv.log])
        self.assertTrue(all("PEEK" in r for _, r in srv.log if "BODY" in r))

    def test_empty_folder_is_not_searched(self):
        self.serve({})
        self.assertEqual(self.scan()["top"], 40)
        self.assertEqual(self.scan(40, "1", [40])["seen"], [40])

    def test_server_without_partial_reading(self):
        self.serve({5: ""}, partial=False)
        self.assertEqual(len(self.scan(1, "1")["new"]), 1)

    def test_other_mailbox_with_same_validity_starts_from_scratch(self):
        self.serve({5: ""})
        got = self.scan(1, "1", tag="ab12")
        self.assertEqual((got["valid"], got["new"]), ("ab12-1", []))

    def test_certificate_is_checked_and_old_file_means_yandex(self):
        self.serve({5: ""})
        self.scan()
        self.assertEqual(self.ssl.call_args[0], ("imap.yandex.ru", 993))
        context = self.ssl.call_args[1]["ssl_context"]
        self.assertTrue(context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED)

    def test_busy_server_is_not_a_wrong_password(self):
        self.serve({}, busy=True)
        with self.assertRaises(imaplib.IMAP4.abort):
            accounts.mail_connect({"email": "a@b.ru", "password": "x"})

    def test_search_with_and_without_charset(self):
        srv = self.serve({5: ""})
        box = accounts.mail_connect({"email": "a@b.ru", "password": "x"})
        accounts.open_inbox(box)
        self.assertEqual(accounts.search(box, 'my "invoice"\nA1 LOGOUT')[0], "OK")
        self.assertEqual(srv.log[-1], ("UID", r'SEARCH TEXT "my \"invoice\" A1 LOGOUT"'))
        self.assertEqual(accounts.search(box, "счёт")[0], "OK")
        self.assertEqual(srv.log[-1], ("UID", "SEARCH CHARSET UTF-8 TEXT счёт"))
        box.logout()


class SetupTests(ImapBase):
    def run_setup(self, *answers, password="ab cd"):
        with mock.patch("builtins.input", side_effect=answers), mock.patch("builtins.print") as out, \
                mock.patch.object(setup.getpass, "getpass", return_value=password):
            try:
                setup.setup_mail(self.home)
                code = ""
            except SystemExit as e:
                code = str(e)
        self.assertNotIn(password, str(out.mock_calls) + code)
        return code

    def saved(self):
        return json.loads((self.home / "inbox/mail.json").read_text())

    def test_known_provider(self):
        self.serve({}, users=("me@gmail.com",))
        self.put("inbox_mail", {"valid": "1", "top": 5})
        self.assertEqual(self.run_setup("me@gmail.com", ""), "")
        conf = self.saved()
        self.assertEqual((conf["host"], conf["password"]), ("imap.gmail.com", "abcd"))
        self.assertTrue(conf["tag"])
        self.assertEqual(stat.S_IMODE((self.home / "inbox/mail.json").stat().st_mode), 0o600)
        self.assertIsNone(self.get("inbox_mail"))
        self.put("inbox_mail", {"valid": "1", "top": 5})  # новый пароль того же ящика: точка отсчёта остаётся
        self.assertEqual(self.run_setup("me@gmail.com", "", password="ef gh"), "")
        self.assertEqual(self.saved()["tag"], conf["tag"])
        self.assertTrue(self.get("inbox_mail"))

    def test_icloud_login_is_name_or_full_address(self):
        for user in ("me", "me@icloud.com"):
            self.serve({}, users=(user,))
            self.assertEqual(self.run_setup("me@icloud.com", ""), "")
            self.assertEqual(self.saved()["login"], user)

    def test_no_password_and_no_connection_without_confirmation(self):
        self.serve({}, users=("me@ya.ru",))
        questions = []

        def answer(*answers):
            left = iter(answers)

            def ask(question):
                questions.append(question)
                try:
                    return next(left)
                except StopIteration:
                    raise EOFError from None
            return ask
        # Молчание, отказ с выходом из меню, отказ и после выбора в меню, неизвестный домен.
        for answers in (["me@ya.ru"], ["me@ya.ru", "н"], ["me@ya.ru", "что?", "2"], ["me@firma.ru", "2"]):
            with self.subTest(answers), mock.patch("builtins.input", side_effect=answer(*answers)), mock.patch("builtins.print"), \
                    mock.patch.object(setup.getpass, "getpass") as secret, self.assertRaises(EOFError):
                setup.setup_mail(self.home)
            secret.assert_not_called()
        self.ssl.assert_not_called()
        for part in ("Яндекс", "imap.yandex.ru:993", "imap.ya.ru"):
            self.assertIn(part, questions[1])
        self.assertIn("imap.gmail.com:993", questions[-1])
        self.assertFalse((self.home / "inbox/mail.json").exists())

    def test_yandex_spare_host_only_when_main_is_silent(self):
        self.serve({}, users=("me@ya.ru",))
        connect = self.ssl.side_effect

        def abroad(host, *a, **k):
            if host == "imap.yandex.ru":
                raise TimeoutError
            return connect(host, *a, **k)
        self.ssl.side_effect = abroad
        self.assertEqual(self.run_setup("me@ya.ru", ""), "")
        self.assertEqual(self.saved()["host"], "imap.ya.ru")
        self.serve({}, users=())
        self.assertIn("не приняла вход", self.run_setup("me@ya.ru", ""))
        self.assertEqual(self.ssl.call_count, 1)

    def test_manual_host(self):
        self.serve({}, users=("me@firma.ru",))
        self.assertEqual(self.run_setup("me@firma.ru", "5", "mail.firma.ru", "1993", "", password="a b"), "")
        self.assertEqual(self.ssl.call_args[0], ("mail.firma.ru", 1993))
        self.assertEqual(self.saved()["password"], "a b")  # свой пароль не меняем

    def test_nothing_is_saved_on_failure(self):
        self.serve({}, users=())
        self.assertIn("не приняла вход", self.run_setup("me@mail.ru", ""))
        self.ssl.side_effect = ssl.SSLCertVerificationError("x")
        self.assertIn("Сертификат", self.run_setup("me@mail.ru", ""))
        self.ssl.side_effect = OSError("x")
        self.assertIn("не ответил", self.run_setup("me@mail.ru", ""))
        self.assertIn("не похоже", self.run_setup("me@mail.ru", "", password="тайна"))
        self.assertIn("не похоже", self.run_setup("просто слово"))
        self.assertIn("Нет такого", self.run_setup("me@firma.ru", "9"))
        self.assertIn("не похожи", self.run_setup("me@firma.ru", "5", "плохой хост", ""))
        self.assertFalse((self.home / "inbox/mail.json").exists())

    def test_domains(self):
        for mail, want in (("a@ya.ru", "yandex"), ("a@GMAIL.com", "gmail"), ("a@me.com", "icloud"),
                           ("a@bk.ru", "mailru"), ("a@x.ru", None),
                           ("a@narod.ru", None), ("a@googlemail.com", None), ("a@vk.com", None)):
            self.assertEqual(providers.guess(mail), want)

    def test_telegram_starts_from_scratch_only_first_time(self):
        self.m.cfg["python"] = sys.executable
        with mock.patch.object(setup.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.put("inbox_chats", {"1": 1})
            setup.setup_telegram(self.home, self.m.cfg)
            self.assertIsNone(self.get("inbox_chats"))
            self.assertEqual(run.call_args[0][0][-1], "setup-telegram")
            accounts.save_private(self.home / "inbox/telegram.json", {})
            self.put("inbox_chats", {"1": 1})
            setup.setup_telegram(self.home, self.m.cfg)
            self.assertTrue(self.get("inbox_chats"))

    def test_mail_failure_does_not_stop_telegram(self):
        with mock.patch("builtins.input", return_value="д"), mock.patch("builtins.print"), \
                mock.patch.object(setup, "setup_mail", side_effect=SystemExit("нет")), \
                mock.patch.object(setup, "setup_telegram") as tg:
            self.m.setup()
        tg.assert_called_once()


del Base, ImapBase

if __name__ == "__main__":
    unittest.main()

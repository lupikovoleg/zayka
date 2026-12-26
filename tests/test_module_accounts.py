"""Чтение Telegram и почты: без сети и настоящих аккаунтов."""
import asyncio
import contextlib
import email
import email.policy
import io
import ssl
import stat
import sys
import unittest
from argparse import Namespace
from datetime import datetime, timezone
from email.message import EmailMessage
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_common import Base  # noqa: E402

from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts  # noqa: E402


@unittest.skipUnless(find_spec("telethon"), "нужен Python с Telethon")
class TelegramGuard(unittest.TestCase):
    def call(self, request):
        from telethon import TelegramClient
        from telethon.sessions import MemorySession
        sent = []

        async def fake(self, req, *a, **k):
            sent.append(req)

        async def go():
            await accounts.reader_class()(MemorySession(), 1, "x")(request)
        with mock.patch.object(TelegramClient, "__call__", fake):
            asyncio.run(go())
        return sent

    def test_reads_pass(self):
        from telethon.tl import functions as f
        self.assertEqual(len(self.call(f.updates.GetStateRequest())), 1)

    def test_writes_are_blocked_even_inside_a_batch(self):
        from telethon.tl import functions as f, types as t
        me = t.InputPeerSelf()
        for bad in (f.messages.SendMessageRequest(me, "x"),
                    f.messages.DeleteMessagesRequest([1]),
                    f.messages.ReadHistoryRequest(me, 1),
                    f.messages.ForwardMessagesRequest(me, [1], me),
                    f.account.GetPasswordRequest(),
                    [f.updates.GetStateRequest(), f.messages.SendMessageRequest(me, "x")]):
            with self.assertRaises(PermissionError):
                self.call(bad)


class ChatScan(unittest.TestCase):
    """Отбор личных чатов, Telethon не нужен."""
    def test_only_people_waiting_for_owner(self):
        now, asked = datetime.now(timezone.utc), []

        def dialog(i, out=False, user=True, bot=False):
            m = Namespace(id=10, out=out, date=now, message="привет", media=None)
            return Namespace(id=i, message=m, is_user=user, name=f"ч{i}", unread_count=1, input_entity=i,
                             entity=Namespace(bot=bot, is_self=False, contact=True))
        dialogs = [dialog(1), dialog(2, out=True), dialog(3, user=False), dialog(4, bot=True), dialog(777000), dialog(5)]

        class Client:
            async def iter_dialogs(self, limit):
                for d in dialogs:
                    yield d

            async def get_messages(self, who, limit):
                asked.append(who)
                return [Namespace(out=False, message="как дела?", media=None, date=now),
                        Namespace(out=True, message="ок", media=None, date=now)]
        got = asyncio.run(accounts.tg_scan(Client(), {"5": 10}))
        self.assertEqual([(c["chat"], c["text"]) for c in got],
                         [("1", "Владелец: ок\nСобеседник: как дела?"), ("5", None)])
        self.assertEqual((asked, got[0]["mine"]), ([1], now.timestamp()))


class FakeBox:
    def __init__(self, raw):
        self.raw, self.log, self.literal = raw, [], None

    def select(self, folder, readonly=False):
        self.log.append(("select", folder, readonly))
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        self.log.append((cmd, *a, self.literal))
        return ("OK", [b"5 7"]) if cmd == "SEARCH" else ("OK", [(b"x", self.raw), b")"])

    def logout(self):
        pass


class Mail(unittest.TestCase):
    def run_cmd(self, **args):
        m = EmailMessage()
        m["From"], m["Subject"] = "Аня <a@example.com>", "Счёт за декабрь"
        m.set_content("Привет")
        m.add_alternative("<style>x{}</style><p>Привет</p>", subtype="html")
        box, out = FakeBox(m.as_bytes()), io.StringIO()
        with mock.patch.object(accounts, "load", return_value={}), mock.patch.object(accounts, "mailboxes", return_value=[]), \
                mock.patch.object(accounts, "mail_connect", return_value=box), contextlib.redirect_stdout(out):
            accounts.mail(Namespace(**args))
        return box.log, out.getvalue()

    def test_search_is_readonly_and_does_not_mark_read(self):
        log, out = self.run_cmd(cmd="mail-search", query="счёт", limit=1)
        self.assertEqual(log[0], ("select", "INBOX", True))
        self.assertEqual(log[1][-1], "счёт".encode())
        self.assertTrue(all("PEEK" in x[2] for x in log if x[0] == "FETCH"))
        self.assertIn("7 |", out)
        self.assertIn("Счёт за декабрь", out)

    def test_list_uses_date(self):
        log, out = self.run_cmd(cmd="mail-list", days=2, limit=5)
        self.assertEqual(log[1][:2], ("SEARCH", "SINCE"))
        self.assertRegex(log[1][2], r"^\d\d-[A-Z][a-z]{2}-\d{4}$")
        self.assertIn("найдено 2", out)

    def test_read(self):
        log, out = self.run_cmd(cmd="mail-read", uid="7")
        self.assertTrue(log[0][2])
        self.assertIn("Привет", out)

    def test_html_only(self):
        m = EmailMessage()
        m.set_content("<style>x{}</style><p>Да &amp; нет</p>", subtype="html")
        self.assertEqual(accounts.body_text(m), ("Да & нет", False))


class RichPost(unittest.TestCase):
    def test_text_is_taken_from_blocks(self):
        rich = mock.Mock()
        rich.to_dict.return_value = {"_": "RichMessage", "blocks": [
            {"_": "P", "text": {"_": "TextConcat", "texts": [
                {"_": "TextBold", "text": {"_": "TextPlain", "text": "Привет, "}}, {"_": "TextPlain", "text": "мир"}]}},
            {"_": "V", "video_id": 5, "caption": {"text": {"_": "TextPlain", "text": "подпись"}}}]}
        self.assertEqual(accounts.rich_text(Namespace(rich_message=rich)), "Привет, мир\nподпись")
        self.assertEqual(accounts.rich_text(Namespace()), "")


class MailRetry(unittest.TestCase):
    def run_with(self, effects):
        out = io.StringIO()
        with mock.patch.object(accounts, "mail_once", side_effect=effects) as once, mock.patch.object(accounts, "load", return_value={}), \
                mock.patch.object(accounts, "mailboxes", return_value=[]), \
                mock.patch.object(accounts.time, "sleep"), contextlib.redirect_stdout(out):
            try:
                accounts.mail(Namespace(cmd="mail-list"))
                code = None
            except SystemExit as e:
                code = str(e)
        return once.call_count, out.getvalue(), code

    def test_broken_connection_is_retried_without_partial_output(self):
        def step(args, conf=None, n=[0]):
            n[0] += 1
            print("строка")
            if n[0] == 1:
                raise accounts.imaplib.IMAP4.abort("EOF")
        calls, out, code = self.run_with(step)
        self.assertEqual((calls, out.count("строка"), code), (2, 1, None))

    def test_gives_up_with_clear_message(self):
        calls, out, code = self.run_with(ConnectionResetError())
        self.assertEqual((calls, out), (4, ""))
        self.assertIn("не ответила", code)

    def test_refused_login_and_bad_certificate_are_not_retried(self):
        for error, word in ((accounts.LoginRefused(), "setup"), (ssl.SSLCertVerificationError("x"), "сертификат")):
            calls, _, code = self.run_with(error)
            self.assertEqual(calls, 1)
            self.assertIn(word, code)


class FakeSender(unittest.TestCase):
    def fake(self, *heads):
        raw = "".join(f"Authentication-Results: {h}\r\n" for h in heads) + "From: a@b.ru\r\n\r\nx"
        return accounts.is_fake(email.message_from_string(raw, policy=email.policy.default))

    def test_only_own_server_is_trusted(self):
        self.assertFalse(self.fake())
        self.assertTrue(self.fake("mx.google.com; dkim=fail header.i=@bank.ru"))
        self.assertFalse(self.fake("mx.google.com; dkim=pass; dmarc=pass", "evil.ru; dmarc=fail"))
        self.assertTrue(self.fake("mx.yandex.ru; dmarc=fail", "evil.ru; dmarc=pass"))

    def test_icloud_splits_results(self):
        self.assertTrue(self.fake("bimi.icloud.com; bimi=skipped", "dmarc.icloud.com; dmarc=fail"))


class Files(Base):
    package = inbox

    def test_secrets_are_private_even_if_file_was_open(self):
        p = self.home / "s.json"
        p.write_text("{}")
        p.chmod(0o644)
        with self.assertRaises(SystemExit):
            accounts.load(p)
        accounts.save_private(p, {"a": 1})
        self.assertEqual((stat.S_IMODE(p.stat().st_mode), accounts.load(p)), (0o600, {"a": 1}))

    def test_no_login_gives_clear_message(self):
        with self.assertRaises(SystemExit) as c:
            accounts.load(self.home / "mail.json")
        self.assertIn("setup", str(c.exception))

    def test_scan_error_does_not_show_foreign_text(self):
        with mock.patch.object(accounts, "mail", side_effect=ValueError("чужое письмо")), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")), self.assertRaises(SystemExit) as c:
            accounts.main(["mail-scan"])
        self.assertEqual(str(c.exception), "ValueError")


del Base

if __name__ == "__main__":
    unittest.main()

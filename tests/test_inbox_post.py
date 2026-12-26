"""Черновик с кнопкой «Отправить»: без сети, наружу ничего не уходит."""
import asyncio
import contextlib
import io
import json
import os
import sys
import unittest
from argparse import Namespace
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_common import Base  # noqa: E402

from zayka import config, persona  # noqa: E402
from zayka.api import Done, ZaykaError  # noqa: E402
from zayka.brains import common  # noqa: E402
from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts, post, sentry, setup  # noqa: E402

ANNA = {"chat": "5", "who": "Анна", "user": "anna", "contact": True, "same": [], "last": 7, "said": "Когда пришлёшь договор?", "mine": False}


class PostBase(Base):
    package = inbox
    config = {"quiet": []}

    def setUp(self):
        super().setUp()
        self.runs = []
        self.m.post.run = lambda did: self.runs.append(did) or self.answer
        self.answer = {"state": "sent"}

    def draft(self, *argv, text="Завтра утром", got=ANNA, turn=None):
        with mock.patch.object(post, "ask_accounts", return_value=got), mock.patch("sys.stdin", io.StringIO(text)), \
                mock.patch.dict(os.environ, {"ZAYKA_TURN": turn} if turn else {}), contextlib.redirect_stdout(io.StringIO()) as out:
            post.cli(list(argv or ("--to", "Анна")), self.home, {})
        return out.getvalue()

    def last(self):
        text, buttons = self.con.execute("SELECT text, buttons FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
        return text, json.loads(buttons or "[]")

    def press(self, verb, did=1):
        with self.con:
            return self.m.on_button(self.con, verb, str(did))

    def state(self, did=1):
        return self.con.execute("SELECT state FROM inbox_drafts WHERE id=?", (did,)).fetchone()[0]

    def later(self, seconds=11):
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET due=due-? WHERE state='ready'", (seconds,))
        self.m.post.step(self.con)

    def turn(self, source, mixed=0):
        with self.con:
            self.con.execute("INSERT INTO inbox(source,ext_id,text,status,turn,mixed) VALUES(?,?,'x','running',?,?)", (source, source + str(mixed), source + str(mixed), mixed))
        return source + str(mixed)


class Cards(PostBase):
    def test_card_shows_who_and_exact_text(self):
        out = self.draft(text="Скину <b>завтра</b>, 5 000 ₽ на https://a.ru", got={**ANNA, "same": ["@anna2"]})
        text, buttons = self.last()
        for part in ("Отправить: Анна?", "@anna, в контактах", "@anna2", "Когда пришлёшь договор?", "Скину &lt;b&gt;завтра&lt;/b&gt;, 5 000 ₽ на https://a.ru",
                     "Проверь ссылку и сумму", "Уйдёт от твоего имени."):
            self.assertIn(part, text)
        self.assertEqual([b[0] for b in buttons], ["Отправить", "Изменить", "Не надо"])
        self.assertIn("ничего не ушло", out)
        self.m.post.step(self.con)
        self.assertEqual(self.runs, [])

    def test_press_then_sent_once(self):
        self.draft("--to", "Анна", "--reply")
        self.assertIn("ответом", self.last()[0])
        got = self.press("send")
        self.assertIsInstance(got, Done)
        self.assertEqual(got.button, ["Отменить", "m:inbox:halt:1"])
        self.m.post.step(self.con)
        self.assertEqual(self.runs, [])         # ещё можно отменить
        self.assertEqual(self.press("send"), "Уже отправляю")
        self.later()
        self.later()
        self.assertEqual((self.runs, self.state()), ([1], "sent"))
        self.assertEqual(self.last()[0], "Отправила: Анна.")
        self.assertEqual(self.press("halt"), "Уже отправлено")
        self.assertEqual(self.press("send"), "Уже отправлено")
        self.assertEqual(self.con.execute("SELECT reply_to FROM inbox_drafts").fetchone()[0], 7)

    def test_cancel_and_stop_word(self):
        self.draft()
        self.press("send")
        self.assertEqual(self.press("halt"), "Не отправляю")
        self.later()
        self.draft()
        self.press("send", 2)
        with self.con:
            self.m.on_stop(self.con)
        self.later()
        self.assertEqual(self.runs, [])
        self.assertEqual(self.press("send", 2), "Уже отменено")

    def test_only_the_last_card_works(self):
        self.draft()
        self.draft(text="Другой")
        self.assertEqual(self.press("send", 1), "Есть черновик новее")
        self.assertIn("Отправлю", self.press("send", 2))

    def test_edit_takes_words_as_is(self):
        self.draft("--to", "Анна", "--reply")
        self.press("fix")
        with self.con:
            self.assertTrue(self.m.on_command(self.con, "Нет, лучше  в пятницу\nОлег"))
        text, _ = self.last()
        self.assertIn("Нет, лучше  в пятницу\nОлег", text)
        self.assertEqual(self.con.execute("SELECT state, reply_to FROM inbox_drafts ORDER BY id").fetchall(), [("old", 7), ("offered", 7)])
        with self.con:
            self.assertFalse(self.m.on_command(self.con, "Привет"))     # дальше обычный разговор
            self.press("fix", 2)
            self.assertFalse(self.m.on_command(self.con, "/help"))
            self.press("fix", 2)
            self.assertTrue(self.m.on_command(self.con, "я" * 2001))
            self.assertTrue(self.m.on_command(self.con, "Коротко"))

    def test_old_card_and_slow_mac(self):
        self.draft()
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET made=made-90000")
        self.assertIn("устарел", self.press("send"))
        self.draft()
        self.press("send", 2)
        self.later(400)                         # Mac спал: спрашиваем заново
        self.assertEqual(self.runs, [])
        self.assertIn("Не успела", self.last()[0])
        self.assertEqual(self.state(3), "offered")

    def test_new_message_means_ask_again(self):
        self.draft()
        self.press("send")
        self.answer = {"state": "stale", "last": 9, "said": "Уже не надо", "mine": False}
        self.later()
        text, buttons = self.last()
        self.assertIn("новое сообщение", text)
        self.assertIn("Уже не надо", text)
        self.assertEqual(self.con.execute("SELECT last, state FROM inbox_drafts WHERE id=2").fetchone(), (9, "offered"))

    def test_lost_connection_is_not_repeated_by_itself(self):
        self.draft()
        self.press("send")
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET state='wire'")
        self.answer = None
        self.m.post.step(self.con)
        self.assertEqual(self.state(), "unsure")
        self.assertEqual([b[0] for b in self.last()[1]], ["Отправить ещё раз", "Не надо"])
        key = self.con.execute("SELECT random_id FROM inbox_drafts").fetchone()
        self.m.post.step(self.con)
        self.assertEqual(self.runs, [1])
        self.press("anew")
        self.answer = {"state": "sent"}
        self.later()
        self.assertEqual((self.state(), self.con.execute("SELECT random_id FROM inbox_drafts").fetchone()), ("sent", key))

    def test_crash_before_sending(self):
        self.draft()
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET state='sending'")
        self.m.post.step(self.con)
        self.assertEqual((self.runs, self.state()), ([], "failed"))
        self.assertIn("Не ушло", self.last()[0])

    def test_refusal_and_limits(self):
        self.draft()
        self.press("send")
        self.answer = {"state": "failed", "why": "Telegram ограничил", "rest": 86400}
        self.later()
        self.assertIn("Telegram ограничил", self.last()[0])
        self.draft()
        self.assertIn("ограничил отправку", self.press("send", 2))
        self.put("inbox_post_off", 0)
        self.put("inbox_posts", {"day": sentry.day(), "n": post.DAY})
        self.assertIn("больше не могу", self.press("send", 2))
        self.assertEqual(self.state(2), "offered")

    def test_other_account_kills_cards(self):
        self.draft()
        setup.new_owner()
        self.assertEqual(self.press("send"), "Есть черновик новее")

    def test_texts_are_not_kept(self):
        self.draft()
        self.press("drop")
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET made=0")
        self.m.post.step(self.con)
        self.assertEqual(self.con.execute("SELECT text, more FROM inbox_drafts").fetchone(), ("", "{}"))


class Who(PostBase):
    def signal(self, kind="chat"):
        with self.con:
            return str(self.con.execute("INSERT INTO inbox_signals(kind,key,chat,state) VALUES(?,?,'5','sent')", (kind, kind)).lastrowid)

    def test_stranger_text_cannot_choose_the_reader(self):
        n = self.signal()
        for who in (self.turn("telegram", 1), self.turn("scout"), self.turn("button")):
            with self.assertRaises(SystemExit):
                self.draft("--to", "Анна", turn=who)
        self.draft("--signal", n, turn="button0")
        self.assertEqual(self.con.execute("SELECT chat, sid FROM inbox_drafts").fetchall(), [("5", 1)])
        self.draft("--again", "1", text="Иначе", turn="telegram1")
        self.assertEqual(self.state(2), "offered")
        with self.assertRaises(SystemExit):
            self.draft("--signal", self.signal("call"))

    def test_bad_text(self):
        for text in ("", "я" * 2001, "пароль: qwerty77"):
            with self.assertRaises(ZaykaError):
                self.draft(text=text)
        with self.assertRaises(ZaykaError):
            self.draft(got={"error": "Писать могу только людям"})
        self.assertEqual(self.notices(), [])

    def test_permissions(self):
        config.save({"modules": {"inbox": {"enabled": True}}})
        z = persona.cli_command() + " module inbox "
        tail = " <<'Т'\nтекст\nТ"
        may = lambda c, who: common.own(z + c + tail, who=who)
        self.assertTrue(may("draft --to 'Анна'", "telegram"))
        for who in ("telegram", "mixed", "button"):
            self.assertTrue(may("draft --signal 5 --reply", who), who)
        for who in ("mixed", "button", "scout", "plaud-part"):
            self.assertFalse(may("draft --to 'Анна'", who), who)
        for who in ("scout", "plaud-part"):
            self.assertFalse(may("draft --signal 5", who), who)
        for bad in ("draft 5", "draft --to=Анна", "draft --signal 5 --yes", "tg-send 5"):
            self.assertFalse(may(bad, "mixed"), bad)
        with self.assertRaises(SystemExit):
            inbox.cli(["tg-send"])


class Fake:
    """Telegram понарошку: что в чате нового и чем ответит на отправку."""
    def __init__(self, news=(), fail=None):
        self.news, self.fail, self.sent = list(news), fail, []

    async def get_input_entity(self, i):
        return i

    async def get_messages(self, who, **k):
        self.asked = k
        return self.news

    async def __call__(self, request):
        self.sent.append(request)
        if self.fail:
            raise self.fail


class Guard(unittest.TestCase):
    def test_only_that_very_request_and_once(self):
        went = []

        class Client:
            async def __call__(self, request, *a, **k):
                went.append(request)

        class Reader(Client):
            async def __call__(self, request, *a, **k):
                raise PermissionError
        SendMessageRequest = type("SendMessageRequest", (), {})
        s, letter = accounts.sender_class(Reader)(), SendMessageRequest()
        with self.assertRaises(PermissionError):
            asyncio.run(s(letter))
        s.letter = letter
        with self.assertRaises(PermissionError):
            asyncio.run(s(SendMessageRequest()))
        asyncio.run(s(letter))
        with self.assertRaises(PermissionError):
            asyncio.run(s(letter))
        self.assertEqual(went, [letter])
        self.assertNotIn("SendMessageRequest", accounts.TG_ALLOWED)


@unittest.skipUnless(find_spec("telethon"), "нужен Python с Telethon")
class Wire(PostBase):
    def setUp(self):
        super().setUp()
        from telethon.tl import types
        self.t = types
        self.draft("--to", "Анна", "--reply")
        self.press("send")
        self.con.execute("UPDATE inbox_drafts SET state='sending'")
        self.con.commit()

    def go(self, client, user=None):
        async def entity(peer):
            return user or self.t.User(id=5, access_hash=1, first_name="Анна")
        client.get_entity = entity
        return asyncio.run(accounts.tg_send(client, 1))

    def test_goes_exactly_as_shown(self):
        c = Fake()
        self.assertEqual(self.go(c)["state"], "sent")
        r, = c.sent
        self.assertEqual((r.message, r.reply_to.reply_to_msg_id, r.peer, c.asked["min_id"]), ("Завтра утром", 7, 5, 7))
        self.assertEqual(r.random_id, self.con.execute("SELECT random_id FROM inbox_drafts").fetchone()[0])
        self.assertEqual(self.state(), "wire")
        self.assertEqual(self.go(Fake())["state"], "unsure")        # второй раз сама не шлёт

    def test_not_sent(self):
        news = [Namespace(id=9, out=False, message="Стоп", media=None)]
        c = Fake(news)
        self.assertEqual(self.go(c), {"state": "stale", "last": 9, "said": "Стоп", "mine": False})
        for user in (self.t.User(id=5, bot=True), self.t.User(id=5, is_self=True), self.t.User(id=6), self.t.Chat(5, "x", None, 1, None, 1)):
            self.assertEqual(self.go(c, user)["state"], "failed")
        self.assertEqual((c.sent, self.state()), ([], "sending"))
        with self.con:
            self.con.execute("UPDATE inbox_drafts SET state='no'")
        self.assertEqual(self.go(c)["state"], "failed")

    def test_already_there(self):
        self.con.execute("UPDATE inbox_drafts SET state='wire'")
        self.con.commit()
        c = Fake([Namespace(id=9, out=True, message="Завтра утром", media=None)])
        self.assertEqual((self.go(c)["state"], c.sent), ("sent", []))

    def test_answers_of_telegram(self):
        from telethon import errors
        for e, state in ((errors.PeerFloodError(None), "failed"), (errors.FloodWaitError(None, capture=120), "failed"), (errors.RandomIdDuplicateError(None), "sent"),
                         (errors.UserIsBlockedError(None), "failed"), (ConnectionError(), "unsure"), (errors.ServerError(None, "x"), "unsure")):
            with self.con:
                self.con.execute("UPDATE inbox_drafts SET state='sending'")
            got = self.go(Fake(fail=e))
            self.assertEqual(got["state"], state, e)

    def test_not_from_a_turn(self):
        (self.home / "inbox").mkdir()
        accounts.save_private(self.home / "inbox" / "telegram.json", {"api_id": 1, "api_hash": "x"})
        with mock.patch.dict(os.environ, {"ZAYKA_TURN": "t"}), self.assertRaises(SystemExit):
            asyncio.run(accounts.telegram(accounts.parser().parse_args(["tg-send"])))


del Base, PostBase

if __name__ == "__main__":
    unittest.main()

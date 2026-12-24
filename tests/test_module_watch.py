"""Слежение за группами и каналами: без сети и настоящего Telegram."""
import asyncio
import contextlib
import io
import json
import os
import sys
import time
import unittest
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_inbox import SentryBase as _Base, letter  # noqa: E402

from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts, sentry, setup, text as T  # noqa: E402

GROUP, CHANNEL = "-1001", "-1002"


def item(msg, called=False, theme="аренда", text="Сдаю помещение в аренду", ago=3600):
    return {"msg": msg, "ts": time.time() - ago, "who": "Пётр", "called": called, "theme": None if called else theme, "text": text}


class WatchBase(_Base):
    def setUp(self):
        super().setUp()
        self.found = {"соседи": {"chat": GROUP, "name": "Соседи", "kind": "group", "last": 10},
                      "новости": {"chat": CHANNEL, "name": "Новости", "kind": "channel", "last": 50},
                      "аня": {"chat": "5", "name": "Аня", "kind": "user", "last": 1}}
        self.news = {}
        p = mock.patch.object(sentry, "ask_accounts", side_effect=lambda home, cfg, cmd, ask: self.found[ask])
        self.find = p.start()
        self.addCleanup(p.stop)
        mails = self.m.read
        self.m.read = lambda cmd, ask: self.tg(ask) if cmd == "tg-watch" else mails(cmd, ask)
        self.asked = []

    def tg(self, ask):
        self.asked.append(ask)
        return {c: self.news.get(c, {"last": w["last"], "items": []}) for c, w in ask.items()}

    def add(self, who, themes=""):
        return sentry.watch_add(self.con, self.home, {}, who, themes)

    def watch(self):
        self.m.watch_step(self.con)

    def think_all(self):
        self.put("inbox_watch_batch_at", 0)
        self.triage()


class Choice(WatchBase):
    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            inbox.cli(["watch", *argv])
        return out.getvalue().strip()

    def test_nothing_by_default(self):
        self.watch()
        self.assertEqual((self.asked, self.cli("list")), ([], "Ни за чем не слежу."))

    def test_add_list_change_remove(self):
        self.assertEqual(self.cli("add", "соседи"), "Слежу: группа «Соседи», только обращения к владельцу. Владельцу уже сказано.")
        self.assertIn("темы: аренда", self.cli("add", "новости", "Аренда"))
        self.put("inbox_watch", {**self.get("inbox_watch"), GROUP: {**self.get("inbox_watch")[GROUP], "last": 77}})
        self.cli("add", "соседи", "аренда, ремонт кровли")
        self.assertEqual(self.get("inbox_watch")[GROUP]["last"], 77)      # смена тем не возвращает к старому
        self.assertEqual(self.cli("list").splitlines(),
                         ["группа «Соседи», темы: аренда, ремонт кровли", "канал «Новости», темы: аренда"])
        self.assertRegex(self.cli("remove", "сосед"), "Больше не слежу: Соседи.*назови это в ответе")
        self.assertEqual(len(self.get("inbox_watch")), 1)
        with self.assertRaises(sentry.ScanError):
            self.cli("remove", "")

    def test_owner_sees_and_only_owner_may(self):
        self.cli("add", "соседи")
        text, buttons = self.con.execute("SELECT text, buttons FROM outbox").fetchone()
        self.assertEqual((text, json.loads(buttons)), ("<b>Слежу за чатом</b>\nгруппа «Соседи», только обращения к владельцу",
                                                       [["Не следи", f"m:inbox:unwatch:{GROUP}"]]))
        for source, mixed in (("scout", 0), ("plaud-part", 0), ("telegram", 1), ("button", 0)):
            with self.con:
                self.con.execute("DELETE FROM inbox")
                self.con.execute("INSERT INTO inbox(source,text,status,turn,mixed) VALUES(?,'x','running','t',?)", (source, mixed))
            for argv in (("add", "новости", "аренда"), ("remove", "соседи")):
                with self.subTest(source, argv=argv), mock.patch.dict(os.environ, {"ZAYKA_TURN": "t"}), self.assertRaisesRegex(SystemExit, "Сейчас нельзя"):
                    self.cli(*argv)
        self.assertEqual(list(self.get("inbox_watch")), [GROUP])
        with self.con:
            self.assertEqual([self.m.on_button(self.con, "unwatch", GROUP) for _ in range(2)], ["Больше не слежу", "Уже не слежу"])

    def test_refusals(self):
        for who, themes in (("аня", "x"), ("новости", ""), ("новости", " , ")):
            with self.assertRaises(sentry.ScanError):
                self.add(who, themes)
        self.assertIsNone(self.get("inbox_watch"))

    def test_service_answers_are_not_for_brain(self):
        for cmd in ("tg-watch", "tg-find", "tg-scan", "mail-scan"):
            with self.assertRaises(SystemExit):
                inbox.cli([cmd])

    def test_setup(self):
        with mock.patch.object(setup, "watch_add", side_effect=[sentry.ScanError("нет такого"), "группа"]) as add, \
                mock.patch("builtins.input", side_effect=["н", "н", "да", "ой", "", "соседи", "аренда", ""]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            setup.setup(self.home, {})
        self.assertEqual([c[0][3:] for c in add.call_args_list], [("ой", ""), ("соседи", "аренда")])
        self.assertIn("нет такого", out.getvalue())


class Watching(WatchBase):
    def setUp(self):
        super().setUp()
        self.add("соседи", "аренда")
        self.add("новости", "аренда")

    def rows(self):
        return self.con.execute("SELECT kind, who, body, state FROM inbox_signals ORDER BY id").fetchall()

    def test_goes_through_triage_with_reason(self):
        self.news = {GROUP: {"last": 12, "items": [item(12, called=True, text="Иван, ты где? пароль: qwerty77")]}}
        self.watch()
        self.watch()
        [(kind, who, body, state)] = self.rows()
        self.assertEqual((kind, who, state), ("group", "Пётр в «Соседи»", "new"))
        self.assertIn("[владельца упомянули или ответили ему]", body)
        self.assertNotIn("qwerty77", body)
        self.assertEqual(self.asked[-1][GROUP]["last"], 12)
        self.think_all()
        [i] = self.asks[-1][0]
        self.assertEqual((i["type"], i["from"]), ("группа", "Пётр в «Соседи»"))
        self.deliver()
        self.assertIn("В Telegram пишет Пётр в «Соседи»", self.sent()[0][0])

    def test_channel_is_never_urgent(self):
        self.news = {CHANNEL: {"last": 51, "items": [item(51, text="СРОЧНО суд и штраф за аренду")]}}
        self.watch()
        self.think_all()
        self.deliver()
        self.assertEqual((self.states(), self.sent()), (["digest"], []))
        self.assertIn("канал «Новости»", "\n".join(sentry.digest_text(self.con)[0]))

    def test_daily_limits_are_separate_and_mentions_go_first(self):
        self.m.cfg["watch_day"], self.m.cfg["watch_helper_day"] = 3, 1
        self.news = {GROUP: {"last": 20, "items": [item(20 - i) for i in range(4)] + [item(5, called=True, ago=9000)]}}
        self.watch()
        self.assertEqual(len(self.rows()), 3)
        self.assertIn("упомянули", self.rows()[0][2])
        self.assertEqual(self.get("inbox_watch")[GROUP]["last"], 20)       # лишнее пропущено, а не отложено
        self.think_all()
        self.assertEqual(len(self.asks), 1)
        self.m.cfg["watch_day"] = 9
        self.news = {GROUP: {"last": 30, "items": [item(30)]}}
        self.watch()
        self.w.mail.append(letter(11))
        self.w.top = 11
        self.scan()
        self.think_all()
        self.assertEqual([i["type"] for i in self.asks[-1][0]], ["письмо"])     # предел групп не тронул почту
        self.assertEqual(len(self.asks), 2)
        self.assertEqual(sentry.spent(self.con, "helper"), 1)

    def test_removed_chat_is_forgotten(self):
        self.news = {GROUP: {"last": 12, "items": [item(12)]}}
        self.watch()
        sentry.watch_remove(self.con, "Соседи")
        self.assertEqual(self.rows()[0][2:], ("", "closed"))
        self.think_all()
        self.assertEqual(self.asks, [])

    def test_lost_chat_does_not_stop_others(self):
        self.news = {CHANNEL: {"error": "ChannelPrivateError"}, GROUP: {"last": 12, "items": [item(12)]}}
        with self.assertRaisesRegex(sentry.ScanError, "Новости: ChannelPrivateError"):
            self.watch()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.get("inbox_watch")[CHANNEL]["last"], 50)

    def test_pause_and_status(self):
        self.put("inbox_pause", time.time() + 100)
        self.watch()
        self.assertEqual(self.asked, [])
        self.assertIn("Слежу за группами и каналами: 2", self.m.status(self.con))

    def test_personal_chats_scan_does_not_close_groups(self):
        self.news = {GROUP: {"last": 12, "items": [item(12)]}}
        self.watch()
        self.scan()
        self.assertEqual(self.states(), ["new"])


class Topics(unittest.TestCase):
    def test_topics(self):
        self.assertEqual(T.topics("Аренда,  ремонт   кровли;;аренда,!"), ["аренда", "ремонт кровли"])

    def test_match(self):
        for text in ("Сниму в аренду", "АРЕНДА!", "про арендаторов"):
            self.assertEqual(T.about(text, ["чай", "аренда"]), "аренда", text)
        self.assertEqual(T.about("кровлю ждёт ремонт", ["ремонт кровли"]), "ремонт кровли")
        for text in ("арена", "ремонт дороги", "случайно", "", None):
            self.assertIsNone(T.about(text, ["аренда", "ремонт кровли", "чай"]), text)


def msg(i, text="", out=False, mentioned=False, reply=None):
    return Namespace(id=i, message=text, out=out, mentioned=mentioned, reply_to_msg_id=reply, media=None,
                     date=datetime.now(timezone.utc), sender=Namespace(id=1, title="Пётр"))


class Client:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    async def get_input_entity(self, i):
        if i == 404:
            raise ValueError("нет")
        return i

    async def get_messages(self, peer, **k):
        self.calls.append(k)
        return self.pages.get(k.get("search") or ("mentions" if "filter" in k else ""), [])


class Reading(unittest.TestCase):
    def read(self, pages, kind="group", topics=("аренда",)):
        client = Client(pages)
        with mock.patch.object(accounts, "mentions", return_value="фильтр"), mock.patch.object(accounts, "WATCH_PAGE", 4):
            got = asyncio.run(accounts.tg_watch(client, {"1": {"kind": kind, "last": 10, "topics": list(topics)},
                                                         "404": {"kind": kind, "last": 7, "topics": []}}))
        self.assertEqual(got["404"], {"error": "ValueError"})
        json.dumps(got)
        return got["1"], client.calls

    def test_one_request_is_enough_for_quiet_chat(self):
        got, calls = self.read({"": [msg(13, "аренда гаража"), msg(12, "болтовня"), msg(11, "ты где?", mentioned=True)]})
        self.assertEqual(([i["msg"] for i in got["items"]], got["last"]), ([11, 13], 13))
        self.assertEqual(calls, [{"limit": 4, "min_id": 10}])

    def test_big_chat_is_searched_not_read(self):
        got, calls = self.read({"": [msg(100 - i, "шум") for i in range(4)], "mentions": [msg(20, "ты где?", mentioned=True)],
                                "аренда": [msg(30, "Аренда"), msg(30, "Аренда"), msg(9, "аренда")]})
        self.assertEqual(([i["msg"] for i in got["items"]], got["last"], len(calls)), ([20, 30], 100, 3))

    def test_own_and_answered_are_skipped(self):
        got, _ = self.read({"": [msg(13, "аренда", out=True, reply=11), msg(11, "ты где?", mentioned=True)]})
        self.assertEqual(got["items"], [])

    def test_channel_takes_only_topics(self):
        got, _ = self.read({"": [msg(12, "всем привет", mentioned=True), msg(11, "аренда " + "я" * 2000)]}, kind="channel")
        self.assertEqual([(i["msg"], i["who"], len(i["text"])) for i in got["items"]], [(11, "", 900)])


del WatchBase, _Base

if __name__ == "__main__":
    unittest.main()

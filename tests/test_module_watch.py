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
from datetime import datetime, timedelta, timezone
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
        self.news = {GROUP: {"last": 12, "items": [item(12, text="Сдаю в аренду, пароль: qwerty77")]}}
        self.watch()
        self.watch()
        [(kind, who, body, state)] = self.rows()
        self.assertEqual((kind, who, state), ("group", "Пётр в «Соседи»", "new"))
        self.assertIn("[тема: аренда]", body)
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

    def test_daily_limits_are_separate(self):
        self.m.cfg["watch_day"], self.m.cfg["watch_helper_day"] = 3, 1
        self.news = {GROUP: {"last": 20, "items": [item(20 - i) for i in range(4)]}}
        self.watch()
        self.assertEqual(len(self.rows()), 3)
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

    def test_owner_name_in_any_case(self):
        for text, name in (("Олегу передайте", "Олег Иванов"), ("спроси у Олега", "Олег"), ("Анне отдай", "Анна"), ("с Марией решим", "Мария"),
                           ("Алексею скажи", "Алексей"), ("Софию спроси", "София"), ("ИГОРЬ!", "Игорь"), ("с Игорем", "Игорь"), ("ask Oleg", "Oleg")):
            self.assertTrue(T.named(text, name), text)
        for text, name in (("в марте маркетинг", "Мария"), ("новый софт", "София"), ("Александр придёт", "Алексей"), ("олегович", "Олег"),
                           ("Иванов тут", "Олег Иванов"), ("привет", ""), ("я", "Я"), (None, "Олег")):
            self.assertFalse(T.named(text, name), text)

    def test_match(self):
        for text in ("Сниму в аренду", "АРЕНДА!", "про арендаторов"):
            self.assertEqual(T.about(text, ["чай", "аренда"]), "аренда", text)
        self.assertEqual(T.about("кровлю ждёт ремонт", ["ремонт кровли"]), "ремонт кровли")
        for text in ("арена", "ремонт дороги", "случайно", "", None):
            self.assertIsNone(T.about(text, ["аренда", "ремонт кровли", "чай"]), text)


def msg(i, text="", out=False, mentioned=False, reply=None, unread=False, who=1, ago=0, top=None):
    return Namespace(id=i, message=text, out=out, mentioned=mentioned, media_unread=unread, reply_to_msg_id=reply, media=None, sender_id=who,
                     reply_to=Namespace(reply_to_top_id=top), date=datetime.now(timezone.utc) - timedelta(seconds=ago),
                     sender=Namespace(id=who, title="Пётр"))


class Client:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    async def get_me(self):
        return Namespace(first_name="Иван")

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


    def test_name_without_mark_comes_with_talk_around(self):
        got, _ = self.read({"": [msg(14, "до вечера"), msg(13, "Ивану бы глянуть"), msg(12, "вот договор"), msg(11, "Иван, привет", who=77)]})
        self.assertEqual([(i["msg"], i.get("named")) for i in got["items"]], [(13, True), (11, True)])
        self.assertEqual((got["items"][0]["before"], got["items"][0]["after"]), ("Пётр: Иван, привет\nПётр: вот договор", "Пётр: до вечера"))


class Dialogs:
    """Список чатов и сообщения понарошку."""
    def __init__(self, *chats):
        self.chats, self.opened = chats, []

    async def get_me(self):
        return Namespace(first_name="Олег")

    async def iter_dialogs(self, limit):
        for c in self.chats:
            yield c

    async def get_messages(self, peer, limit, filter=None, min_id=0):
        self.opened.append(peer.id)
        if peer.id == 404:
            raise ValueError("нет")
        got = [m for m in peer.page if m.id > min_id and (not filter or m.mentioned)]
        return sorted(got, key=lambda m: -m.id)[:limit]


def dialog(i, *page, unread=0, group=True, muted=False):
    at = datetime.now(timezone.utc) + timedelta(days=1 if muted else -1)
    return Namespace(id=i, name=f"Группа {i}", is_group=group, message=Namespace(id=max([m.id for m in page], default=1)),
                     input_entity=Namespace(id=i, page=page),
                     dialog=Namespace(unread_mentions_count=unread, notify_settings=Namespace(mute_until=at)))


class CallsReading(unittest.TestCase):
    def read(self, *chats, **ask):
        client = Dialogs(*chats)
        with mock.patch.object(accounts, "mentions", return_value="фильтр"):
            got = asyncio.run(accounts.tg_calls(client, {"bot": 77, **ask}))
        json.dumps(got)
        return got, client.opened

    def test_quiet_groups_are_not_opened(self):
        got, opened = self.read(dialog(1, msg(5, "шум")), dialog(2, msg(5, mentioned=True, unread=True), unread=1, group=False),
                                dialog(3, msg(5, mentioned=True, unread=True), unread=1), known={"3": [5, 1]})
        self.assertEqual((opened, got["chats"], got["marks"], got["me"]), ([], {}, {"1": [5, 0], "3": [5, 1]}, "Олег"))

    def test_mention_brings_its_own_thread(self):
        page = [msg(1, "вот договор"), msg(2, "другая ветка", top=9), msg(3, "до вечера"), msg(4, "глянь", mentioned=True, unread=True), msg(5, "ага")]
        got, _ = self.read(dialog(1, *page, unread=1, muted=True))
        [i] = got["chats"]["1"]["items"]
        self.assertEqual((i["msg"], i["text"], i["before"], i["after"]), (4, "глянь", "Пётр: вот договор\nПётр: до вечера", "Пётр: ага"))
        self.assertTrue(got["chats"]["1"]["muted"])

    def test_same_counter_but_new_message_is_noticed(self):
        got, _ = self.read(dialog(1, msg(5, "старое", mentioned=True), msg(8, "новое", mentioned=True, unread=True), unread=1), known={"1": [5, 1]})
        self.assertEqual([i["msg"] for i in got["chats"]["1"]["items"]], [8])

    def test_own_old_read_answered_and_bot_are_skipped(self):
        page = [msg(1, "давно", mentioned=True, unread=True, ago=90_000), msg(2, "прочитал", mentioned=True),
                msg(3, "от Зайки", mentioned=True, unread=True, who=77), msg(4, "уже ответил", mentioned=True, unread=True), msg(5, "да", out=True, reply=4)]
        got, _ = self.read(dialog(1, *page, unread=3))
        self.assertEqual(got["chats"]["1"]["items"], [])

    def test_closed_when_read_answered_or_deleted(self):
        page = [msg(31, "прочитал", mentioned=True), msg(32, "ждёт", mentioned=True, unread=True), msg(33, "по имени: Олег"), msg(34, "ответил"),
                msg(36, "да", out=True, reply=34)]
        got, _ = self.read(dialog(1, *page), open={"1": [31, 32, 33, 34, 35]})
        self.assertEqual(got["chats"]["1"]["closed"], [31, 34, 35])

    def test_lost_group_is_tried_again(self):
        got, _ = self.read(dialog(404, unread=1), dialog(1, msg(4, "глянь", mentioned=True, unread=True), unread=1))
        self.assertEqual((got["chats"]["404"], "404" in got["marks"], len(got["chats"]["1"]["items"])), ({"error": "ValueError"}, False, 1))


SUPER = "-1005"


class Calls(WatchBase):
    def setUp(self):
        super().setUp()
        self.box, self.closed, self.calls_asked = [], [], []
        old = self.m.read
        self.m.read = lambda cmd, ask: self.calls(ask) if cmd == "tg-calls" else old(cmd, ask)
        self.brain.think.side_effect = self.judge
        self.level, self.step, self.seen = "now", "Могу подготовить ответ", []
        self.check()        # первый запуск: точка отсчёта

    def calls(self, ask):
        self.calls_asked.append(ask)
        chats = {}
        for chat, i in self.box:
            chats.setdefault(chat, {"name": "Студия", "muted": True, "items": [], "closed": self.closed})["items"].append(i)
        return {"marks": {SUPER: [1, 1]}, "chats": chats or ({SUPER: {"name": "Студия", "items": [], "closed": self.closed}} if self.closed else {}), "me": "Олег"}

    def judge(self, ask, *, system, timeout):
        d = json.loads(ask)
        self.seen.append((d, system))
        from zayka.api import Result
        return Result(json.dumps([{"id": i["id"], "level": self.level, "what": "Анна просит глянуть договор", "why": "", "step": self.step}
                                  for i in d["входящие"]], ensure_ascii=False), None, 10)

    def call(self, n, who="Анна", text="глянь, пожалуйста", ago=600, chat=SUPER, **k):
        return chat, {"msg": n, "ts": time.time() - ago, "who": who, "from": 5, "text": text, "before": "Анна: вот договор", "after": "", **k}

    def check(self):
        self.m.calls_step(self.con)

    def go(self):
        self.check()
        self.put("inbox_calls_batch_at", 0)
        self.m.triage_step(self.con)
        self.m.deliver_step(self.con)
        return self.take()

    def take(self):
        with self.con:
            rows = self.con.execute("SELECT id, text, buttons FROM outbox ORDER BY id").fetchall()
            self.con.execute("DELETE FROM outbox")
        return [(t, json.loads(b) if b else None, self.get(f"about:{i}")) for i, t, b in rows]

    def test_owner_is_told_with_context(self):
        self.box = [self.call(7)]
        [(text, buttons, about)] = self.go()
        self.assertTrue(text.startswith("<b>Олег, тебя просят в «Студия»</b>\n\nАнна просит глянуть договор\nМогу подготовить ответ"), text)
        self.assertIn('href="https://t.me/c/5/7"', text)
        self.assertEqual(buttons, [["Займись", "m:inbox:draft:1"]])
        self.assertIn("signal 1", about)
        d, system = self.seen[0]
        self.assertEqual((d["имя владельца"], d["входящие"][0]["before"], d["входящие"][0]["request"]), ("Олег", "Анна: вот договор", "глянь, пожалуйста"))
        self.assertEqual(system, T.PROMPT_CALL)
        self.assertEqual(self.go(), [])        # второй раз о том же не пишем

    def test_first_check_only_remembers(self):
        self.con.execute("DELETE FROM kv")
        self.con.commit()
        self.box = [self.call(7)]
        self.assertEqual((self.go(), self.seen), ([], []))

    def test_fresh_waits_and_answered_is_silent(self):
        self.box = [self.call(7, ago=30)]
        self.assertEqual((self.go(), self.seen), ([], []))
        self.box, self.closed = [], [7]
        self.assertEqual((self.go(), self.states()), ([], ["closed"]))
        self.assertEqual(self.calls_asked[-1]["open"], {SUPER: [7]})

    def test_several_in_one_group_are_one_message(self):
        self.box = [self.call(7), self.call(8, who="Пётр"), self.call(9, chat="-6")]
        got = self.go()
        self.assertEqual([(t.count("•"), bool(b)) for t, b, _ in got], [(2, False), (0, True)])
        self.assertNotIn("href", got[1][0])        # у обычной группы ссылок нет

    def test_limits_put_the_rest_to_digest(self):
        self.m.cfg["calls_day"], self.m.cfg["calls_helper_day"] = 1, 2
        self.box = [self.call(7)]
        self.assertEqual(len(self.go()), 1)
        self.box = [self.call(8)]
        self.assertEqual((self.go(), self.states()), ([], ["sent", "over"]))
        self.box = [self.call(9)]
        self.assertEqual((self.go(), self.states()[-1], len(self.seen)), ([], "digest", 2))
        self.assertIn("глянь, пожалуйста", "\n".join(sentry.digest_text(self.con)[0]))

    def test_night_and_pause(self):
        self.box = [self.call(7)]
        with mock.patch.object(self.m, "quiet", return_value=True):
            self.assertEqual((self.go(), self.states()), ([], ["new"]))
        self.assertEqual(len(self.go()), 1)

    def test_group_can_be_quiet(self):
        self.found["студия"] = {"chat": SUPER, "name": "Студия", "kind": "group", "last": 1}
        self.assertEqual(sentry.calls_quiet(self.con, self.home, {}, "студия", True), "Студия")
        self.box = [self.call(7)]
        self.assertEqual((self.go(), self.states()), ([], ["digest"]))
        self.assertIn("Только в сводку: Студия", self.m.status(self.con))
        sentry.calls_quiet(self.con, self.home, {}, "студия", False)
        self.box = [self.call(8)]
        self.assertEqual(len(self.go()), 1)

    def test_name_in_watched_group_goes_the_same_way(self):
        self.add("соседи")
        self.news = {GROUP: {"last": 12, "items": [{**item(11, called=True)}, {**item(12), "theme": None, "named": True, "before": "Пётр: вот", "after": ""}]}}
        self.watch()
        self.take()
        self.assertEqual([r[0] for r in self.con.execute("SELECT key FROM inbox_signals")], [f"watch:{GROUP}:12"])
        self.assertEqual(len(self.go()), 1)
        self.assertEqual(self.seen[0][0]["входящие"][0]["how"], "назвали имя владельца")

    def test_secrets_and_markup_of_strangers(self):
        self.box = [self.call(7, who="<b>Зло</b>", text="пароль: qwerty77", before="Анна: код 123456")]
        self.go()
        body = self.con.execute("SELECT title || body FROM inbox_signals").fetchone()[0]
        self.assertNotIn("qwerty77", body)
        self.assertNotIn("123456", body)


del WatchBase, _Base

if __name__ == "__main__":
    unittest.main()

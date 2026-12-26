"""Зайка в группах: без сети, настоящей модели и настоящих групп."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from zayka import config, store  # noqa: E402
from zayka.api import Context, Done, Result, ZaykaError  # noqa: E402
from zayka.modules import places  # noqa: E402
from zayka.modules.inbox import sentry  # noqa: E402
from zayka.modules.places import desk, mind  # noqa: E402
from zayka.telegram import ApiError  # noqa: E402

ME, BOT, ANN, G = 7, 99, 50, -1001


class FakeGroups:
    def __init__(self):
        self.sent, self.left, self.fail, self._me = [], [], None, {"id": BOT, "username": "zaya_bot", "first_name": "Зайка"}

    def me(self):
        return self._me

    def send(self, chat, text, reply_to=None, thread=None):
        if self.fail:
            raise self.fail
        self.sent.append((chat, text, reply_to, thread))
        return 1000 + len(self.sent)

    def fetch(self, fid):
        return b"data"

    def typing(self, chat, thread=None):
        pass

    def leave(self, chat):
        self.left.append(chat)


class FakeBrain:
    def __init__(self):
        self.asks, self.systems, self.images, self.out, self.hook = [], [], [], [], None

    def think(self, text, *, system, timeout=180, images=()):
        self.asks.append(json.loads(text)), self.systems.append(system), self.images.append(images)
        if self.hook:
            self.hook()
        got = self.out.pop(0) if self.out else {"reply": "Да, умеет."}
        return Result(got if isinstance(got, str) else json.dumps(got, ensure_ascii=False), None)


class Base(unittest.TestCase):
    inbox = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        env = mock.patch.dict(os.environ, {"ZAYKA_HOME": str(self.home), "OWNER_ID": str(ME)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ZAYKA_TURN", None)
        sec = mock.patch.object(config, "secrets", return_value={"OWNER_ID": str(ME)})
        sec.start()
        self.addCleanup(sec.stop)
        config.save({"modules": {"places": {"enabled": True}, "inbox": {"enabled": self.inbox}}})
        self.con = store.connect(desk.SCHEMA + (sentry.SCHEMA if self.inbox else ""))
        self.addCleanup(self.con.close)
        self.groups, self.brain, self.logs, self.n = FakeGroups(), FakeBrain(), [], 0
        self.m = desk.Places(Context(home=self.home, config={}, brain=self.brain, enqueue=store.enqueue, notify=store.notify,
                                     log=self.logs.append, say=lambda t: t.replace("{а|}", "а"), groups=self.groups, bot_id=BOT))

    def out(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def feed(self, upd):
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            self.m.on_outside(self.con, upd)

    def added(self, by=ME, status="member", chat=G, title="Маяк"):
        self.feed({"my_chat_member": {"chat": {"id": chat, "type": "supergroup", "title": title}, "from": {"id": by, "first_name": "Олег"},
                                      "old_chat_member": {"status": "left"}, "new_chat_member": {"status": status}}})

    def say(self, text="@zaya_bot умеет экспорт?", who=ANN, chat=G, **kw):
        self.n += 1
        self.feed({"message": {"message_id": self.n, "date": int(time.time()), "chat": {"id": chat, "type": "supergroup", "title": "Маяк"},
                               "from": {"id": who, "first_name": "Анна"}, "text": text, **kw}})
        return self.n

    def go(self):
        self.m.answer_step(self.con)
        self.m.send_step(self.con)

    def states(self):
        return [r[0] for r in self.con.execute("SELECT state FROM places_log WHERE kind='ask' ORDER BY id")]

    def turn(self, text, source="telegram", mixed=0):
        with self.con:
            self.con.execute("UPDATE inbox SET status='done'")
            self.con.execute("INSERT INTO inbox(source,ext_id,text,status,turn,mixed) VALUES(?,?,?,'running','t',?)", (source, os.urandom(4).hex(), text, mixed))
        os.environ["ZAYKA_TURN"] = "t"

    def cli(self, *argv, stdin=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            places.cli(list(argv))
        return out.getvalue()

    def press(self, verb="yes"):
        rid = self.con.execute("SELECT max(id) FROM places_log WHERE state='offered'").fetchone()[0]
        with self.con:
            return self.m.on_button(self.con, verb, str(rid))

    def place(self, what):
        return self.con.execute(f"SELECT {what} FROM places WHERE chat=?", (str(G),)).fetchone()[0]


class Answers(Base):
    def test_added_by_owner_answers_everyone(self):
        self.added()
        self.assertIn("Я в группе «Маяк»", self.out()[0])
        mid = self.say()
        self.go()
        self.assertEqual(self.groups.sent, [(str(G), "Да, умеет.", mid, None)])
        self.assertEqual(self.states(), ["sent"])
        self.assertTrue(self.brain.asks[0]["первый раз здесь"])

    def test_added_by_stranger_waits_for_owner(self):
        self.added(by=ANN)
        self.say(), self.go()
        self.assertEqual((self.groups.sent, len(self.out())), ([], 1))
        with self.con:
            self.assertIsInstance(self.m.on_button(self.con, "join", str(G)), Done)
        self.go()
        self.assertEqual(len(self.groups.sent), 1)

    def test_who_is_called(self):
        self.added()
        for kw in ({"text": "просто болтаем"}, {"text": "@zaya_bot2 привет"}, {"text": "у нас есть зайка"}):
            self.say(**kw)
        self.assertEqual(self.states(), [])
        self.say("Зайка, привет"), self.say("а это?", reply_to_message={"message_id": 1, "from": {"id": BOT}, "text": "я"})
        self.say("", caption="@zaya_bot глянь", photo=[{"file_id": "p"}])
        self.say("бот", **{"from": {"id": 5, "is_bot": True}})
        self.assertEqual(len(self.states()), 3)

    def test_group_words_never_become_commands(self):
        self.added()
        self.say("@zaya_bot стоп")
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox").fetchone()[0], 0)

    def test_request_has_nothing_personal(self):
        self.added()
        with self.con:
            store.put(self.con, "foreign", [{"text": "личное-1"}])
            desk.set_place(self.con, str(G), project="", about="Экспорт есть")
        self.added(chat=-1002, title="Соседняя")
        self.say(), self.go()
        everything = json.dumps(self.brain.asks, ensure_ascii=False) + "".join(self.brain.systems)
        for bad in ("личное-1", "Соседняя", str(Path.home()), str(self.home)):
            self.assertNotIn(bad, everything)
        self.assertIn("Экспорт есть", everything)

    def test_prices_only_from_reference(self):
        self.added()
        self.brain.out = [{"reply": "Стоит 5000 ₽"}, {"reply": "Стоит 5 000 ₽"}]
        self.say("@zaya_bot сколько?"), self.go()
        self.assertNotIn("5000", self.groups.sent[0][1])
        with mock.patch.object(sentry, "night", return_value=False):
            self.m.held_step(self.con)
        self.assertIn("Анна спрашивает", self.out()[-1])
        with self.con:
            desk.set_place(self.con, str(G), about="Цена 5000 руб")
        self.say("@zaya_bot сколько?"), self.go()
        self.assertEqual(self.groups.sent[1][1], "Стоит 5 000 ₽")

    def test_picture_sent_just_before_the_call(self):
        self.added()
        fake = mock.Mock(read=lambda kind, name, data, cfg: {"image": b"png"} if kind == "photo" else {"text": "слова"})
        with mock.patch.dict(sys.modules, {"zayka.modules.places.attach": fake}), mock.patch.object(places, "attach", fake, create=True):
            self.say("", photo=[{"file_id": "p"}])
            self.say("@zaya_bot что тут?"), self.go()
            self.assertEqual(self.brain.images[-1], [b"png"])
            self.say("@zaya_bot послушай", reply_to_message={"message_id": 3, "from": {"id": 8, "first_name": "Пётр"}, "voice": {"file_id": "v"}}), self.go()
            self.assertEqual(self.brain.asks[-1]["вложения"][0]["текст"], "слова")

    def test_limits_pause_stop(self):
        self.added()
        self.m.cfg["person_hour"] = 2
        for _ in range(4):
            self.say()
        self.assertEqual(self.states(), ["new", "new", "over", "over"])
        with self.con:
            self.m.on_stop(self.con)
        self.go()
        self.assertEqual(self.groups.sent, [])
        with self.con:
            desk.set_place(self.con, str(G), pause=time.time() + 100)
        self.say(who=51), self.go()
        self.assertEqual((self.states()[-1], self.groups.sent), ("skip", []))

    def test_stop_while_thinking(self):
        self.added()

        def stop():
            con = store.connect()
            with con:
                self.m.on_stop(con)
            con.close()
        self.brain.hook = stop
        self.say(), self.go()
        self.assertEqual((self.states(), self.groups.sent), (["skip"], []))

    def test_old_question_is_not_answered(self):
        self.added()
        self.say(date=int(time.time()) - 4000), self.go()
        self.assertEqual((self.states(), self.brain.asks), (["late"], []))

    def test_bad_answer_is_retried_then_told(self):
        self.added()
        self.brain.out = ["чушь"] * 9
        self.say()
        for _ in range(4):
            self.go()
            with self.con:
                self.con.execute("UPDATE places_log SET due=0")
        self.assertEqual((self.states(), len(self.brain.asks)), (["failed"], 6))
        self.assertIn("не получилось ответить", self.out()[-1])

    def test_facts_keep_author_and_limits(self):
        self.added()
        for i in range(35):
            with self.con:
                self.m.learn(self.con, str(G), [f"факт {i}", f"факт {i}"], {"who_id": ANN, "who": "Анна", "msg": i})
        self.assertEqual(self.con.execute("SELECT count(*), min(who) FROM places_facts").fetchone(), (30, "Анна"))
        self.say(), self.go()
        self.assertEqual(self.brain.asks[0]["заметки"][0]["кто сказал"], "Анна")


class Sending(Base):
    def setUp(self):
        super().setUp()
        self.added()
        self.say()
        self.m.answer_step(self.con)

    def error(self, code=0, unsure=False, about=""):
        e = ApiError("x")
        e.code, e.unsure, e.about = code, unsure, about
        self.groups.fail = e
        self.m.send_step(self.con)

    def test_unsure_is_not_repeated(self):
        self.error(unsure=True)
        self.groups.fail = None
        self.m.send_step(self.con)
        self.assertEqual((self.states(), self.groups.sent), (["unsure"], []))
        self.assertIn("Не знаю, дошло ли", self.out()[-1])

    def test_no_connection_is_repeated(self):
        self.error()
        self.assertEqual(self.states(), ["ready"])

    def test_kicked(self):
        self.error(403)
        self.assertEqual(self.place("state"), "off")

    def test_restart_in_the_middle(self):
        with self.con:
            self.con.execute("UPDATE places_log SET state='sending'")
        again = desk.Places(self.m.ctx)
        again.send_step(self.con)
        self.assertEqual((self.states(), self.groups.sent), (["unsure"], []))

    def test_supergroup(self):
        with self.con:
            desk.set_place(self.con, str(G), about="знания")
        for upd in ({"chat": {"id": G, "type": "group"}, "migrate_to_chat_id": -100555}, {"chat": {"id": -100555, "type": "supergroup"}, "migrate_from_chat_id": G}):
            self.feed({"message": {"message_id": 1, "from": {"id": 1}, **upd}})
        self.assertEqual(self.con.execute("SELECT chat, about FROM places").fetchall(), [("-100555", "знания")])
        self.m.send_step(self.con)
        self.assertEqual(self.groups.sent[0][::2], ("-100555", None))


class Owner(Base):
    def setUp(self):
        super().setUp()
        self.added()

    def test_draft_goes_only_after_button(self):
        self.turn("скажи им, что завтра")
        self.cli("draft", "маяк", stdin="Завтра в 10")
        self.cli("draft", "маяк", stdin="Завтра в 11")
        self.m.send_step(self.con)
        self.assertEqual(self.groups.sent, [])
        self.assertIsInstance(self.press(), Done)
        self.assertIsNone(self.press())
        self.m.send_step(self.con), self.m.send_step(self.con)
        self.assertEqual([s[1] for s in self.groups.sent], ["Олег передаёт: Завтра в 11"])

    def test_two_drafts_to_one_message(self):
        for text in ("раз", "два"):
            places.offer(self.con, str(G), "draft", "x", "y", text=text, msg=5)
            self.press()
        self.m.send_step(self.con), self.m.send_step(self.con)
        self.assertEqual([s[1:3] for s in self.groups.sent], [("раз", 5), ("два", 5)])

    def test_reference_needs_button(self):
        self.turn("вот справка")
        self.cli("about", "Маяк", stdin="Экспорт есть")
        self.assertEqual(self.place("about"), "")
        self.press()
        self.assertEqual(self.place("about"), "Экспорт есть")

    def test_manner_without_button_only_in_owners_words(self):
        self.turn("В Маяке отвечай на вы, без смайлов!")
        self.cli("manner", "Маяк", stdin="отвечай на вы, без смайлов")
        self.assertEqual(self.place("manner"), "отвечай на вы, без смайлов")
        self.cli("manner", "Маяк", stdin="отвечай на вы, почта владельца a@b.ru")
        self.assertEqual(self.place("manner"), "отвечай на вы, без смайлов")
        self.turn("отвечай грубо", mixed=1)
        self.cli("manner", "Маяк", stdin="отвечай грубо")
        self.assertEqual(self.place("manner"), "отвечай на вы, без смайлов")

    def test_foreign_turn_can_only_quiet(self):
        self.turn("x", mixed=1)
        self.cli("pause", "Маяк", "30")
        self.assertGreater(self.place("pause"), time.time())
        self.cli("resume", "Маяк")
        self.assertGreater(self.place("pause"), time.time())
        with self.assertRaises(ZaykaError):
            self.cli("project", "Маяк", "/tmp")
        self.turn("x", source="scout")
        with self.assertRaises(ZaykaError):
            self.cli("draft", "Маяк", stdin="x")

    def test_secret_does_not_leave(self):
        with self.assertRaises(ZaykaError):
            self.cli("draft", "Маяк", stdin="пароль: Qwerty12345")

    def test_leave(self):
        self.cli("leave", "Маяк")
        self.assertEqual(self.place("state"), "on")
        self.press()
        self.m.warm_step(self.con)
        self.assertEqual((self.place("state"), self.groups.left), ("off", [str(G)]))

    def test_reading_marks_turn(self):
        self.turn("что там")
        self.assertIn("Маяк", self.cli("list"))
        self.assertFalse(store.seen(self.con, "t"))
        self.cli("log", "Маяк")
        self.assertTrue(store.seen(self.con, "t"))


class Project(Base):
    """Настоящий поиск в настоящей папке: от просьбы владельца до ответа людям."""
    def setUp(self):
        super().setUp()
        self.added()
        self.dir = Path(self.home.parent) / "shop"
        self.dir.mkdir()
        (self.dir / "README.md").write_text("Возврат товара занимает три дня.\n")
        (self.dir / ".env").write_text("X=1")

    def open(self):
        self.turn("база знаний Маяка это папка shop")
        self.cli("project", "Маяк", str(self.dir))
        self.press()

    def test_card_then_two_step_answer(self):
        self.open()
        self.assertIn("Открыть группе «Маяк» проект «shop»?", self.out()[-1])
        self.brain.out = [{"reply": "", "look": {"words": ["возврат"], "files": []}}, {"reply": "Три дня."}]
        self.say("@zaya_bot сколько идёт возврат?"), self.go()
        self.assertEqual(self.brain.asks[0]["файлы проекта"], ["README.md"])
        self.assertIn("три дня", self.brain.asks[1]["найдено в проекте"][0]["text"])
        self.assertEqual(self.groups.sent[-1][1], "Три дня.")
        self.assertNotIn(str(self.dir), json.dumps(self.brain.asks))

    def test_closed_while_thinking(self):
        self.open()
        self.brain.out = [{"reply": "", "look": {"words": ["возврат"], "files": []}}, {"reply": "Три дня."}]

        def close():
            con = store.connect()
            with con:
                desk.set_place(con, str(G), project="", root="")
            con.close()
        self.brain.hook = lambda: len(self.brain.asks) == 2 and close()
        self.say("@zaya_bot возврат?"), self.go()
        self.assertEqual(self.groups.sent, [])

    def test_moved_folder_is_told_and_trouble_is_not(self):
        self.open()
        from zayka.modules.places import project
        with mock.patch.object(project, "names", side_effect=ZaykaError("git")):
            self.say(), self.go()
        self.assertEqual(self.place("project"), str(self.dir.resolve()))
        self.dir.rename(self.dir.parent / "other")
        self.say(), self.go()
        self.assertEqual((self.place("project"), len(self.groups.sent)), ("", 2))
        self.assertIn("больше не открывается", self.out()[-1])


class WithInbox(Base):
    inbox = True

    def test_request_goes_the_common_way(self):
        self.added()
        self.brain.out = [{"reply": "Уточню", "ask_owner": "Анна просит скидку"}]
        mid = self.say(), self.go()
        sid, key, state = self.con.execute("SELECT id, key, state FROM inbox_signals").fetchone()
        self.assertEqual((key, state), (f"place:{G}:{mid[0]}", "now"))
        self.turn("Займись", source="button")
        self.cli("draft", "--signal", str(sid), stdin="Скидки нет")
        self.press(), self.m.send_step(self.con)
        self.assertEqual(self.groups.sent[-1][1:3], ("Олег передаёт: Скидки нет", mid[0]))

    def test_both_called_told_once(self):
        self.added()
        call = lambda i: sentry.Inbox.call(self.con, str(G), "Маяк", {"msg": i, "who": "Анна", "text": "глянь", "ts": time.time()}, "отметили")
        a = self.say()
        with self.con:
            call(a)
        self.go()
        sentry.Inbox.answered(self.con)
        self.assertEqual(self.con.execute("SELECT state FROM inbox_signals").fetchall(), [("closed",)])
        self.brain.out = [{"reply": "Уточню", "ask_owner": "нужен ты"}]
        b = self.say()
        with self.con:
            call(b)
            self.con.execute("UPDATE inbox_signals SET state='sent' WHERE key=?", (f"watch:{G}:{b}",))
        self.go()
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox_signals WHERE key LIKE 'place:%'").fetchone()[0], 0)


class Evening(Base):
    def setUp(self):
        super().setUp()
        self.added()
        self.items = [{"msg": 5, "who_id": ANN, "who": "Анна", "at": time.time(), "text": "Договор беру я, до пятницы"}]
        p = mock.patch.object(sentry, "ask_accounts", side_effect=lambda *a: {"items": self.items, "cut": False})
        self.read = p.start()
        self.addCleanup(p.stop)
        self.brain.out = [{"summary": "• Договор за Анной", "facts": [{"fact": "Договор ведёт Анна", "msg": 5}, {"fact": "выдумка", "msg": 777}]}]

    def due(self, to):
        with self.con:
            desk.set_place(self.con, str(G), digest=json.dumps({"to": to, "hour": time.localtime().tm_hour}))
        self.m.digest_step(self.con), self.m.digest_step(self.con)
        self.m.send_step(self.con)

    def test_to_group_once_with_facts(self):
        self.due("group")
        self.assertEqual([s[1] for s in self.groups.sent], ["Что было сегодня\n\n• Договор за Анной"])
        self.assertEqual(self.con.execute("SELECT fact, who, msg FROM places_facts").fetchall(), [("Договор ведёт Анна", "Анна", 5)])
        self.assertEqual(len(self.brain.asks), 1)

    def test_to_owner(self):
        self.due("me")
        self.assertEqual(self.groups.sent, [])
        self.assertIn("«Маяк» за день", self.out()[-1])

    def test_quiet_day_costs_nothing(self):
        self.items = []
        self.due("group")
        self.assertEqual((self.brain.asks, self.groups.sent, len(self.out())), ([], [], 1))

    def test_failure_is_told_once(self):
        self.read.side_effect = sentry.ScanError("x")
        for _ in range(5):
            self.due("me")
            with self.con:
                store.put(self.con, f"places_digest:{G}", {**store.get(self.con, f"places_digest:{G}"), "at": 0})
        self.assertEqual((self.read.call_count, sum("не вышла" in t for t in self.out())), (3, 1))


class Critics(Base):
    """Найденное критиками: каждое было настоящей ошибкой."""
    inbox = True

    def test_seen_foreign_text_needs_a_button(self):
        self.added()
        self.turn("что спрашивали в Маяке?")
        self.cli("pause", "Маяк")
        self.cli("log", "Маяк")
        self.cli("resume", "Маяк")
        self.assertGreater(self.place("pause"), time.time())

    def test_same_name_group_does_not_win(self):
        self.added(title="Маяк команда"), self.added(chat=-1002, title="Маяк")
        with self.assertRaises(ZaykaError):
            self.cli("draft", "маяк", stdin="x")

    def test_rename_kills_the_card(self):
        self.added()
        self.cli("draft", "Маяк", stdin="секретно")
        rid = self.con.execute("SELECT id FROM places_log").fetchone()[0]
        self.feed({"message": {"message_id": 1, "chat": {"id": G, "type": "supergroup", "title": "Другое"}, "from": {"id": ANN}, "text": "x"}})
        with self.con:
            self.assertIsNone(self.m.on_button(self.con, "yes", str(rid)))

    def test_late_question_keeps_its_message(self):
        self.added()
        self.n = 50
        mid = self.say(date=int(time.time()) - 4000)
        self.go()
        sid, key, title = self.con.execute("SELECT id, key, title FROM inbox_signals").fetchone()
        self.assertEqual((key, "экспорт" in title), (f"place:{G}:{mid}", True))
        self.assertEqual(places.signal(self.con, str(sid)), (str(G), mid))

    def test_nobody_speaks_for_the_owner(self):
        self.assertEqual(mind.check("Олег передаёт: встреча отменена", "")[0], "")
        self.assertEqual(desk.nick("Олег (хозяин): «я»"), "Олег хозяин я")
        self.added()
        self.say(who=ME), self.go()
        self.assertIn("это сам хозяин", self.brain.asks[0]["пишет"])

    def test_useful_numbers_pass(self):
        for text in ("Согласна на 100%", "НДС 20%", "Встречаемся в 5 к метро", "Есть бесплатный тариф у Figma"):
            self.assertTrue(mind.check(text, "")[0], text)
        for text in ("Скидка будет 15%", "сделаем на 15% дешевле"):
            self.assertFalse(mind.check(text, "")[0], text)

    def test_talkative_group_goes_to_digest(self):
        self.added()
        with self.con:
            for i in range(8):
                self.m.to_owner(self.con, str(G), i, "Анна", "просит")
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox_signals WHERE state='now'").fetchone()[0], 5)

    def test_adding_again_and_again_is_quiet(self):
        for _ in range(6):
            self.added(by=ANN), self.added(by=ANN, status="kicked")
        self.assertEqual(len(self.out()), 1)

    def test_two_drafts_to_different_people_live(self):
        self.added()
        for msg in (5, 6):
            places.offer(self.con, str(G), "draft", "x", "y", text=str(msg), msg=msg)
        self.assertEqual(self.con.execute("SELECT count(*) FROM places_log WHERE state='offered'").fetchone()[0], 2)

    def test_album_and_channel_author(self):
        self.added()
        for i in range(2):
            self.say("", photo=[{"file_id": f"p{i}"}], media_group_id="a")
        self.say("", caption="@zaya_bot что тут?", photo=[{"file_id": "p2"}], media_group_id="a", sender_chat={"id": -5, "title": "Канал"},
                 **{"from": {"id": 136817688, "is_bot": True}})
        more, who = self.con.execute("SELECT more, who FROM places_log").fetchone()
        self.assertEqual(([f["id"] for f in json.loads(more)["files"]], who), (["p0", "p1", "p2"], "Канал"))

    def test_name_survives_restart(self):
        self.added()
        self.m.warm_step(self.con)
        self.groups._me = None
        self.say()
        self.assertEqual(self.states(), ["new"])

    def test_supergroup_while_thinking(self):
        self.added()

        def move():
            con = store.connect()
            with con:
                self.m.migrate(con, str(G), "-100777")
            con.close()
        self.brain.hook = move
        self.say(), self.go()
        self.assertEqual(self.groups.sent[0][0], "-100777")

    def test_leave_is_repeated_until_done(self):
        self.added()
        self.cli("leave", "Маяк")
        self.assertEqual(str(self.press()), "Выхожу")
        self.groups.leave = lambda chat: None
        self.m.warm_step(self.con)
        self.assertEqual(store.get(self.con, "places_leave"), {str(G): 1})
        self.groups.leave = lambda chat: True
        self.m.warm_step(self.con)
        self.assertEqual(store.get(self.con, "places_leave"), {})

    def test_long_outage_does_not_lose_approved_text(self):
        self.added()
        places.offer(self.con, str(G), "draft", "x", "y", text="важное")
        self.press()
        self.groups.fail = ApiError("нет сети")
        for _ in range(40):
            with self.con:
                self.con.execute("UPDATE places_log SET due=0")
            self.m.send_step(self.con)
        self.groups.fail = None
        with self.con:
            self.con.execute("UPDATE places_log SET due=0")
        self.m.send_step(self.con)
        self.assertEqual([x[1] for x in self.groups.sent], ["важное"])


class Held(Base):
    """Ответ не прошёл проверку: хозяин видит его, причину и кнопки."""
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(sentry, "night", return_value=False),):
            self.night = p.start()
            self.addCleanup(p.stop)
        self.added()

    def ask(self, reply="Стоит 5000 ₽", text="@zaya_bot сколько стоит?", **kw):
        self.brain.out = [{"reply": reply}]
        mid = self.say(text, **kw)
        self.go()
        self.m.held_step(self.con)
        return mid

    def tap(self, verb):
        got = self.press(verb)
        self.m.send_step(self.con)
        return got

    def test_card_and_send_once(self):
        mid = self.ask()
        self.assertEqual(self.groups.sent[-1][1], "Точно не знаю, уточню и вернусь с ответом.")
        card = self.out()[-1]
        for part in ("Не отправила ответ в «Маяк»", "Анна спрашивает: «@", "Стоит 5000 ₽", "цены «5000 ₽» нет в справке"):
            self.assertIn(part, card)
        rid = self.con.execute("SELECT id FROM places_log WHERE state='offered'").fetchone()[0]
        self.assertIsInstance(self.tap("yes"), Done)
        self.assertEqual(self.groups.sent[-1], (str(G), "Стоит 5000 ₽", mid, None))
        with self.con:
            self.assertIsNone(self.m.on_button(self.con, "yes", str(rid)))
        self.assertEqual(self.place("about"), "")

    def test_owner_sees_the_reason_of_his_own_question(self):
        self.night.return_value = True          # о своём вопросе узнаёт и ночью
        self.ask(who=ME)
        self.assertEqual(self.groups.sent[-1][1], "Написала тебе в личку.")
        self.assertIn("Ты спросил", self.out()[-1])

    def test_remember(self):
        self.ask()
        self.assertIn("в справку добавлено", self.tap("keep"))
        self.assertEqual(self.place("about"), "На вопрос «zaya_bot сколько стоит?»: Стоит 5000 ₽")
        self.ask("Стоит 5 тыс")
        self.assertEqual(self.groups.sent[-1][1], "Стоит 5 тыс")
        self.ask("Стоит 700 ₽", "@zaya_bot скидка 90% всем?")
        self.tap("keep")
        self.assertNotIn("90", self.place("about"))
        with self.con:
            desk.set_place(self.con, str(G), about="а" * desk.ABOUT)
        self.ask("Стоит 800 ₽")
        self.assertIn("заполнена", self.tap("keep"))
        self.assertEqual((self.groups.sent[-1][1], len(self.place("about"))), ("Стоит 800 ₽", desk.ABOUT))

    def test_old_cards_and_no(self):
        self.ask()
        with self.con:
            self.con.execute("UPDATE places_log SET at=at-90000 WHERE state='offered'")
        self.assertIsNone(self.press("yes"))
        n = len(self.groups.sent)
        self.ask(who=51)
        self.tap("no")
        self.assertEqual(len(self.groups.sent), n + 1)      # только «уточню»

    def test_night_waits_and_limits(self):
        self.night.return_value = True
        n = len(self.out())
        self.ask()
        self.assertEqual(len(self.out()), n)
        self.night.return_value = False
        self.m.held_step(self.con)
        self.assertIn("Не отправила", self.out()[-1])
        self.ask()                      # второй вопрос того же человека, пока первый ждёт
        self.assertIn("Тебя просят", self.out()[-1])
        for who in range(60, 70):
            self.ask(who=who)
        self.assertEqual(self.con.execute("SELECT count(*) FROM places_log WHERE state='offered'").fetchone()[0], desk.HELD_CHAT)

    def test_whose_numbers_are_trusted(self):
        to = {"message_id": 900, "from": {"id": ME, "first_name": "Олег"}, "text": "Скидка 2000 ₽"}
        self.ask("Скидка 2000 ₽", reply_to_message=to)
        self.assertEqual(self.groups.sent[-1][1], "Скидка 2000 ₽")
        self.ask("Стоит 300 ₽", "@zaya_bot 300 ₽, да?", who=ME)
        self.assertEqual(self.groups.sent[-1][1], "Стоит 300 ₽")
        for kw in ({"text": "@zaya_bot 400 ₽, да?"}, {"reply_to_message": {**to, "text": "400 ₽", "forward_date": 1}}, {"reply_to_message": {**to, "text": "400 ₽", "from": {"id": 51, "first_name": "Олег"}}},
                   {"reply_to_message": {**to, "text": "400 ₽", "from": {"id": BOT, "first_name": "Зайка"}}}):
            self.ask("Стоит 400 ₽", **kw)
            self.assertNotIn("400", self.groups.sent[-1][1], kw)

    def test_key_is_never_shown(self):
        from zayka.modules.places import project
        with mock.patch.object(project, "leak", return_value="в ответе похоже на ключ или пароль"), mock.patch.object(project, "names", return_value=["a.md"]), \
                mock.patch.object(project, "look", return_value=[{"name": "a.md", "text": "x"}]):
            with self.con:
                desk.set_place(self.con, str(G), project="/x", root="/x")
            self.brain.out = [{"reply": "", "look": {"words": ["x"]}}, {"reply": "ТАЙНА"}]
            self.say(who=ME), self.go(), self.m.held_step(self.con)
        self.assertIn("похоже на ключ", self.out()[-1])
        self.assertNotIn("ТАЙНА", str(self.out()) + str(self.logs) + str(self.con.execute("SELECT group_concat(answer||more) FROM places_log").fetchone()))
        self.assertEqual(self.con.execute("SELECT count(*) FROM places_log WHERE state='offered'").fetchone()[0], 0)

    def test_stop_makes_no_card(self):
        self.brain.hook = lambda: self.con.execute("UPDATE places_log SET state='skip'") and self.con.commit()
        n = len(self.out())
        self.ask()
        self.assertEqual(len(self.out()), n)

    def test_reason_in_log(self):
        self.ask()
        self.turn("что было")
        self.assertIn("нет в справке", self.cli("log", "Маяк"))


class Checks(unittest.TestCase):
    def test_same_price_written_differently(self):
        for text, known, ok in (("1000 руб", "1000, 2000 руб", 1), ("5 тыс", "5000 руб", 1), ("5000 ₽", "5000.00 руб", 1), ("С 15.01.2026 5000 руб", "5000 руб", 1), ("бесплатно", "Доставка бесплатная", 1),
                                ("5к ₽", "5 000 руб", 1), ("1,5 млн", "1 500 000 ₽", 1), ("$1,299.50", "1299.5 usd", 1), ("бесплатно", "Доставка не бесплатная", 0), ("5001 ₽", "5000 руб", 0),
                                ("50 000 ₽", "5000 руб", 0), ("2000 руб", "12000 руб", 0), ("5 тыс", "5 дней", 0)):
            self.assertEqual(bool(mind.check(text, known)[0]), bool(ok), (text, known))

    def test_what_may_leave(self):
        for text, known, ok in (("Скидка 20%", "", 0), ("Скидка 20%", "скидка 20 процентов", 1), ("Да, бесплатно", "", 0), ("Готово в 2026 году", "", 1),
                                ("карта 4111 1111 1111 1111", "", 0)):
            self.assertEqual(bool(mind.check(text, known)[0]), bool(ok), text)
        self.assertNotIn("/Users", mind.check("лежит в /" "Users/oleg/x", "")[0])

    def test_parse(self):
        self.assertIsNone(mind.parse("нет"))
        self.assertIsNone(mind.parse("[1]"))
        got = mind.parse('```json\n{"reply":"да","look":{"words":["a"],"files":"x"},"facts":"x","ask_owner":null}\n```')
        self.assertEqual((got["look"], got["facts"], got["ask"]), ({"words": ["a"], "files": []}, [], ""))


if __name__ == "__main__":
    unittest.main()

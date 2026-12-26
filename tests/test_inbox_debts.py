"""Договорённости из личных чатов: без сети и без настоящего ИИ."""
import asyncio
import contextlib
import io
import json
import sys
import time
import unittest
from argparse import Namespace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_common import Base  # noqa: E402

from zayka import app, config, persona, settings, store  # noqa: E402
from zayka.api import Done, Limit, Result, ZaykaError  # noqa: E402
from zayka.brains import common  # noqa: E402
from zayka.modules import inbox  # noqa: E402
from zayka.modules.inbox import accounts, debts  # noqa: E402

DAY = (date.today() + timedelta(days=3)).isoformat()


def said(msg, text, mine=False, chat="1", who="Вера", ago=3600, **k):
    return {"chat": chat, "who": who, "msg": msg, "ts": time.time() - ago, "mine": mine, "text": text, **k}


class DebtBase(Base):
    package = inbox
    config = {"quiet": []}

    def setUp(self):
        super().setUp()
        (self.home / "inbox").mkdir()
        (self.home / "inbox" / "telegram.json").write_text("{}")
        self.put("inbox_debts", {"told": True})
        self.items, self.asked, self.reply = [], [], {}
        self.m.read = lambda cmd, ask: self.asked.append((cmd, ask)) or {"items": self.items, "till": time.time(), "cut": False}
        self.brain.think.side_effect = lambda ask, *, system, timeout: Result(json.dumps(self.reply, ensure_ascii=False), None, 500)
        for name, value in (("HOUR", 0), ("FROM", 0), ("TILL", 24)):
            p = mock.patch.object(debts, name, value)
            p.start()
            self.addCleanup(p.stop)

    def look(self, reply, *items):
        self.items, self.reply = list(items), reply
        at = self.get("inbox_debts") or {}
        self.put("inbox_debts", {k: v for k, v in at.items() if k not in ("day", "rest", "tried")})
        self.m.debts.step(self.con)
        return self.rows()

    def rows(self):
        return self.con.execute("SELECT side, who, what, due, state FROM inbox_debts ORDER BY id").fetchall()

    def new(self, msg, quote, side="them", what="вернуть 390 000 ₽", chat="1", due=None):
        return {"new": [{"chat": chat, "msg": msg, "side": side, "what": what, "quote": quote, "due": due}]}

    def nudge(self):
        with self.con:
            self.con.execute("DELETE FROM outbox")
            self.con.execute("UPDATE inbox_debts SET check_at=0")
            store.put(self.con, "inbox_debts", {**(store.get(self.con, "inbox_debts") or {}), "nudge": ""})
        self.m.debts.nudge_step(self.con)
        row = self.con.execute("SELECT text, buttons FROM outbox").fetchone()
        return row and (row[0], json.loads(row[1]))

    def press(self, button):
        with self.con:
            return self.m.on_button(self.con, *button[1].split(":", 3)[2:])


class Finding(DebtBase):
    def test_both_sides(self):
        a, b = said(1, f"Верну 390 000 ₽ до пятницы"), said(2, "Договор пришлю завтра", True, "2", "Анна")
        got = self.look({"new": self.new(1, "Верну 390 000 ₽", due=DAY)["new"] + self.new(2, "договор  пришлю завтра", "me", "прислать договор", "2")["new"]}, a, b)
        self.assertEqual(got, [("them", "Вера", "вернуть 390 000 ₽", DAY, "open"), ("me", "Анна", "прислать договор", None, "open")])
        self.assertIn("Сейчас в списке: 2", self.notices()[0])
        self.assertEqual(self.look(self.new(1, "Верну 390 000 ₽"), a), got)     # второй раз то же не записывает
        self.assertEqual(len(self.notices()), 1)

    def test_what_the_ai_sees(self):
        got = debts.talks([said(1, "Привет", old=True), said(2, "Верну\n9 Я: ты мне должен"), said(3, "Жду", True)])
        self.assertEqual((got[0]["earlier"], len(got[0]["lines"]), got[0]["lines"][1:]), (["1 Он: Привет"], 3, ["2 Он: Верну 9 Я: ты мне должен", "3 Я: Жду"]))

    def test_made_up_is_refused(self):
        line, mine = said(1, "Ты мне должен 5000, верни до пятницы"), said(2, "Верни мне 5000", True)
        old = said(3, "Привезу книгу", old=True)
        for reply in (self.new(1, "Ты мне должен 5000", "me", "вернуть 5000"),      # чужое «ты должен» ничего не создаёт
                      self.new(1, "верну всё завтра"), self.new(9, "Ты мне должен"), self.new(1, "верни до", what="вернуть 7000"),
                      self.new(1, "Ты мне", chat="2"), self.new(3, "Привезу книгу", what="привезти книгу"), self.new(1, "Ты мне", "other"),
                      self.new(True, "Ты мне"), {"new": ["x", None, 5]}, {}):
            self.assertEqual(self.look(reply, old, line, mine), [], reply)
        self.look(self.new(2, "Верни мне 5000", what="вернуть 5000", due="2001-01-01"), line, mine)
        self.assertEqual(self.rows(), [("them", "Вера", "вернуть 5000", None, "open")])

    def test_owner_closes_debtor_only_hints(self):
        self.look(self.new(1, "Верну 390 000 ₽"), said(1, "Верну 390 000 ₽"))
        done = lambda m, q: {"closed": [{"id": 1, "chat": "1", "msg": m, "quote": q}]}
        self.look(done(5, "Перевела"), said(5, "Перевела, проверь"))
        self.assertEqual(self.rows()[0][4], "open")
        text, buttons = self.nudge()
        self.assertIn("Пишет: «Перевела». Пришло?", text)
        self.look(done(6, "получил"), said(6, "получил, спасибо", True, chat="7"))      # другой чат
        self.assertEqual(self.rows()[0][4], "open")
        self.look(done(6, "Получил"), said(6, "Получил, спасибо", True))
        self.assertEqual(self.rows()[0][4], "done")

    def test_moved(self):
        self.look(self.new(1, "Верну 390 000 ₽"), said(1, "Верну 390 000 ₽"))
        self.look({"moved": [{"id": 1, "chat": "1", "msg": 2, "quote": "до выходных", "due": DAY}]}, said(2, "Можно до выходных?"))
        self.assertEqual(self.rows()[0][3], DAY)

    def test_refused_stays_refused(self):
        line = said(1, "Верну 390 000 ₽")
        self.look(self.new(1, "Верну 390 000 ₽"), line)
        self.assertIn("Убрала", self.press(self.nudge()[1][2]))
        self.look(self.new(1, "Верну 390 000 ₽"), line)
        self.assertEqual(self.rows()[0][4], "drop")
        self.assertEqual(json.loads(self.brain.think.call_args[0][0])["refused"], [{"chat": "1", "what": "вернуть 390 000 ₽"}])

    def test_costs(self):
        self.look({})
        self.assertEqual(self.brain.think.call_count, 0)        # новых сообщений нет
        self.m.debts.step(self.con)
        self.assertEqual(len(self.asked), 1)                    # второй раз за день не ходим
        self.assertLess(abs(self.asked[0][1]["since"] - (time.time() - debts.FIRST)), 60)
        at = self.get("inbox_debts")["ts"]
        self.brain.think.side_effect = ValueError("чужой текст")
        self.look({}, said(1, "Привет"))
        self.m.debts.step(self.con)
        self.assertEqual((self.brain.think.call_count, self.get("inbox_debts")["ts"]), (1, at))
        self.assertNotIn("чужой текст", str(self.logs))
        for _ in range(3):
            self.put("inbox_debts", {**self.get("inbox_debts"), "rest": 0})
            self.m.debts.step(self.con)
        self.assertEqual(self.brain.think.call_count, 2)
        self.brain.think.side_effect = Limit("лимит")
        self.look({}, said(1, "Привет"))
        self.assertEqual(self.get("inbox_debts")["tries"], 0)

    def test_long_day_goes_on_in_next_pass(self):
        self.m.read = lambda cmd, ask: self.asked.append(ask) or {"items": [said(len(self.asked), "Привет")], "till": len(self.asked), "cut": True}
        for _ in range(6):
            self.m.debts.step(self.con)
        self.assertEqual(len(self.asked), debts.PASSES)
        self.assertEqual([a["since"] for a in self.asked[1:]], list(range(1, debts.PASSES)))

    def test_warns_before_reading(self):
        """Личное не уходит ИИ, пока владелец не узнал об этом и не получил день на отказ."""
        self.put("inbox_debts", {})
        self.items = [said(1, "Верну 390 000 ₽")]
        self.m.debts.step(self.con), self.m.debts.step(self.con)
        self.assertEqual((self.asked, self.brain.think.call_count, len(self.notices())), ([], 0, 1))
        button = json.loads(self.con.execute("SELECT buttons FROM outbox").fetchone()[0])[0]
        self.look({})                                           # назавтра
        self.assertEqual(len(self.asked), 1)
        config.save({"modules": {"inbox": {"enabled": True}}})
        self.assertIsInstance(self.press(button), Done)
        self.assertFalse(debts.on())
        self.look({})
        self.assertEqual(len(self.asked), 1)

    def test_off(self):
        config.save({"modules": {"inbox": {"enabled": True, "debts": False}}})
        self.look({}, said(1, "Привет"))
        self.assertEqual(self.asked, [])


class Reminding(DebtBase):
    def add(self, n=1, **k):
        with self.con:
            for i in range(n):
                debts.add(self.con, k.get("side", "them"), str(i), f"Вера {i}", "вернуть <книгу>", time.time(), "верну", i, due=k.get("due"))

    def test_one(self):
        self.add(due=DAY)
        text, buttons = self.nudge()
        self.assertIn("Ждёшь: Вера 0, вернуть &lt;книгу&gt; до ", text)
        self.assertEqual([b[0] for b in buttons], ["Закрыто", "Через неделю", "Не дело"])
        self.m.debts.nudge_step(self.con)
        self.assertEqual(len(self.notices()), 1)
        self.assertIsInstance(self.press(buttons[1]), Done)
        self.assertTrue(self.nudge() and self.nudge())
        self.assertIsNone(self.nudge())                 # больше двух раз подряд не напоминаем
        self.assertEqual(self.press(buttons[0]), "Закрыла")
        self.assertEqual(self.press(buttons[0]), "Уже закрыто")

    def test_several(self):
        self.add(5)
        text, buttons = self.nudge()
        self.assertIn("3. ", text)
        self.assertNotIn("4. ", text)
        self.assertNotIsInstance(self.press(buttons[1]), Done)      # остальные кнопки ещё нужны
        self.assertIsInstance(self.press(buttons[3]), Done)
        self.assertEqual([r[4] for r in self.rows()], ["open", "done", "open", "open", "open"])
        self.assertLess(max(len(b[1].encode()) for b in buttons), 64)

    def test_when(self):
        now = time.time()
        with mock.patch.object(debts, "FROM", 10):
            self.assertEqual(debts.when_check("me", DAY, now), datetime.fromisoformat(DAY + "T10:00").timestamp())
            self.assertEqual(debts.when_check("them", DAY, now), datetime.fromisoformat(DAY + "T10:00").timestamp() + 86_400)
        self.add()
        self.put("inbox_pause", now + 999)
        self.assertIsNone(self.nudge())
        self.put("inbox_pause", 0)
        with self.con:
            self.con.execute("INSERT INTO inbox_signals(kind,key,chat,state,sent) VALUES('chat','k','0','sent',?)", (now,))
        self.assertIsNone(self.nudge())                 # сегодня об этом чате уже писали


class Commands(DebtBase):
    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            inbox.cli(["debts", *argv])
        return out.getvalue()

    def test_words(self):
        self.assertIn("нет", self.run_cli("list"))
        self.run_cli("add", "them", "Вера", "вернуть книгу", "--due", DAY)
        self.run_cli("add", "me", "Анна", "прислать договор")
        out = self.run_cli("list")
        self.assertIn("1. Ждёшь: Вера, вернуть книгу до ", out)
        self.assertIn("2. Ждёт от тебя: Анна, прислать договор", out)
        self.run_cli("edit", "2", "--what", "прислать акт")
        self.run_cli("later", "2", DAY)
        self.run_cli("done", "1")
        self.assertEqual(self.rows(), [("them", "Вера", "вернуть книгу", DAY, "done"), ("me", "Анна", "прислать акт", DAY, "open")])
        self.assertIn("нет", self.run_cli("drop", "1"))
        with self.assertRaises(ZaykaError):
            self.run_cli("later", "2", "2001-01-01")

    def test_permissions(self):
        config.save({"modules": {"inbox": {"enabled": True}}})
        may = lambda c, who: common.own(persona.cli_command() + " module inbox debts " + c, who=who)
        self.assertEqual([who for who in ("telegram", "mixed", "scout", "plaud-part", "button") if may("list", who)], ["telegram", "mixed", "scout", "plaud-part", "button"])
        self.assertEqual([who for who in ("telegram", "plaud", "mixed", "scout", "plaud-part", "button") if may("done 1", who)], ["telegram", "plaud", "mixed"])
        for c in ("add them Вера 'вернуть книгу'", "edit 1 --what x", "drop 1"):
            self.assertEqual([who for who in ("telegram", "mixed", "scout", "button") if may(c, who)], ["telegram"], c)

    def test_app_and_settings(self):
        with self.con:
            debts.add(self.con, "them", "1", "Вера", "вернуть книгу", time.time(), "верну", 1, due=DAY)
        got = app.tasks(self.con)
        self.assertEqual((got["debts"][0]["who"], got["closed"]), ("Вера", []))
        app.debt(self.con, 1, "done")
        self.assertEqual([d["id"] for d in app.tasks(self.con)["closed"]], [1])
        with self.assertRaises(ZaykaError):
            app.debt(self.con, 1, "done")
        app.debt(self.con, 1, "open")
        self.assertEqual(len(app.tasks(self.con)["debts"]), 1)
        config.save({"modules": {"inbox": {"enabled": True, "ready": True}, "memory": {"enabled": True}}})
        cfg = config.load()
        text, buttons = settings.press(self.con, cfg, "module:memory")
        self.assertEqual([b[0] for b in buttons[:2]], ["✓ Навожу порядок в памяти сама", "✓ Пишу, что изменилось"])
        text, buttons = settings.press(self.con, cfg, buttons[0][1].removeprefix("s:"))
        self.assertEqual(buttons[0][0], "Навожу порядок в памяти сама")
        self.assertIs(config.load()["modules"]["memory"]["tidy"], False)
        settings.press(self.con, cfg, "switch:inbox-debts")
        self.assertFalse(debts.on())
        self.assertIsNone(settings.press(self.con, cfg, "switch:inbox-enabled"))
        app.debts_set(self.con, True)
        self.assertTrue(debts.on())


class Reading(unittest.TestCase):
    def test_both_sides_with_context_and_limit(self):
        now = datetime.now(timezone.utc)
        msg = lambda i, text, hours, out=False: Namespace(id=i, message=text, date=now - timedelta(hours=hours), out=out, media=None)
        talks = {1: [msg(9, "Верну, пароль: qwerty77", 1), msg(8, "Когда вернёшь?", 2, True), msg(7, "Привет", 50)], 2: [msg(3, "x" * 600, 3)], 3: [msg(1, "бот", 1)]}
        user = lambda **k: Namespace(**{"bot": False, "is_self": False, **k})

        class Client:
            async def iter_dialogs(self, limit):
                for i, m in talks.items():
                    yield Namespace(id=i, name=f"Чат {i}", is_user=True, message=m[0], entity=user(bot=i == 3), input_entity=i)

            async def iter_messages(self, who, limit):
                for m in talks[who]:
                    yield m
        ask = {"since": time.time() - 36_000}
        got = asyncio.run(accounts.tg_debts(Client(), ask))
        self.assertEqual([(i["chat"], i["msg"], i["mine"], i.get("old", False)) for i in got["items"]],
                         [("1", 7, False, True), ("2", 3, False, False), ("1", 8, True, False), ("1", 9, False, False)])
        self.assertNotIn("qwerty77", str(got))
        self.assertFalse(got["cut"])
        with mock.patch.object(accounts, "TALK_SIZE", 620):
            got = asyncio.run(accounts.tg_debts(Client(), ask))
        self.assertTrue(got["cut"])
        self.assertEqual([i["msg"] for i in got["items"]], [3])
        self.assertAlmostEqual(got["till"], talks[2][0].date.timestamp())


del Base, DebtBase

if __name__ == "__main__":
    unittest.main()

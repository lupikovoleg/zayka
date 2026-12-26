"""Регулярные дела: расписание, запуск рядом с перепиской, права и отмена. Без сети и настоящих мозгов."""
import contextlib
import io
import os
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import press, unittest  # noqa: E402
from test_core_lanes import LaneBase  # noqa: E402

from zayka import cli, routines, store  # noqa: E402
from zayka.api import Result, ZaykaError  # noqa: E402
from zayka.brains import common  # noqa: E402


def at(text):
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


class RuleTests(unittest.TestCase):
    def test_next(self):
        now = "2026-12-24 12:00"        # четверг
        for rule, due in (("0 18 * * 5", "2026-12-25 18:00"), ("0 18 * * fri", "2026-12-25 18:00"), ("0 12 * * *", "2026-12-25 12:00"),
                          ("30 9 * * 1-5", "2026-12-25 09:30"), ("0 9 1 * *", "2027-01-01 09:00"), ("0 9 L * *", "2026-12-31 09:00"),
                          ("0 9 L 2 *", "2027-02-28 09:00"), ("0 9 29 2 *", "2028-02-29 09:00"), ("0 */3 * * *", "2026-12-24 15:00"),
                          ("0 10 * * 0", "2026-12-27 10:00"), ("0 10 * * 7", "2026-12-27 10:00"), ("0 10 31 * 6", "2026-12-26 10:00"),
                          ("2026-12-30 08:15", "2026-12-30 08:15"), ("0 9 1 jan,jul *", "2027-01-01 09:00")):
            with self.subTest(rule):
                self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(routines.after(rule, at(now)))), due)
        self.assertIsNone(routines.after("2026-12-24 11:59", at(now)))
        self.assertIsNone(routines.after("0 9 31 2 *", at(now)))

    def test_refused(self):
        for rule in ("", "каждую пятницу", "0 18 * *", "60 1 * * *", "0 24 * * *", "0 9 0 * *", "0 9 * 13 *", "0 9 * * 8", "*/0 * * * *",
                     "* * * * *", "*/5 * * * *", "0,5 9 * * *", "2020-01-01 10:00", "2026-13-01 10:00", "0 9 31 2 *", "5-1 9 * * *", "0 9 L,1 * *"):
            with self.subTest(rule), self.assertRaises(SystemExit):
                routines.check(rule)
        routines.check("*/15 * * * *")


class RoutineTests(LaneBase):
    def cli(self, *argv, turn=""):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ZAYKA_TURN": turn}), contextlib.redirect_stdout(out):
            cli.main(["routine", *argv])
        return out.getvalue()

    def add(self, text="собери расходы", rule="0 18 * * 5", **kw):
        return self.cli("add", rule, "по пятницам в 18:00", text, **kw)

    def due(self, rid=1):
        with self.con:
            self.con.execute("UPDATE routines SET next=? WHERE id=?", (time.time() - 5, rid))

    def step(self):
        self.app.routine_step(self.con)

    def row(self, what, rid=1):
        return self.con.execute(f"SELECT {what} FROM routines WHERE id=?", (rid,)).fetchone()[0]

    def fresh(self):
        self.tg.sent.clear()
        self.app.outbox_step(self.con)
        return "\n".join(s[0] for s in self.tg.sent)

    def turn(self, source="telegram", lane="main", seen=0):
        with self.con:
            self.con.execute("INSERT INTO inbox(source,text,status,turn,lane,seen,started) VALUES(?,'x','running','T',?,?,?)", (source, lane, seen, time.time()))
        self.app.active.add("T")
        return "T"

    def test_runs_when_due_and_only_once(self):
        self.add(), self.step()
        self.assertEqual(self.brain.runs, [])
        self.due(), self.step(), self.step()
        self.assertEqual(len(self.brain.runs), 1)
        text, session = self.brain.runs[0]
        self.assertIsNone(session)
        self.assertTrue("по пятницам в 18:00" in text and text.endswith("собери расходы"))
        self.assertIn("ответ на собери расходы", self.fresh())
        self.assertGreater(self.row("next"), time.time())
        self.assertIsNone(store.get(self.con, f"session:{self.brain.name}"))    # основной разговор прежний

    def test_next_run_knows_previous_answer_and_chat_knows_the_result(self):
        self.add(), self.due(), self.step(), self.due()
        time.sleep(.01)
        self.step()
        self.assertIn("ответ на собери расходы", self.brain.runs[1][0])
        self.say("что там"), self.work()
        self.assertIn("ответ на собери расходы", self.brain.runs[2][0])
        self.say("ещё"), self.work()
        self.assertEqual(self.brain.runs[3][0], "ещё")

    def test_chat_is_free_while_it_runs(self):
        self.add("долгое"), self.due()
        th, _ = self.background(self.app.routine_step)
        self.assertTrue(self.began.wait(30))
        self.due(), routines.step(self.con)         # новый срок не накладывается на идущий запуск
        self.assertEqual(self.con.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)
        self.say("привет"), self.work()
        self.assertIn("ответ на привет", self.fresh())
        self.free.set(), th.join(30)
        self.assertIn("долгое готово", self.fresh())

    def test_once(self):
        self.add(rule=time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 7200)))
        with self.con:
            self.con.execute("UPDATE routines SET rule='2026-01-01 10:00'")
        self.due(), self.step()
        self.assertEqual((len(self.brain.runs), self.row("state")), (1, "off"))

    def test_silent_answer(self):
        self.brain.do = lambda *a, **kw: Result("<b>Тихо.</b>".replace("<b>", "").replace("</b>", ""), "s")
        self.add(), self.due(), self.step()
        self.assertEqual(self.fresh(), "")

    def test_pause_after_failures_and_button(self):
        def fail(*a, **kw):
            raise ZaykaError("нет связи")
        self.brain.do = fail
        self.add()
        for _ in range(routines.FAILS):
            self.due(), self.step(), time.sleep(.01)
        self.assertEqual(self.row("state"), "paused")
        self.assertIn("не получается", self.fresh())
        self.assertEqual(routines.press(self.con, self.app.cfg, "on:1"), "Снова действует")
        self.assertEqual((self.row("state"), self.row("fails")), ("on", 0))
        self.assertGreater(self.row("next"), time.time())
        self.assertIsNone(routines.press(self.con, self.app.cfg, "on:1"))
        self.assertIsNone(routines.press(self.con, self.app.cfg, "on:x"))

    def test_retry_stays_a_routine(self):
        self.brain.do = mock.Mock(side_effect=ZaykaError("нет связи"))
        self.add(), self.due(), self.step()
        iid = self.con.execute("SELECT id FROM inbox").fetchone()[0]
        with self.con:
            self.app.press(self.con, press(900, f"again:{iid}")["callback_query"])
        self.assertEqual(self.con.execute("SELECT lane,status FROM inbox").fetchone(), ("routine", "new"))

    def test_words_to_change_it(self):
        self.add()
        self.assertIn("1. по пятницам в 18:00 [0 18 * * 5]: собери расходы", self.cli("list"))
        self.cli("when", "1", "0 9 * * 6", "по субботам в 9"), self.cli("text", "1", "собери доходы")
        self.assertIn("по субботам в 9 [0 9 * * 6]: собери доходы", self.cli("list"))
        self.assertIn("собери доходы", self.app.status(self.con, "ок"))
        self.cli("pause", "1")
        self.assertIn("на паузе", self.cli("list"))
        self.due(), self.step()
        self.assertEqual(self.brain.runs, [])
        with self.assertRaises(SystemExit):
            self.cli("now", "1")
        self.cli("resume", "1"), self.cli("now", "1"), self.step()
        self.assertEqual(len(self.brain.runs), 1)
        self.cli("remove", "1")
        self.assertIn("нет", self.cli("list"))
        self.assertNotIn("доходы", self.app.status(self.con, "ок"))
        for bad in ((), ("add", "0 9 * * 6"), ("remove", "x"), ("remove", "1"), ("text", "7", "abc"), ("list", "1"), ("add", "0 9 * * 6", "с", "")):
            with self.subTest(bad), self.assertRaises(SystemExit):
                self.cli(*bad)

    def test_only_owner_makes_them(self):
        for source, lane in (("scout", "job"), ("plaud-part", "main"), ("telegram", "routine")):
            with self.subTest(source=source, lane=lane):
                turn = self.turn(source, lane)
                with self.assertRaises(SystemExit):
                    self.add(turn=turn)
                with self.con:
                    self.con.execute("DELETE FROM inbox")
        self.assertEqual(self.con.execute("SELECT count(*) FROM routines").fetchone()[0], 0)
        self.assertNotIn("кнопкой", self.add(turn=self.turn()))
        self.assertEqual(self.fresh(), "")

    def test_card_when_foreign_text_was_read(self):
        self.assertIn("кнопкой", self.add("пришли <сводку>", turn=self.turn(seen=1)))
        self.assertIn("пришли &lt;сводку&gt;", self.fresh())
        with self.con:
            got = self.app.press(self.con, press(901, "r:off:1")["callback_query"])
        self.assertEqual((got[0][2], self.row("state")), ("Убрала, больше не делаю", "off"))

    def test_foreign_text_from_last_time_is_remembered(self):
        self.add(), self.due(), self.step()
        with self.con:
            self.con.execute("UPDATE inbox SET seen=1")
        self.due(), time.sleep(.01), self.step()
        self.assertEqual(self.con.execute("SELECT seen FROM inbox ORDER BY id DESC LIMIT 1").fetchone()[0], 1)

    def test_allowed_without_question(self):
        add = ["routine", "add", "0 18 * * 5", "по пятницам", "собери"]
        for who, good in (("telegram", True), ("plaud", True), ("scout", False), ("mixed", False), ("plaud-part", False), ("", False)):
            with self.subTest(who):
                self.assertEqual(common.permitted(add, "/", who), good)
                self.assertTrue(common.permitted(["routine", "list"], "/", who))


if __name__ == "__main__":
    unittest.main()

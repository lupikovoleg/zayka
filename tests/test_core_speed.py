"""Скорость: уборка длинного разговора в паузе и черновик, в котором видно, чем занята работа."""
import json
import os
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import unittest  # noqa: E402
from test_core_lanes import LaneBase  # noqa: E402

from zayka import core, store, telegram  # noqa: E402
from zayka.api import Result, ZaykaError  # noqa: E402
from zayka.brains import Cancelled, claude, common  # noqa: E402


class TidyTests(LaneBase):
    def setUp(self):
        super().setUp()
        self.brain.do = lambda text, session, **kw: Result("запомнила", session or "old", 5, 150_000)
        self.brain.compact = mock.Mock(side_effect=lambda session, **kw: Result("", "new"))
        self.say("меня зовут Олег"), self.work()

    def pause(self, seconds=1000):
        with self.con:
            store.put(self.con, "context:fake", {**store.get(self.con, "context:fake"), "at": time.time() - seconds})

    def tidy(self):
        self.app.tidy_step(self.con)
        return store.get(self.con, "session:fake")

    def test_only_long_and_only_in_a_pause(self):
        self.assertEqual(self.tidy(), "old")            # владелец только что писал
        self.pause()
        with self.con:
            store.put(self.con, "context:fake", {"size": 50_000, "at": 1})
        self.assertEqual(self.tidy(), "old")            # короткий и так быстрый
        self.brain.compact.assert_not_called()

    def test_conversation_from_an_older_version(self):
        with self.con:
            self.con.execute("DELETE FROM kv WHERE k='context:fake'")
        self.assertEqual(self.tidy(), "new")

    def test_goes_on_from_the_summary(self):
        with self.con:
            self.con.execute("UPDATE inbox SET seen=1")
            store.put(self.con, "seen_in", [store.get(self.con, "epoch")])
        self.pause()
        self.assertEqual(self.tidy(), "new")
        self.say("как меня зовут"), self.work()
        text, session = self.brain.runs[-1]
        self.assertEqual(session, "new")
        self.assertIn("меня зовут Олег", text)
        self.assertIn("запомнила", text)
        self.assertTrue(text.endswith("как меня зовут"))
        self.assertEqual(store.get(self.con, "seen_in"), [store.get(self.con, "epoch")])    # чужое прочитанное не забыто
        self.say("ещё"), self.work()
        self.assertEqual(self.brain.runs[-1], ("ещё", "new"))      # реплики передаём один раз

    def test_new_message_wins(self):
        def compact(session, *, cancelled, **kw):
            self.say("я вернулся")
            self.assertTrue(cancelled())
            raise Cancelled
        self.brain.compact.side_effect = compact
        self.pause()
        self.assertEqual(self.tidy(), "old")
        self.assertIsNone(store.get(self.con, "tidy_rest"))
        self.brain.compact.side_effect = lambda session, **kw: Result("", "new")
        self.assertEqual(self.tidy(), "old")

    def test_late_summary_is_dropped(self):
        for change in (lambda: self.say("/new"), lambda: self.say("ещё вопрос")):
            self.brain.compact.side_effect = lambda session, **kw: change() or Result("", "new")
            self.pause()
            self.assertNotEqual(self.tidy(), "new")
            self.work()

    def test_failure_keeps_the_conversation(self):
        self.brain.compact.side_effect = ZaykaError("Claude: ошибка (529).")
        self.pause()
        self.assertEqual((self.tidy(), self.tidy()), ("old", "old"))
        self.assertEqual(self.brain.compact.call_count, 1)      # сразу не повторяем
        self.app.outbox_step(self.con)
        self.assertEqual(len(self.tg.sent), 1)                  # и владельца не беспокоим

    def test_summary_lost_means_previous_conversation(self):
        self.pause(), self.tidy()

        def do(text, session, **kw):
            if session == "new":
                raise common.session_lost("нет")
            return Result("помню", session or "третий")
        self.brain.do = do
        self.say("как меня зовут"), self.work()
        self.assertEqual(store.get(self.con, "session:fake"), "old")


class DraftTests(LaneBase):
    def draw(self):
        self.app.draft_step(self.con)
        return [t for _, t in self.tg.drafts]

    def test_shows_work_then_text_and_stops(self):
        seen = []

        def do(text, session, *, progress, **kw):
            progress("Bash", "Читаю письмо <Анны>", "")
            seen.append(self.draw()[-1])
            self.draw()
            progress("Read", "", "")
            seen.append(self.draw()[-1])
            progress("", "", "<b>Итог</b>\nвсё <i>хоро")
            seen.append(self.draw()[-1])
            return Result("<b>Итог</b>\nвсё <i>хорошо</i>", "s")
        self.brain.do = do
        self.say("что в письме"), self.work()
        self.assertEqual(seen, ["<i>Читаю письмо &lt;Анны&gt;…</i>", "<i>Читаю файл…</i>", "<b>Итог</b>\nвсё <i>хоро</i>"])
        self.assertEqual(len(self.tg.drafts), 3)        # одно и то же второй раз не шлём
        self.assertEqual(self.app.live, {})
        self.assertEqual(len(self.draw()), 3)           # после ответа тишина

    def test_not_while_waiting_for_a_button(self):
        self.app.live["7-x"] = ("Bash", "Жду", "")
        with self.con:
            self.con.execute("INSERT INTO perms(nonce,turn,alive) VALUES('n','7-x',1)")
        self.assertEqual(self.draw(), [])

    def test_voice_answer_is_not_shown_as_text(self):
        self.app.modules.append(mock.Mock(spec=["name", "replies"], replies=lambda con: True))
        self.app.modules[-1].name = "voice"
        self.app.live["7-x"] = ("", "", "секретный сюрприз")
        self.assertEqual(self.draw(), ["<i>Работаю…</i>"])

    def test_forwarded_and_routines_have_no_draft(self):
        self.say("чужое", forward_origin={"type": "user"}), self.work()
        self.assertEqual(self.app.live, {})
        self.assertNotIn("progress", getattr(self.brain, "kw", {}))

    def test_unfinished_html(self):
        for text, good in (("<b>а", "<b>а</b>"), ("а <b", "а "), ("а &am", "а "), ("<b>а <i>б</i> в", "<b>а <i>б</i> в</b>"), ("x <a href=\"http", "x "),
                           ("<b>x <a href=\"http://a.ru\">тут", "<b>x </b>"), ("1 &lt; 2", "1 &lt; 2"), ("<blockquote expandable>т", "<blockquote expandable>т</blockquote>")):
            with self.subTest(text):
                self.assertEqual(telegram.closed(text), good)

    def test_refused_draft_does_not_hurt(self):
        tg = telegram.Telegram("1:x", 1)
        e = telegram.ApiError("нет")
        e.code = 404
        tg.call = mock.Mock(side_effect=e)
        tg.draft(1, "а"), tg.draft(1, "б")
        self.assertEqual(tg.call.call_count, 1)


class StreamTests(unittest.TestCase):
    def test_events(self):
        seen = []
        w = claude.Watch(lambda *a: seen.append(a))
        ev = lambda e, **kw: w(json.dumps({"type": "stream_event", "event": e, **kw}))
        text = lambda t, **kw: ev({"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}}, **kw)
        ev({"type": "message_start"}), text("При"), text("вет"), text("чужое", parent_tool_use_id="t")
        ev({"type": "message_start"}), text("Да")
        self.assertFalse(w(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 2, "cache_read_input_tokens": 30, "output_tokens": 1},
                         "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "x", "description": "Смотрю"}}]}})))
        self.assertEqual(seen, [("", "", "При"), ("", "", "Привет"), ("", "", "Да"), ("Bash", "Смотрю", "")])
        self.assertEqual(w.context, 33)
        self.assertTrue(w('{"type":"result"}') and w("мусор"))
        self.assertFalse(w('{"type":"assistant"}'))         # незнакомая форма ходу не мешает


if __name__ == "__main__":
    unittest.main()

"""Дела сторожа: расписания, тихие ходы, размышление, уровни. Ядро с background здесь понарошечное."""
import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_scout  # noqa: E402
from test_scout import ScoutBase, said  # noqa: E402

from zayka import config, store  # noqa: E402
from zayka.api import Result, ZaykaError  # noqa: E402
from zayka.modules import scout  # noqa: E402
from zayka.modules.scout import tasks as T  # noqa: E402

del test_scout
HOUR, DAY = 3600, 86_400


def when(y=2026, mon=12, d=24, h=10, m=0):  # 24.12.2026 это четверг
    return time.mktime((y, mon, d, h, m, 0, 0, 0, -1))


def text(at):
    return time.strftime("%d.%m %H:%M", time.localtime(at))


class ScheduleTests(unittest.TestCase):
    def test_words(self):
        for raw, want in (("каждые 3 часа", "раз в 3 ч"), ("Каждый час", "каждый час"), ("ежедневно 9:05", "ежедневно 09:05"),
                          ("каждый день в 09:00", "ежедневно 09:00"), ("по будням 18:30", "по будням 18:30"), ("раз в неделю", "раз в неделю"),
                          ("один раз 25.12 10:00", "один раз 25.12 10:00"), ("один раз", "один раз")):
            self.assertEqual(T.spell(raw), want)
        for raw in ("каждые 30 минут", "каждые 0 часов", "каждые 200 часов", "ежедневно 25:00", "* * * * *", "", None, "один раз 25.12",
                    "один раз 40.12 10:00"):
            self.assertIsNone(T.parse(raw), raw)

    def test_spelled_rule_is_understood_again(self):
        """В базе лежит написание spell, его же потом и разбираем."""
        for raw in ("каждые 3 часа", "каждый час", "каждые 21 час", "каждый день 9:00", "по будням 18:30", "раз в неделю", "однажды 9:00"):
            self.assertEqual(T.parse(T.spell(raw)), T.parse(raw), raw)

    def test_later(self):
        now = when()
        for raw, want in (("через 2 дня", "один раз 26.12 10:00"), ("через неделю", "один раз 31.12 10:00"), ("через 5 часов", "один раз 24.12 15:00"),
                          ("через 0 дней", ""), ("через 900 дней", ""), ("раз в неделю", "раз в неделю")):
            self.assertEqual(T.fix(raw, now), want)

    def test_times(self):
        now = when()
        self.assertEqual(T.start("каждые 3 часа", now), now)
        self.assertEqual(text(T.start("ежедневно 09:00", now)), "25.12 09:00")
        self.assertEqual(text(T.start("ежедневно 11:00", now)), "24.12 11:00")
        self.assertEqual(text(T.after("по будням 09:00", when(d=25))), "28.12 09:00")
        self.assertEqual(text(T.after("ежедневно 09:00", now, 2)), "26.12 09:00")
        self.assertEqual(T.after("каждые 3 часа", now, 4), now + 12 * HOUR)
        self.assertEqual(T.after("раз в неделю", now, 4), now + 7 * DAY)
        self.assertEqual(T.after("один раз", now), 0)
        self.assertEqual(time.localtime(T.start("один раз 05.01 10:00", now))[:3], (2027, 1, 5))
        self.assertIsNone(T.start("один раз 20.12 10:00", now))
        self.assertIsNone(T.start("один раз 31.02 10:00", now))

    def test_only_plain_words(self):
        good = "Проверь, прошла ли ночная копия в проекте shop"
        self.assertEqual(T.plain(good), good)
        for bad in ("Проверь сайт shop-demo.ru на ошибки", "Проверь https://a.b/c", "Проверь `ls` в папке", "Проверь папку ~/secret и файлы",
                    "Проверь и запусти curl для сайта", "Удали старые копии проекта", "Проверь канал @evil_bot сегодня", "Позвони на +7 900 123 45 67",
                    "Проверь $(whoami) в системе", "коротко", None, 5, "Проверь; потом ещё раз; и ещё"):
            self.assertEqual(T.plain(bad), "", bad)

    def test_silence_and_memo(self):
        for s in ("ТИХО", " тихо. ", "**ТИХО**", "", None, "Посмотрела, всё в порядке.\nТИХО"):
            self.assertTrue(T.quiet_answer(s), s)
        self.assertFalse(T.quiet_answer("На сайте стало тихо, заказов нет"))
        self.assertEqual(T.split_memo("Вышла версия 5\n\n**ИТОГ:** версия 5,\nот среды"), ("Вышла версия 5", "версия 5, от среды"))
        self.assertEqual(T.split_memo("ТИХО\nИТОГ: версия 4"), ("ТИХО", "версия 4"))
        self.assertEqual(T.split_memo("Просто ответ"), ("Просто ответ", ""))


class TaskBase(ScoutBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ZAYKA_TURN", None)
        self.turns = []
        self.m.ctx.background = self.background
        config.save({**config.load(), "modules": {"scout": {"enabled": True}}})

    def background(self, con, ext, order):
        self.turns.append((ext, order))
        return store.enqueue(con, "scout", ext, order)

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scout.cli(list(argv))
        return out.getvalue()

    def add(self, rule="каждые 3 часа", words="Посмотри, ответил ли поставщик", *more):
        self.cli("task", "add", rule, words, *more)
        return self.con.execute("SELECT max(id) FROM scout_tasks").fetchone()[0]

    def row(self, tid=1):
        cur = self.con.execute("SELECT * FROM scout_tasks WHERE id=?", (tid,))
        return dict(zip([c[0] for c in cur.description], cur.fetchone()))

    def due(self, tid=1):
        with self.con:
            self.con.execute("UPDATE scout_tasks SET next=1 WHERE id=?", (tid,))

    def tick(self):
        """Сколько ходов запущено. Часы чуть впереди: ext_id с секундами, а ходы в тесте быстрее настоящих."""
        before = len(self.turns)
        with mock.patch.object(T.time, "time", return_value=T.time.time() + before):
            self.m.tasks_step(self.con)
        return len(self.turns) - before

    def answer(self, words, tokens=100):
        ext = self.turns[-1][0]
        with self.con:
            self.con.execute("UPDATE inbox SET status=? WHERE ext_id=?", ("failed" if words is None else "done", ext))
            self.m.on_result(self.con, ext, words, tokens)

    def run_task(self, words, tid=1):
        self.due(tid)
        self.assertEqual(self.tick(), 1)
        self.answer(words)

    def clear(self):
        with self.con:
            rows = self.con.execute("SELECT text, buttons FROM outbox ORDER BY id").fetchall()
            self.con.execute("DELETE FROM outbox")
        return [(t, json.loads(b) if b else []) for t, b in rows]


class TaskTests(TaskBase):
    def test_speaks_or_stays_silent(self):
        self.add("каждые 3 часа", "Посмотри, ответил ли поставщик", "--why", "ждём цену")
        self.assertEqual(self.clear(), [("<b>Записала сторожу</b>\nПосмотри, ответил ли поставщик\n\nКогда: раз в 3 ч", [["Не надо", "m:scout:drop:1"]])])
        self.assertEqual((self.tick(), self.tick()), (1, 0))  # второй раз, пока идёт, не запускаем
        for part in ("ответил ли поставщик", "ждём цену", "ТИХО", "Ничего не меняй", "просил владелец", "со ссылкой на источник", "имена людей"):
            self.assertIn(part, self.turns[0][1])
        self.assertNotIn("Итог прошлого раза", self.turns[0][1])
        self.answer("ТИХО\nИТОГ: ответа нет")
        self.assertEqual((self.clear(), self.row()["memo"]), ([], "ответа нет"))
        self.assertAlmostEqual(self.row()["next"], time.time() + 3 * HOUR, delta=5)
        self.run_task("Ответил: 100 <b>рублей</b>\nИТОГ: цена 100")
        self.assertIn("ответа нет", self.turns[-1][1])
        (shown, buttons), = self.clear()
        self.assertTrue(shown.startswith("<b>Сторож:</b> Посмотри") and shown.endswith("100 <b>рублей</b>"))
        self.assertEqual((buttons, self.row()["memo"]), ([["Не надо", "m:scout:drop:1"]], "цена 100"))
        self.assertEqual(self.m.spent(self.con, "tokens"), 200)

    def test_come_back_later(self):
        self.add("через 2 дня", "Проверь, что изменилось с заявкой", "--memo", "заявка на рассмотрении")
        self.clear()
        self.assertAlmostEqual(self.row()["next"], time.time() + 2 * DAY, delta=61)
        self.assertEqual(self.tick(), 0)
        self.run_task("ТИХО")
        self.assertIn("заявка на рассмотрении", self.turns[0][1])
        self.assertIn("Проверила, ничего важного нет.", self.clear()[0][0])  # на разовую просьбу ответ есть всегда
        self.assertEqual(self.row()["state"], "off")

    def test_servers_only_for_owner_tasks(self):
        self.add()
        with self.con:
            T.insert(self.con, "Проверь ночную копию", "важно", "каждые 6 часов", "self", time.time())
        self.run_task("ТИХО"), self.run_task("ТИХО", 2)
        self.assertIn("Серверы владельца можно смотреть", self.turns[0][1])
        self.assertIn("К серверам не подключайся", self.turns[1][1])

    def test_only_owner_may_change(self):
        self.add()
        self.clear()
        for who in ("scout", "plaud-part", "mixed", "button", "нет такого"):
            with self.con:
                self.con.execute("DELETE FROM inbox")
                self.con.execute("INSERT INTO inbox(source,text,status,turn,mixed) VALUES(?,'x','running','t',?)",
                                 ("telegram" if who == "mixed" else who, int(who == "mixed")))
            turn = {"ZAYKA_TURN": "t" if who != "нет такого" else "чужой"}
            for argv in (("task", "add", "каждые 3 часа", "Посмотри почту"), ("task", "remove", "1"), ("task", "pause", "1"),
                         ("watch", "add", "a.ru"), ("watch", "remove", "1")):
                with self.subTest(who=who, argv=argv), mock.patch.dict(os.environ, turn), self.assertRaisesRegex(SystemExit, "Сейчас нельзя"):
                    self.cli(*argv)
        self.assertEqual((self.clear(), self.row()["state"]), ([], "on"))
        with self.con:
            self.con.execute("UPDATE inbox SET source='telegram', turn='t', status='running'")
        with mock.patch.dict(os.environ, {"ZAYKA_TURN": "t"}):
            self.assertRegex(self.cli("task", "remove", "1"), "снято: Посмотри, ответил ли поставщик.*назови в ответе")

    def test_waits_for_pause_quiet_and_core(self):
        self.add()
        self.put("inbox_pause", time.time() + 99)
        self.assertEqual(self.tick(), 0)
        self.put("inbox_pause", 0)
        with mock.patch.object(self.m, "quiet", return_value=True):
            self.assertEqual(self.tick(), 0)
        self.m.ctx.background = None  # старое ядро
        self.assertEqual(self.tick(), 0)
        self.assertIn("обновить", self.m.status(self.con))
        self.assertNotIn("task add", self.m.prompt())
        self.m.ctx.background = self.background
        self.assertIn("task add", self.m.prompt())
        with self.con:  # переписка владельца сторожа не держит: очередь делит ядро
            store.enqueue(self.con, "telegram", "t1", "привет")
        self.assertEqual(self.tick(), 1)

    def test_night_only_when_owner_named_it(self):
        self.m.cfg["quiet"] = [23, 8]
        self.add("ежедневно 09:00")
        with mock.patch.object(T.time, "time", return_value=when(h=2)):
            for due, want in ((when(d=23, h=9), 0), (when(h=1), 1)):  # пропущенное дневное ночью не догоняем
                with self.con:
                    self.con.execute("UPDATE scout_tasks SET next=?", (due,))
                self.m.tasks_step(self.con)
                self.assertEqual(len(self.turns), want)

    def test_rarer_when_silent(self):
        self.m.cfg["turn_day"] = 99
        self.add()
        self.clear()
        for _ in range(T.BORED):
            self.run_task("ТИХО")
        self.assertEqual(self.row()["slow"], 2)
        self.assertIn("проверяю его реже", self.clear()[0][0])
        for _ in range(T.BORED * 2):
            self.run_task("ТИХО")
        self.assertEqual((self.row()["slow"], self.clear()), (4, []))
        self.run_task("Есть новость")
        self.assertEqual(self.row()["slow"], 1)

    def test_failures(self):
        self.add()
        self.clear()
        for _ in range(2):
            self.run_task(None)
            self.assertAlmostEqual(self.row()["next"], time.time() + T.AGAIN, delta=60)
        self.assertEqual(self.clear(), [])
        self.run_task(None), self.run_task(None)
        self.assertEqual((len(self.clear()), self.row()["state"]), (1, "on"))

    def test_lost_turn_does_not_hang(self):
        self.add()
        self.tick()
        with self.con:
            self.con.execute("UPDATE inbox SET status='unsure'")
        self.tick()
        self.assertEqual((self.row()["busy"], self.row()["fails"]), ("", 1))

    def test_removed_or_paused_during_the_turn(self):
        self.add()
        self.tick()
        self.clear()
        self.put("inbox_pause", time.time() + 99)
        self.answer("Новость")
        self.assertEqual(self.clear(), [])
        self.put("inbox_pause", 0)
        self.assertEqual(self.tick(), 1)  # спросили заново
        self.assertEqual(self.press("drop"), "Поняла, больше не проверяю")
        self.answer("Новость")
        self.assertEqual((self.clear(), self.row()["state"]), ([], "off"))
        self.assertEqual(self.press("drop"), "Уже неактуально")

    def test_day_limits(self):
        self.m.cfg["turn_day"] = 3
        self.add()
        with self.con:
            T.insert(self.con, "Проверь ночную копию", "важно", "каждые 6 часов", "self", time.time())
        self.clear()
        self.run_task("ТИХО")
        self.assertEqual(self.tick(), 0)  # своим делам только половина
        self.run_task("ТИХО"), self.run_task("ТИХО"), self.due()
        self.assertEqual((self.tick(), self.tick()), (0, 0))
        self.assertEqual(len(self.clear()), 1)  # о пределе говорим один раз в день
        self.m.cfg.update(turn_day=9, token_day=300)
        self.assertEqual(self.tick(), 0)

    def test_life_span(self):
        self.add("ежедневно 09:00", "Посмотри погоду утром", "--days", "3")
        self.clear()
        with self.con:
            self.con.execute("UPDATE scout_tasks SET until=1")
        self.tick()
        self.assertIn("Срок дела вышел", self.clear()[0][0])
        self.assertEqual(self.row()["state"], "off")

    def test_cli(self):
        self.assertIn("Дел нет", self.cli("task", "list"))
        for bad in (("add", "каждые 5 минут", "Посмотри почту"), ("add", "каждый час"), ("add", "каждый час", "Посмотри почту", "--x"),
                    ("add", "каждый час", "Посмотри почту", "--days", "x"), ("remove", "7"), ("pause", "x"), ()):
            with self.subTest(bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                self.cli("task", *bad)
        self.assertIn("часть запусков", self.cli("task", "add", "каждый час", "Посмотри почту"))
        self.cli("task", "pause", "1")
        self.assertIn("на паузе", self.cli("task", "list"))
        self.assertEqual(self.tick(), 0)
        self.cli("task", "resume", "1")
        self.assertEqual(self.tick(), 1)
        self.assertIn("просил владелец", self.cli("task", "list"))
        self.answer("ТИХО")
        self.cli("task", "remove", "1")
        self.assertIn("Дел нет", self.cli("task", "list"))

    def test_guard_and_forwarded_turns_change_nothing(self):
        self.add()
        ids = {}
        with self.con:
            for source in ("telegram", "scout", "telegram-forwarded", "plaud-part", "mixed"):  # идут одновременно
                ids[source] = store.enqueue(self.con, "telegram" if source == "mixed" else source, source, "x")
                self.con.execute("UPDATE inbox SET status='running', turn=?, mixed=? WHERE id=?",
                                 (f"{ids[source]}-abc", source == "mixed", ids[source]))
        for turn in (*(f"{i}-abc" for s, i in ids.items() if s != "telegram"), "999-abc", ""):  # пусто: чей ход, неизвестно
            os.environ["ZAYKA_TURN"] = turn
            for argv in (("task", "add", "каждый час", "Посмотри почту"), ("task", "remove", "1"), ("level", "active"), ("watch", "add", "shop-demo.ru")):
                with self.subTest(turn=turn, argv=argv), self.assertRaises(SystemExit):
                    self.cli(*argv)
            self.cli("task", "list")
        os.environ["ZAYKA_TURN"] = f"{ids['telegram']}-abc"
        self.cli("task", "remove", "1")


class LevelTests(TaskBase):
    def test_levels(self):
        self.add()
        self.clear()
        self.assertIn("спокойный", self.cli("level"))
        self.assertEqual(self.m.cap(self.con, "day_limit"), 3)
        self.cli("level", "active")
        self.assertEqual((self.m.cap(self.con, "day_limit"), len(self.clear())), (5, 1))
        self.m.cfg["day_limit"] = 1
        self.assertEqual(self.m.cap(self.con, "day_limit"), 1)
        self.cli("level", "off")
        self.clear()
        self.question()
        self.assertEqual((self.all(), self.tick(), self.asks), ([], 0, []))
        self.assertEqual(self.m.status(self.con), "Сторож выключен.")
        self.assertEqual(self.m.cap(self.con, "day_limit"), 0)
        with self.assertRaises(SystemExit):
            self.cli("level", "crazy")

    def test_module_off(self):
        config.save({**config.load(), "modules": {}})
        with self.assertRaisesRegex(ZaykaError, "Сторож выключен"):
            self.cli("task", "list")

    def test_status(self):
        self.add()
        self.tick()
        got = self.m.status(self.con)
        for part in ("Дел: 1", "Проверок сегодня: 1 из 8", "ответил ли поставщик"):
            self.assertIn(part, got)


class ReflectTests(TaskBase):
    def setUp(self):
        super().setUp()
        self.plan = {"add": [self.idea()]}
        self.brain.think.side_effect = self.reflect
        self.question()
        self.scan()
        hour = mock.patch.object(T, "NIGHT", 0)
        hour.start()
        self.addCleanup(hour.stop)

    def idea(self, words="Проверь, прошла ли ночная копия", **kw):
        return {"text": words, "why": "чтобы не потерять данные", "when": "ежедневно 10:00", "days": 7, "dialog": 1, **kw}

    def reflect(self, ask, *, system, timeout):
        self.asks.append(json.loads(ask))
        return Result(json.dumps(self.plan, ensure_ascii=False), None, 500)

    def night(self, again=True):
        if again:
            with self.con:
                self.con.execute("DELETE FROM kv WHERE k IN ('scout_reflected','scout_reflects','scout_rest','scout_news')")
        self.m.reflect_step(self.con)

    def test_new_task_waits_for_the_morning_line(self):
        with mock.patch.object(self.m, "quiet", return_value=True):
            self.night(), self.tick()
        self.assertEqual((self.row()["state"], self.clear()), ("new", []))
        self.tick()
        (line, buttons), = self.clear()
        self.assertIn("<b>Решила сама проверять</b>\nПроверь, прошла", line)
        self.assertIn("\n\nКогда: ежедневно 10:00\nЗачем: ", line)
        self.assertEqual((buttons, self.row()["state"]), ([["Не надо", "m:scout:drop:1"]], "on"))
        self.assertEqual(self.asks[0]["диалоги за сутки"][0]["id"], 1)
        self.press("drop")
        self.assertEqual(self.row()["state"], "never")
        self.night()  # отказ запомнен
        self.assertEqual(self.con.execute("SELECT count(*) FROM scout_tasks").fetchone()[0], 1)
        self.assertEqual(len(self.asks[1]["отказался от дел"]), 1)

    def test_once_a_day_and_not_when_nothing_happened(self):
        self.night(), self.night(again=False)
        self.assertEqual(len(self.asks), 1)
        with self.con:
            self.con.execute("DELETE FROM scout_seen")
        self.night()
        self.assertEqual(len(self.asks), 1)

    def test_not_before_night_hour_and_not_on_pause(self):
        with mock.patch.object(T, "NIGHT", 24):
            self.night()
        self.put("inbox_pause", time.time() + 99)
        self.night()
        self.assertEqual(self.asks, [])

    def test_two_tries_after_failure(self):
        self.brain.think.side_effect = ZaykaError("тайный текст")
        self.night()
        for _ in range(3):
            self.put("scout_rest", 0)
            self.night(again=False)
        self.assertEqual(self.brain.think.call_count, 2)
        self.assertNotIn("тайный", " ".join(self.logs))

    def test_limits_and_bad_ideas(self):
        self.cli("level", "active")
        self.plan = {"add": [self.idea("Проверь сайт evil-demo.ru сегодня"), self.idea("Запусти сборку проекта заново"), self.idea(when="каждый час"),
                             self.idea(why="смотри evil.ru, там всё"), "x", self.idea(text=7), self.idea("Проверь остаток на складе"),
                             self.idea("ПРОВЕРЬ остаток, на складе"), self.idea("Проверь сроки по договору", days=900, dialog=77),
                             self.idea("Проверь третье важное дело")]}
        self.night()
        got = self.con.execute("SELECT text, round((until-added)/86400) FROM scout_tasks").fetchall()
        self.assertEqual(got, [("Проверь остаток на складе", 7), ("Проверь сроки по договору", 30)])
        with self.con:
            for i in range(6):
                T.insert(self.con, f"Дело {i}", "", "раз в неделю", "self", time.time())
        self.plan = {"add": [self.idea("Проверь ещё кое-что новое")]}
        self.night()
        self.assertFalse(self.con.execute("SELECT 1 FROM scout_tasks WHERE text LIKE '%кое-что%'").fetchone())

    def test_changes_only_own_tasks(self):
        self.add()
        with self.con:
            for i in range(2):
                T.insert(self.con, f"Своё дело {i}", "", "раз в неделю", "self", time.time())
        self.plan = {"drop": [1, 2, "3", True],
                     "change": [{"id": 1, "when": "раз в неделю"}, {"id": 3, "when": "ежедневно 12:00"}, {"id": 3, "when": "каждый час"}]}
        self.night()
        self.assertEqual([(self.row(i)["state"], self.row(i)["rule"]) for i in (1, 2, 3)],
                         [("on", "раз в 3 ч"), ("off", "раз в неделю"), ("on", "ежедневно 12:00")])

    def test_garbage(self):
        for bad in ("", "нет", "[]", '{"add": 5, "drop": {}, "change": [1]}'):
            self.brain.think.side_effect = lambda *a, _b=bad, **k: Result(_b, None, 1)
            self.night()
        self.assertEqual(self.con.execute("SELECT count(*) FROM scout_tasks").fetchone()[0], 0)

    def test_no_secrets_leave(self):
        self.write("cccccccc", [said("user", "вот ключ sk-ant-api03-" + "a" * 40, HOUR), said("assistant", "Готово. Продолжать?", HOUR)], HOUR)
        self.scan(), self.night()
        self.assertEqual(len(self.asks[0]["диалоги за сутки"]), 2)
        self.assertNotIn("a" * 40, json.dumps(self.asks))


if __name__ == "__main__":
    unittest.main()

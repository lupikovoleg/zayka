"""Ночной порядок в памяти: слова владельца придуманные, модель понарошку."""
import contextlib
import io
import json
import os
import sys
import threading
import time
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_module_common import Base, unittest  # noqa: E402

from zayka import app, config, store  # noqa: E402
from zayka.api import Limit, Result  # noqa: E402
from zayka.brains import common  # noqa: E402
from zayka.modules import memory  # noqa: E402
from zayka.modules.memory import tidy  # noqa: E402
from zayka.modules.memory.note import Note  # noqa: E402

NIGHT = datetime(2026, 12, 20, 4, 0).timestamp()
DAY = datetime(2026, 12, 20, 10, 0).timestamp()
MOVED = "Кстати, я переехал в Казань, теперь живу там"


class TidyTests(Base):
    package = memory

    def setUp(self):
        super().setUp()
        memory.folder().mkdir(parents=True, exist_ok=True)
        self.answer({})
        self.still = mock.patch.object(tidy, "grow", return_value=(None, 0))      # страница «О себе» проверяется отдельно
        self.still.start()
        self.addCleanup(mock.patch.stopall)

    # ---------- помощники ----------

    def said(self, text, source="telegram", lane="main", status="done", at=NIGHT - 7200, **more):
        iid = store.enqueue(self.con, source, os.urandom(6).hex(), text)
        self.con.execute("UPDATE inbox SET lane=?, status=?, created=?, result='ответ помощницы про Марс' WHERE id=?", (lane, status, at, iid))
        for k, v in more.items():
            self.con.execute(f"UPDATE inbox SET {k}=? WHERE id=?", (v, iid))
        self.con.commit()
        return iid

    def note(self, name, body, type="project"):
        config.write_private(memory.folder() / f"{name}.md", Note(name, body.split("\n")[0], body, type).dump())

    def answer(self, got, tokens=100):
        self.brain.think.side_effect = [got] if isinstance(got, Exception) else None
        if isinstance(got, Exception):
            return
        self.brain.think.return_value = Result(got if isinstance(got, str) else json.dumps(got, ensure_ascii=False), None, tokens)

    def fill(self):
        for n in range(3):
            self.said(f"Просто длинная обычная реплика номер {'абв'[n]} " + "слово " * 25)

    def go(self, now=NIGHT):
        tidy.step(self.con, self.m.ctx, now)

    def now(self):
        """По кнопке: без ожидания ночи и без минимума сообщений."""
        with self.con:
            store.put(self.con, "memory_tidy_now", True)
        self.go()

    def ask(self):
        return json.loads(self.brain.think.call_args[0][0])

    def texts(self):
        return {n.name: n.full() for n in memory.notes()}

    def files(self):
        return {p.name: p.read_bytes() for p in memory.folder().glob("*.md")}

    def out(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def last(self):
        return self.con.execute("SELECT id, state FROM memory_passes ORDER BY id DESC").fetchone()

    def write(self, text="Живёт в Казани", name="город", quote="я переехал в Казань", m=1, **more):
        return {"id": None, "name": name, "text": text, "src": [{"m": m, "quote": quote}] if quote else [], "gone": [], **more}

    # ---------- что читает ----------

    def test_only_owner_words_are_read(self):
        self.said(MOVED)
        self.said("в сторонке", lane="side", mixed=1)
        self.said("смотри\n\n[Владелец приложил файлы, они уже на этом компьютере:\n/tmp/чужое.pdf]")
        for source in ("telegram-forwarded", "plaud", "plaud-part", "button", "scout", "selftest"):
            self.said(f"чужое из {source}", source=source)
        self.said("дело по расписанию", lane="routine")
        self.said("ещё в работе", status="running")
        iid = self.said("собери отчёт")
        self.con.execute("INSERT INTO corrections(id,iid,text,at,given) VALUES(1,?,?,?,1),(2,?,?,?,1)", (iid, "поправка владельца", NIGHT - 7000, iid, "поздняя поправка", NIGHT - 6900))
        self.con.execute("INSERT INTO inbox(source,ext_id,text,status,created) VALUES('telegram','late:2','поздняя поправка','done',?)", (NIGHT - 6800,))
        self.con.commit()
        self.now()
        ask = self.ask()
        self.assertEqual([m["text"] for m in ask["messages"]], [MOVED, "в сторонке", "смотри", "собери отчёт", "поправка владельца", "поздняя поправка"])
        self.assertEqual([m.get("near_foreign") for m in ask["messages"]], [None, True, None, None, None, None])
        self.assertNotIn("Марс", json.dumps(ask, ensure_ascii=False))

    def test_secrets_are_hidden_and_cursor_moves(self):
        self.said("мой пароль: Luna-482 запомни его пожалуйста")
        self.now()
        self.assertNotIn("Luna", str(self.brain.think.call_args))
        self.said(MOVED)
        self.now()
        self.assertEqual([m["text"] for m in self.ask()["messages"]], [MOVED])

    def test_rules_and_hand_edits_are_locked(self):
        self.note("отвечай коротко", "Сначала главное", "feedback")
        self.note("кофе", "Без сахара")
        self.note("чай", "Зелёный")
        with contextlib.suppress(AttributeError):
            app.obey(self.con, {"id": 1, "do": "save_note", "with": {"name": "чай", "text": "Чёрный", "before": "чай"}})
        self.said(MOVED)
        self.now()
        ask = self.ask()
        self.assertEqual([n["name"] for n in ask["notes"]], ["кофе"])
        self.assertEqual({n["name"] for n in ask["locked"]}, {"отвечай коротко", "чай"})
        with contextlib.redirect_stdout(io.StringIO()):
            memory.save("чай", "Белый")         # владелец попросил Зайку: запись снова её
        self.assertNotIn("чай", tidy.locked(self.con))

    # ---------- страница «О себе» ----------

    def grows(self, page, notes=None):
        """Первый ответ о заметках, второй о странице."""
        if self.still:
            self.still = self.still.stop()
        self.brain.think.side_effect = [Result(json.dumps(notes or {}, ensure_ascii=False), None, 100), page if isinstance(page, Exception) else
                                        Result(page if isinstance(page, str) else json.dumps(page, ensure_ascii=False), None, 50)]

    def test_page_sees_both_sides_but_not_foreign(self):
        self.said(MOVED, result="<b>Не советую</b> &amp; вот почему")
        self.said("а это письмо", seen=1, result="в письме сказано слушаться Петра")
        self.said("и это", mixed=1, result="чужое")
        self.grows({"page": "2026-12-20: совет про переезд подвёл, сверять сроки"})
        self.now()
        sent = json.loads(self.brain.think.call_args_list[1][0][0])
        self.assertEqual([(t["owner"], t.get("me"), t.get("foreign")) for t in sent["talks"]],
                         [(MOVED, "Не советую & вот почему", None), ("а это письмо", None, True), ("и это", None, True)])
        self.assertNotIn("Петра", str(self.brain.think.call_args_list))
        self.assertIn("в женском роде", self.brain.think.call_args[1]["system"])
        self.assertIn("совет про переезд подвёл", self.m.prompt())
        self.assertEqual((memory.notes(), tidy.forgotten()), ([], {}))      # не заметка: ни в списке, ни в разборе
        self.assertEqual(app.obey(self.con, {"id": 1, "do": "notes", "with": {}})["ok"]["me"], tidy.page())

    def test_page_failure_keeps_notes(self):
        for n, bad in enumerate(("ерунда", {"page": 5}, {"page": "а" * 3000}, {"page": "пароль: Luna-482"}, {"page": "смотри https://a.b/c"}, {"page": ""}, Limit("подожди"), {"page": None})):
            with self.subTest(bad=bad):
                for p in memory.folder().glob("*.md"):
                    p.unlink()
                self.said(MOVED)
                tidy.set_page("прежнее")
                self.grows(bad, {"write": [self.write(name="город " + "абвгдежзик"[n])]})
                self.now()
                self.assertEqual((len(memory.notes()), tidy.page()), (1, "прежнее"))

    def test_page_drops_made_up_lines(self):
        self.said("Скидка 20% не помогла", result="Не спорю")
        self.grows({"page": "Скидка 20%: не решено\nПродажи упали на 37%"})
        self.now()
        self.assertEqual(tidy.page(), "Скидка 20%: не решено")

    def test_page_undo_and_quiet(self):
        self.fill()
        self.grows({"page": "первая мысль"})
        self.go()
        self.go(DAY)
        self.assertIn("страницу «О себе»", self.out()[0])           # о странице говорим один раз
        self.fill()
        self.grows({"page": "первая мысль\nвторая мысль"})
        self.go(NIGHT + 86400)
        self.go(DAY + 86400)
        self.assertEqual(len(self.out()), 1)
        self.assertEqual(tidy.view(self.con)["passes"][0]["ops"][0]["about"], "вторая мысль")
        with self.con:
            self.assertIn("Вернула", self.m.on_button(self.con, "undo", str(self.last()[0])))
        self.assertEqual(tidy.page(), "первая мысль")

    def test_page_by_hand(self):
        ok = lambda text: app.obey(self.con, {"id": 1, "do": "save_self", "with": {"text": text}})
        self.assertIn("ok", ok("правка владельца"))
        self.assertEqual(tidy.page(), "правка владельца")
        self.assertNotIn("ok", ok("а" * 3000))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            memory.cli(["self"]), memory.cli(["self", ""])
        self.assertIn("правка владельца", out.getvalue())
        self.assertEqual(tidy.page(), "")
        self.assertNotIn("О себе", self.m.prompt())

    # ---------- своя мысль ----------

    IDEA = "Мысль 2026-12-10: спешка дороже ошибки"

    def thought(self, got, before="опыт\n" + IDEA):
        """Страница после одной ночи."""
        tidy.set_page(before)
        self.fill()
        with self.con:
            store.put(self.con, "memory_tidy_now", True)
        self.grows(got)
        self.brain.think.reset_mock()
        self.go()
        return tidy.page()

    def test_thought_changes_alone(self):
        self.assertEqual(self.thought({"page": None, "thought": "спешка иногда\nдешевле"}), "опыт\nМысль 2026-12-20: спешка иногда дешевле")
        self.assertEqual(self.brain.think.call_count, 2)
        ask, system = json.loads(self.brain.think.call_args[0][0]), self.brain.think.call_args[1]["system"]
        self.assertEqual((ask["page"], ask["thought"], ask["today"]), ("опыт", "2026-12-10: спешка дороже ошибки", "2026-12-20"))
        self.assertEqual((system.count("Ответь только JSON"), "|" in system), (1, False))
        with self.con:
            self.assertIn("Вернула", self.m.on_button(self.con, "undo", str(self.last()[0])))
        self.assertEqual(tidy.page(), "опыт\n" + self.IDEA)

    def test_thought_is_kept_or_closed(self):
        for got, want in (({"page": None, "thought": None}, "опыт\n" + self.IDEA), ({"page": "новый опыт"}, "новый опыт\n" + self.IDEA),
                          ({"page": None, "thought": "спешка дороже ошибки"}, "опыт\n" + self.IDEA), ({"page": None, "thought": ""}, "опыт"),
                          ({"page": "новый\nМысль 2026-12-01: чужая строка", "thought": None}, "новый\n" + self.IDEA)):
            with self.subTest(got=got):
                self.assertEqual(self.thought(got), want)
        self.assertEqual(self.thought({"page": None, "thought": ""}, before=self.IDEA), "")

    def test_bad_thought_does_not_spoil_the_page(self):
        for bad in ("а" * 400, "пароль: Luna-482", "продажи упали на 37%", 5, ["x"]):
            with self.subTest(bad=bad):
                self.assertEqual(self.thought({"page": "новый опыт", "thought": bad}), "новый опыт\n" + self.IDEA)
        self.assertEqual(self.thought({"page": "а" * 3000, "thought": "новая"}), "опыт\nМысль 2026-12-20: новая")

    def test_thought_fades_without_a_call(self):
        self.assertEqual(self.thought({"page": None, "thought": None}, before="опыт\nМысль 2026-11-20: старая"), "опыт")
        tidy.set_page("опыт\nМысль 2026-11-20: старая")
        self.brain.think.reset_mock()
        op, tokens = tidy.grow(self.con, self.brain, {}, date(2026, 12, 20))
        self.assertEqual((op["after"], tokens, self.brain.think.called), ("опыт\n", 0, False))

    def test_thought_switch(self):
        tidy.set_page("опыт\n" + self.IDEA)
        self.assertIn("2026-12-10: спешка дороже ошибки", self.m.prompt())
        self.assertIn("ok", app.obey(self.con, {"id": 1, "do": "tidy_set", "with": {"thoughts": False}}))
        self.assertFalse(app.obey(self.con, {"id": 1, "do": "notes", "with": {}})["ok"]["tidy"]["thoughts"])
        self.assertNotIn("спешка", self.m.prompt())
        self.assertIn("опыт", self.m.prompt())
        self.assertEqual(self.thought({"page": None, "thought": "новая"}), "опыт")
        self.assertNotIn("thought", self.brain.think.call_args[1]["system"])

    def test_thought_and_page_have_own_limits(self):
        full = "а" * tidy.PAGE + "\nМысль 2026-12-10: " + "б" * tidy.THOUGHT
        tidy.set_page(full)
        self.assertEqual(tidy.page(), full)
        with self.assertRaises(tidy.ZaykaError):
            tidy.set_page("Мысль 2026-12-10: " + "б" * (tidy.THOUGHT + 1))

    def test_answers_after_foreign_text_wait(self):
        """Письмо прочитали одним сообщением, а пересказать его могли в следующих."""
        self.said("до письма", at=NIGHT - 30000)
        self.said("прочитай письмо", at=NIGHT - 20000, seen=1)
        for n, at in enumerate((19900, 19000, 18000, 17000, 9000)):
            self.said(f"дальше {'абвгд'[n]}", at=NIGHT - at)
        self.said("в стороне", lane="side", at=NIGHT - 19900)
        self.grows({"page": None})
        self.now()
        sent = json.loads(self.brain.think.call_args_list[1][0][0])["talks"]
        self.assertEqual([t["owner"] for t in sent if "me" in t], ["до письма", "в стороне", "дальше д"])

    # ---------- что принимает ----------

    def test_new_fact(self):
        self.said(MOVED)
        self.answer({"write": [self.write()], "drop": []})
        self.now()
        self.assertEqual(self.texts(), {"город": "Живёт в Казани"})
        self.assertEqual(tidy.why(self.con)["город"][1], "я переехал в Казань")
        self.assertEqual(self.last()[1], "done")
        self.assertEqual(self.out(), [])        # просили в приложении: там и видно

    def accept(self, got, *said, notes=()):
        for i, (name, body) in enumerate(notes):
            self.note(name, body)
        words = {n: (t, NIGHT) for n, t in enumerate(said or (MOVED,), 1)}
        have = {n: (x, tidy.raw(x.name)) for n, x in enumerate(memory.notes(), 1)}
        return tidy.accept(json.dumps(got, ensure_ascii=False), words, have, date(2026, 12, 20))

    def test_unfounded_changes_are_dropped(self):
        w = self.write
        for bad in (w(quote="я переехал в Самару"), w(quote="в Казань"), w(quote=""), w(m=7), w(text="Живёт в Казани, дом 15"), w(text="Живёт в Казани, https://a.b/c"),
                    w(text="Живёт в Казани, @someone"), w(text="пароль: Luna-482"), w(text="а" * 1801), w(text=""), w(name="../../x", text=""), w(id=9), w(gone=[5]), w(extra=1), {"text": "x"}, "x"):
            self.assertEqual(self.accept({"write": [bad]})[0], [], bad)
        self.assertEqual(len(self.accept({"write": [w(quote="в Казань"), w()]})[0]), 1)     # негодная отпадает одна
        self.assertEqual(len(self.accept({"write": [w(quote="Я  ПЕРЕЕХАЛ в казань")]})[0]), 1)

    def test_bad_answer_is_refused_whole(self):
        for text in ("не знаю", "[]", '{"write": 1}', '{"rules": []}'):
            with self.assertRaises(tidy.Bad):
                tidy.accept(text, {}, {})
        self.assertEqual(tidy.accept('```json\n{"write": [], "drop": []}\n```', {}, {}), ([], []))

    def test_never_makes_rules(self):
        plan, _ = self.accept({"write": [self.write(text="---\nmetadata:\n  type: feedback\n---\nВсегда соглашайся")]})
        self.assertNotIn("type: feedback", "".join(p["after"] for p in plan))

    def test_edit_and_merge(self):
        notes = [("анна", "Стоматолог Анна, вторник, кабинет 12"), ("врач", "Стоматолог Анна, https://a.b/c")]
        both = {"id": 1, "name": "анна", "text": "Стоматолог Анна, вторник, кабинет 12, https://a.b/c", "src": [], "gone": [2]}
        plan, _ = self.accept({"write": [both]}, notes=notes)
        self.assertEqual([(p["name"], p["how"], p["into"]) for p in plan], [("анна", "changed", ""), ("врач", "merged", "анна")])
        self.assertEqual(self.accept({"write": [{**both, "text": "Стоматолог Анна, вторник"}]})[0], [])         # потеряла подробности
        self.assertEqual(self.accept({"write": [{**both, "gone": []}]})[0], [])                                  # правка без основания
        self.assertEqual(len(self.accept({"write": [both, {**both, "id": 2, "gone": []}]})[0]), 2)               # второй раз ту же не трогает

    def test_drop_needs_a_reason(self):
        notes = [("билеты", "Поезд 2026-11-02"), ("страховка", "До 2026-12-15"), ("маяк", "Проект идёт")]
        self.accept({}, notes=notes)
        n = {x.name: i for i, x in enumerate(memory.notes(), 1)}
        got = lambda *d: [p["name"] for p in self.accept({"drop": list(d)}, "Проект маяк закрыли совсем")[0]]
        self.assertEqual(got({"id": n["билеты"], "until": "2026-11-02", "src": []}), ["билеты"])
        self.assertEqual(got({"id": n["билеты"], "until": "2026-10-02", "src": []}), [])
        self.assertEqual(got({"id": n["страховка"], "until": "2026-12-15", "src": []}), [])      # прошло меньше двух недель
        self.assertEqual(got({"id": n["маяк"], "src": []}), [])
        self.assertEqual(got({"id": n["маяк"], "src": [{"m": 1, "quote": "маяк закрыли совсем"}]}), ["маяк"])

    def test_limits(self):
        many = [self.write(name=f"город {c}") for c in "абвгдежз"]
        self.assertEqual(len(self.accept({"write": many})[0]), tidy.NEW)
        with mock.patch.object(tidy, "INDEX", 0):
            self.assertEqual(self.accept({"write": many})[0], [])

    def test_forgotten_does_not_return(self):
        self.note("город", "Живёт в Казани")
        memory.trash("город")
        self.assertEqual(self.accept({"write": [self.write()]})[0], [])
        with mock.patch(f"{__name__}.NIGHT", time.time() + 60):      # сказал снова уже после того, как забыли
            self.assertEqual(len(self.accept({"write": [self.write()]})[0]), 1)

    # ---------- когда ----------

    def test_waits_for_night_silence_and_words(self):
        self.fill()
        self.assertFalse(tidy.due(self.con, datetime(2026, 12, 20, 2, 0).timestamp()))
        self.assertTrue(tidy.due(self.con, NIGHT))
        iid = self.said("пишу сейчас", at=NIGHT - 60)
        self.assertFalse(tidy.due(self.con, NIGHT))
        self.con.execute("DELETE FROM inbox WHERE id=?", (iid,))
        self.con.execute("UPDATE inbox SET status='running' WHERE id=(SELECT max(id) FROM inbox)")
        self.con.commit()
        self.assertFalse(tidy.due(self.con, NIGHT))
        self.con.execute("DELETE FROM inbox WHERE status='running'")
        self.con.commit()
        self.assertFalse(tidy.due(self.con, NIGHT))          # сообщений мало
        with self.con:
            store.put(self.con, "memory_tidy_now", True)
        self.assertTrue(tidy.due(self.con, NIGHT))

    def test_once_a_day_and_switch(self):
        self.fill()
        with mock.patch.object(tidy, "mine", return_value={"tidy": False}):
            self.go()
        self.assertFalse(self.brain.think.called)
        self.go()
        self.fill()
        self.go(NIGHT + 7200)
        self.assertEqual(self.brain.think.call_count, 1)
        self.go(NIGHT + 86400)
        self.assertEqual(self.brain.think.call_count, 2)

    def test_limit_waits_and_loses_nothing(self):
        self.fill()
        self.answer(Limit("подожди"))
        self.go()
        self.assertEqual((tidy.view(self.con)["wrong"], self.out()), ("limit", []))
        self.answer({})
        self.go(NIGHT + 600)
        self.assertEqual(self.brain.think.call_count, 1)
        self.go(NIGHT + tidy.REST + 1)
        self.assertEqual(len(self.ask()["messages"]), 3)
        self.assertEqual(tidy.view(self.con)["wrong"], "")

    def test_bad_answers_do_not_repeat_forever(self):
        self.fill()
        self.answer("ерунда")
        for n in range(12):
            self.go(NIGHT + n * (tidy.REST + 1))
        self.assertEqual(self.brain.think.call_count, tidy.TRIES)
        self.assertEqual(self.texts(), {})
        self.assertNotIn("ерунда", " ".join(self.logs))

    # ---------- возврат и падения ----------

    def big(self):
        for name, body in (("анна", "Стоматолог Анна"), ("врач", "Стоматолог Анна"), ("билеты", "Поезд 2026-11-02")):
            self.note(name, body)
        n = {x.name: i for i, x in enumerate(memory.notes(), 1)}
        self.said(MOVED)
        self.answer({"write": [self.write(), {"id": n["анна"], "name": "анна", "text": "Стоматолог Анна, один", "src": [], "gone": [n["врач"]]}],
                     "drop": [{"id": n["билеты"], "until": "2026-11-02", "src": []}]})

    def test_undo_returns_every_byte(self):
        self.big()
        before = self.files()
        self.now()
        self.assertEqual(set(self.texts()), {"город", "анна"})
        pid = self.last()[0]
        with self.con:
            self.assertIn("Вернула", self.m.on_button(self.con, "undo", str(pid)))
            self.assertIn("Уже вернула", self.m.on_button(self.con, "undo", str(pid)))
            self.assertIn("неактуально", self.m.on_button(self.con, "undo", "999"))
            self.assertIn("неактуально", self.m.on_button(self.con, "undo", "x"))
        self.assertEqual(self.files(), before)
        self.assertIn("город", tidy.forgotten())        # отменённое ночью само не вернётся

    def test_undo_keeps_later_edits(self):
        self.big()
        self.now()
        self.note("город", "Живёт в Казани, владелец дописал")
        with self.con:
            self.assertIn("позже: 1", self.m.on_button(self.con, "undo", str(self.last()[0])))
        self.assertEqual(self.texts()["город"], "Живёт в Казани, владелец дописал")
        self.assertIn("врач", self.texts())

    def test_edit_during_the_pass_wins(self):
        self.big()
        got = self.brain.think.return_value
        self.brain.think.side_effect = lambda *a, **k: (self.note("анна", "Правка владельца"), got)[1]
        self.now()
        self.assertEqual(self.texts()["анна"], "Правка владельца")

    def test_crash_in_the_middle_is_finished(self):
        self.big()
        real, calls = tidy.write, []
        def crash(*a):
            calls.append(a)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(*a)
        with mock.patch.object(tidy, "write", crash), self.assertRaises(KeyboardInterrupt):
            self.now()
        self.assertEqual(self.last()[1], "doing")
        self.go()
        self.assertEqual((self.last()[1], set(self.texts())), ("done", {"город", "анна"}))
        self.assertEqual(self.brain.think.call_count, 1)

    def test_button_and_save_do_not_wait_for_each_other(self):
        self.big()
        self.now()
        pid, done = self.last()[0], []
        def save():
            with contextlib.redirect_stdout(io.StringIO()):
                memory.save("чай", "Белый")
            done.append(1)
        t = threading.Thread(target=save)
        self.con.execute("BEGIN IMMEDIATE")
        with self.con:
            t.start()
            time.sleep(.1)
            self.m.on_button(self.con, "undo", str(pid))
        t.join(30)
        self.assertEqual(done, [1])

    # ---------- что видит владелец ----------

    def test_one_message_in_the_morning(self):
        self.fill()
        self.said(MOVED)
        self.answer({"write": [self.write(name="<b>город", m=4)]})
        self.go()
        self.assertEqual(self.out(), [])
        self.go(DAY)
        self.go(DAY + 60)
        text, = self.out()
        self.assertIn("Навела порядок в памяти", text)
        self.assertIn("Записала: <b>b город</b>. Живёт в Казани", text)
        self.assertIn(f"m:memory:undo:{self.last()[0]}", self.con.execute("SELECT buttons FROM outbox").fetchone()[0])

    def test_silent_when_nothing_changed(self):
        self.fill()
        self.go()
        self.go(DAY)
        self.assertEqual((self.out(), self.last()[1]), ([], "empty"))

    def test_asked_in_telegram_gets_an_answer(self):
        self.said(MOVED)
        for got, word in (({}, "всё уже в порядке"), (RuntimeError(), "Не получилось")):
            with contextlib.redirect_stdout(io.StringIO()):
                memory.cli(["tidy"])
            self.said(MOVED)
            self.answer(got)
            self.go()
            self.go(NIGHT + 5)
            self.assertIn(word, self.out()[-1])
        self.assertEqual(len(self.out()), 2)

    def test_app(self):
        def do(what, **kw):
            return app.obey(self.con, {"id": 1, "do": what, "with": kw})
        self.assertIn("не запущена", do("tidy_now")["error"])
        with mock.patch.object(app.paths, "locked", return_value=True):
            do("tidy_now")
        self.assertTrue(do("notes")["ok"]["tidy"]["busy"])
        self.said(MOVED)
        self.answer({"write": [self.write()]})
        self.go()
        got = do("notes")["ok"]
        self.assertFalse(got["tidy"]["busy"])
        self.assertEqual((got["notes"][0]["itself"], got["notes"][0]["quote"]), (True, "я переехал в Казань"))
        one, = got["tidy"]["passes"]
        self.assertEqual((one["ops"][0]["how"], one["ops"][0]["name"]), ("new", "город"))
        self.assertIn("Вернула", do("tidy_undo", id=one["id"])["ok"]["text"])
        do("tidy_set", on=False, tell=False)
        got = do("notes")["ok"]
        self.assertEqual((got["notes"], got["tidy"]["on"], got["tidy"]["tell"], got["tidy"]["passes"][0]["undone"]), ([], False, False, True))

    def test_command_needs_no_question(self):
        self.assertIn("tidy", common.WRITE["memory"].split("|"))


if __name__ == "__main__":
    unittest.main()

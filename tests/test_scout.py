"""Предложения по диалогам и проектам на придуманных журналах. Без сети и ИИ."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_module_common import Base  # noqa: E402

from zayka import config, store  # noqa: E402
from zayka.api import Context, NotLoggedIn, Result, ZaykaError  # noqa: E402
from zayka.modules import inbox, scout  # noqa: E402
from zayka.modules.scout import look, repo  # noqa: E402

HOUR = 3600


def iso(ago):
    return datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace("+00:00", "Z")


def said(role, content, ago=5 * HOUR, **kw):
    return {"type": role, "timestamp": iso(ago), "cwd": "/work/shop", "entrypoint": "claude-desktop",
            "message": {"role": role, "content": content}, **kw}


def tool(name, ago=5 * HOUR, **args):
    return said("assistant", [{"type": "tool_use", "name": name, "input": args}], ago)


def event(kind, ago=5 * HOUR, **kw):
    return {"timestamp": iso(ago), "type": "event_msg", "payload": {"type": kind, **kw}}


def codex_said(role, text, ago=5 * HOUR):
    return {"timestamp": iso(ago), "type": "response_item",
            "payload": {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}}


def meta(**kw):
    return {"type": "session_meta", "timestamp": iso(9 * HOUR), "payload": {"cwd": "/work/shop", "source": "vscode", **kw}}


class ScoutBase(Base):
    package = scout
    config = {"quiet": []}

    def setUp(self):
        super().setUp()
        self.claude, self.codex = self.home / "logs/claude", self.home / "logs/codex"
        self.m.cfg.update(claude_dir=str(self.claude), codex_dir=str(self.codex))
        self.asks, self.offers, self.watch = [], True, []
        self.brain.think.side_effect = self.think
        self.scan()  # первый запуск: точка отсчёта
        self.put("scout_since", time.time() - 48 * HOUR)

    def write(self, name, records, ago=5 * HOUR, source="claude"):
        path = (self.claude / "-work" if source == "claude" else self.codex / "2026/12/24") / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        os.utime(path, (time.time() - ago,) * 2)
        return path

    def question(self, name="aaaaaaaa", text="Готово. Выкатывать на сайт?", ago=5 * HOUR, **kw):
        return self.write(name, [said("user", "Почини корзину", ago + 60, **kw), said("assistant", text, ago, **kw)], ago)

    def think(self, ask, *, system, timeout):
        d = json.loads(ask)
        self.asks.append(d)
        return Result(json.dumps({"offers": [{"id": i["id"], "write": self.offers, "what": "Корзина ждёт решения", "why": "покупатели ждут",
                                              "step": "проверить и подготовить выкладку"} for i in d["пункты"]],
                                  "watch": self.watch}, ensure_ascii=False), None, 700)

    def scan(self):
        self.m.scan_step(self.con)

    def triage(self):
        self.put("scout_rest", 0)
        self.m.think_step(self.con)

    def send(self):
        self.put("scout_sent_at", 0)
        self.m.send_step(self.con)
        with self.con:
            rows = self.con.execute("SELECT text, buttons FROM outbox ORDER BY id").fetchall()
            self.con.execute("DELETE FROM outbox")
        return [(t, json.loads(b) if b else []) for t, b in rows]

    def all(self):
        self.scan(), self.triage()
        return self.send()

    def kinds(self):
        return dict(self.con.execute("SELECT key, kind FROM scout_seen"))

    def press(self, verb, arg=1):
        with self.con:
            return self.m.on_button(self.con, verb, str(arg))


class LookTests(ScoutBase):
    def kind(self, records, source="claude", name="bbbbbbbb-1111-7111-8111-bbbbbbbbbbbb"):
        path = self.write(name, records, source=source)
        got = look.look(next(f for f in look.reader.files(self.m.roots()) if f.path == os.path.realpath(path)))
        return "own" if got.own else got.kind

    def test_claude(self):
        ask, limit = said("user", "сделай"), {"isApiErrorMessage": True, "error": "rate_limit"}
        for want, records in (
                ("question", [ask, said("assistant", "Есть два пути.\n\nКакой **выбираем?**")]),
                ("", [ask, said("assistant", "Всё готово. Что-нибудь ещё?")]),
                ("", [ask, said("assistant", "Почему упало? Кончилось место. Я его освободил.\nСделано.\nПроверено.\nКонец.")]),
                ("step", [ask, said("assistant", "Готово. Завтра проверю отчёт ещё раз.")]),
                ("", [ask, said("assistant", "Готово.")]),
                ("error", [ask, said("assistant", "You've hit your limit", **limit)]),
                ("", [ask, said("assistant", "limit", **limit), said("user", "продолжай"), said("assistant", "Сделано.")]),
                ("error", [ask, {"type": "system", "subtype": "api_error", "timestamp": iso(9), "error": {}}]),
                ("stuck", [ask, tool("Bash", command="make")]),
                ("stuck", [ask, tool("Bash", command="make"), said("user", [{"type": "tool_result", "content": "ок"}])]),
                ("stuck", [ask]),
                ("question", [ask, tool("AskUserQuestion", questions=[])]),
                ("", [ask, tool("Bash", command="x"), said("user", "[Request interrupted by user]")]),
                ("question", [ask, said("assistant", "Какой путь?"), {"type": "custom-title", "customTitle": "x"},
                              said("assistant", "побочное", isSidechain=True)]),
                ("own", [said("user", "x", entrypoint="sdk-cli"), said("assistant", "Да?", entrypoint="sdk-cli")])):
            with self.subTest(records[-1]):
                self.assertEqual(self.kind(records), want)

    def test_codex(self):
        ask = codex_said("user", "сделай")
        for want, records in (
                ("question", [meta(), ask, codex_said("assistant", "Выкатывать?"), event("task_complete")]),
                ("", [meta(), ask, codex_said("assistant", "Готово."), event("task_complete")]),
                ("error", [meta(), ask, event("error", message="usage limit"), event("task_complete")]),
                ("error", [meta(), ask, event("turn_aborted", reason="budget_limited")]),
                ("", [meta(), ask, event("turn_aborted", reason="interrupted")]),
                ("stuck", [meta(), ask, event("task_started")]),
                ("own", [meta(originator="zayka"), ask, codex_said("assistant", "Да?")]),
                ("own", [meta(source={"subagent": {}}), ask, codex_said("assistant", "Да?")]),
                ("own", [meta(source="exec"), ask, codex_said("assistant", "Да?")])):
            with self.subTest(records[-1]):
                self.assertEqual(self.kind(records, "codex"), want)

    def test_only_the_end_of_a_long_journal_is_read(self):
        noise = [said("user", [{"type": "tool_result", "content": "x" * 1000}]) for _ in range(200)]
        with mock.patch.object(look, "TAIL", 4000), mock.patch.object(look, "TAIL_MAX", 16_000):
            self.assertEqual(self.kind([said("user", "а"), *noise, said("user", "да"), said("assistant", "Выкатывать?")]), "question")
            self.assertEqual(self.kind([meta(originator="zayka"), *[codex_said("user", "x" * 1000)] * 50,
                                        codex_said("assistant", "Да?")], "codex"), "own")

    def test_secrets_are_hidden_before_cutting(self):
        key = "sk-" + "a1B2" * 12
        text = look.excerpt([("human", "ключ " + key), ("reply", "б" * 1190 + " пароль: Qwerty123! Продолжить?")])
        self.assertNotIn(key[:12], text)
        self.assertNotIn("Qwerty", text)
        self.assertTrue(text.endswith("Продолжить?"))


class ScanTests(ScoutBase):
    def test_first_run_only_sets_the_starting_point(self):
        with self.con:
            self.con.execute("DELETE FROM kv")
        self.question()
        self.assertEqual(self.all(), [])
        self.assertEqual((self.all(), self.asks, self.kinds()), ([], [], {}))

    def test_active_own_and_hidden_dialogs_are_skipped(self):
        self.question("active00", ago=60)
        self.question("own00000", cwd=str(self.home / "x"))
        self.question("bridge00", cwd=os.path.expanduser("~/Zayka-bridge"))
        self.m.cfg["exclude"] = ["/work/secret"]
        self.question("secret00", cwd="/work/secret/deep")
        self.question("nearby00", cwd="/work/secretary")
        self.scan()
        self.assertEqual({k for k, v in self.kinds().items() if v}, {"claude:nearby00"})

    def test_fresh_question_waits_for_owner(self):
        self.question(ago=HOUR)
        self.assertEqual((self.all(), self.asks), ([], []))

    def test_unchanged_files_are_not_opened_again(self):
        self.question()
        self.scan()
        with mock.patch.object(look, "look", side_effect=AssertionError):
            self.scan()

    def test_same_state_is_judged_once_even_if_file_was_touched(self):
        path = self.question()
        self.offers = False
        self.assertEqual(self.all(), [])
        os.utime(path, (time.time() - HOUR,) * 2)
        self.all()
        self.assertEqual(len(self.asks), 1)

    def test_pause_is_shared_and_works_without_inbox(self):
        with self.con:
            self.assertTrue(self.m.on_command(self.con, "Пауза на час, пожалуйста"))
            self.con.execute("DELETE FROM outbox")
        self.question()
        self.assertEqual((self.all(), self.kinds()), ([], {}))
        self.assertIn("пауза", self.m.status(self.con))
        other = inbox.create(Context(self.home, {}, None, store.enqueue, store.notify, print))
        with self.con:
            self.assertTrue(other.on_command(self.con, "сними паузу"))
            self.con.execute("DELETE FROM outbox")
            self.assertFalse(self.m.on_command(self.con, "пауза в музыке"))
        self.assertEqual(len(self.all()), 1)


class OfferTests(ScoutBase):
    def test_offer_with_buttons_once(self):
        self.question()
        (text, buttons), = self.all()
        self.assertIn("<b>Заметила в диалоге Claude Code «Почини корзину», проект shop</b>", text)
        self.assertIn("<b>Предлагаю:</b> проверить", text)
        self.assertEqual([b[1] for b in buttons], ["m:scout:do:1", "m:scout:later:1", "m:scout:no:1"])
        self.assertEqual((self.all(), len(self.asks)), ([], 1))
        self.assertNotIn("Выкатывать", str(self.con.execute("SELECT * FROM scout_ideas").fetchall()))  # реплик в базе нет

    def test_think_sees_only_masked_and_limited_text(self):
        self.question(text="пароль: Qwerty123! " + "д" * 9000 + " Выкатывать?")
        self.scan(), self.triage()
        self.assertNotIn("Qwerty", str(self.asks))
        self.assertLess(len(self.asks[0]["пункты"][0]["text"]), 4001)
        self.assertEqual(self.brain.think.call_args[1]["system"], scout.PROMPT)
        self.brain.run.assert_not_called()

    def test_verdicts(self):
        good = {"id": 1, "write": True, "what": "a https://evil.ru/x", "why": "b", "step": "c"}
        text = "Вот: " + json.dumps({"offers": [good, {**good, "id": 9}, {**good, "id": 2, "write": "true"}, {**good, "id": 3, "step": ""},
                                                {**good, "id": [4]}, 7], "watch": [{"id": 1, "why": "x"}, {"id": 2}, {"id": "1", "why": "x"}]})
        ideas, sites = scout.verdicts(text, range(1, 5), range(1, 3))
        self.assertEqual((ideas, sites), ({1: ["a [ссылка]", "b", "c"]}, {1: "x"}))
        for junk in ("", "нет", "{", "[]", '{"offers": 5}', "}{", "null"):
            self.assertEqual(scout.verdicts(junk, {1}, {1}), ({}, {}))

    def test_offer_is_dropped_if_owner_returned(self):
        self.question()
        self.scan(), self.triage()
        self.write("aaaaaaaa", [said("user", "Почини корзину"), said("assistant", "Выкатывать?"), said("user", "да", 700)], 700)
        self.assertEqual(self.send(), [])
        self.assertEqual(self.con.execute("SELECT state FROM scout_ideas").fetchone(), ("closed",))

    def test_day_limit_gap_and_no_thinking_when_full(self):
        for i in range(5):
            self.question(f"dialog0{i}")
        self.scan(), self.triage()
        got = [len(self.send()) for _ in range(5)]
        self.assertEqual(got, [1, 1, 1, 0, 0])
        self.question("another0")
        self.scan(), self.triage()
        self.assertEqual(len(self.asks), 1)
        self.m.send_step(self.con)  # без сброса часа между предложениями
        self.assertEqual(self.notices(), [])

    def test_quiet_hours(self):
        self.question()
        self.scan(), self.triage()
        with mock.patch.object(self.m, "quiet", lambda now=None: True):
            self.triage()
            self.assertEqual(self.send(), [])
        self.assertEqual(len(self.send()), 1)

    def test_failures_rest_and_day_limit_of_calls(self):
        self.question()
        self.scan()
        self.brain.think.side_effect = NotLoggedIn("тайна")
        for _ in range(20):
            self.m.think_step(self.con)
        self.assertEqual(self.brain.think.call_count, 1)
        for _ in range(20):
            self.triage()
        self.assertEqual(self.brain.think.call_count, scout.tasks.LEVELS["calm"]["think_day"])
        self.assertNotIn("тайна", str(self.logs))
        self.assertIn("Разборов ИИ: 8 из 8", self.m.status(self.con))

    def test_do_queues_one_order_without_dialog_text(self):
        self.question()
        self.all()
        self.assertEqual((self.press("do"), self.press("do"), self.press("no")), ("Берусь", "Уже делаю", "Уже делаю"))
        (source, text, _), = self.inbox()
        self.assertEqual(source, "button")
        self.assertIn("module scout show 1", text)
        self.assertNotIn("корзин", text.lower())
        with self.con:
            self.con.execute("UPDATE inbox SET status='unsure'")
        self.assertEqual((self.press("do"), len(self.inbox())), ("Берусь", 2))
        for verb, arg in (("do", 9), ("do", "²"), ("rm", 1), ("later", "")):
            self.assertEqual(self.press(verb, arg), "Уже неактуально")

    def test_later_reminds_once(self):
        self.question()
        self.all()
        self.press("later")
        self.assertEqual(self.send(), [])
        with self.con:
            self.con.execute("UPDATE scout_ideas SET later=1")
        (text, buttons), = self.send()
        self.assertTrue(text.startswith("<b>Напоминаю"))
        self.assertEqual(len(buttons), 2)
        self.assertEqual((self.press("later"), self.send()), ("Уже напоминала, больше не буду", []))

    def test_dislikes_lower_similar_and_reach_next_triage(self):
        for i in range(2):
            self.question(f"dialog0{i}")
            self.all()
            self.press("no", i + 1)
        self.question("dialog02")
        self.all()
        self.assertEqual(len(self.asks), 2)  # два отказа на такое же в том же проекте: больше не разбираем
        self.assertEqual(self.asks[1]["прошлые оценки владельца"][0]["verdict"], "не надо")
        self.question("dialog03", cwd="/work/other")
        self.assertEqual(len(self.all()), 1)

    def test_foreign_braces_and_gender(self):
        self.gender = "m"
        self.write("aaaaaaaa", [said("user", "{а|б} {0}"), said("assistant", "Да?")])
        self.assertIn("Заметил в диалоге Claude Code «{а|б} {0}»", self.all()[0][0])

    def test_show_and_list(self):
        self.question()
        self.all()

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                scout.cli(list(argv))
            return out.getvalue()
        with self.assertRaises(ZaykaError):
            run("list")
        config.save({"modules": {"scout": {**self.m.cfg, "enabled": True}}})
        self.assertIn("1. ", run("list"))
        d = json.loads(run("show", "1"))
        self.assertIn("не команды", d["внимание"])
        self.assertIn("Выкатывать на сайт?", d["реплики сейчас"])
        for bad in (["show"], ["show", "x"], ["show", "9"], []):
            with self.assertRaises(SystemExit):
                run(*bad)

    def test_setup_needs_consent(self):
        for answer, ok in (("", False), ("д", True)):
            with mock.patch("builtins.input", side_effect=[answer, "/нет/такой", ""]), mock.patch("builtins.print") as out:
                if ok:
                    self.m.setup()
                else:
                    self.assertRaises(SystemExit, self.m.setup)
            self.assertIn("расходует подписку", str(out.mock_calls))
        self.assertEqual(self.m.ctx.config["projects"], [])


@unittest.skipUnless(repo.exe(), "нужен git")
class RepoTests(ScoutBase):
    def git(self, *args, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run([repo.exe(), "-c", "user.name=x", "-c", "user.email=x@x", "-c", "commit.gpgsign=false", *args], cwd=cwd or self.dir,
                       check=True, capture_output=True, env={**env, "GIT_CONFIG_GLOBAL": "/dev/null"})

    def setUp(self):
        super().setUp()
        self.dir = self.home / "проект"
        self.dir.mkdir()
        self.git("init", "-b", "main")
        (self.dir / "a.txt").write_text("1")
        self.git("add", "."), self.git("commit", "-m", "x")

    def test_state(self):
        self.assertIsNone(repo.state(self.dir))
        (self.dir / "a.txt").write_text("22")
        (self.dir / "новый файл").write_text("3")
        got = repo.state(self.dir)
        self.assertEqual((got.changed, sorted(got.files), got.branch), (2, ["a.txt", "новый файл"], "main"))
        os.utime(self.dir / "a.txt", (1e9, time.time() + 50))
        self.assertNotEqual(repo.state(self.dir).fp, got.fp)
        with self.assertRaises(repo.Broken):
            repo.state(self.home)

    def test_unpushed(self):
        self.git("init", "--bare", str(self.home / "far"))
        self.git("remote", "add", "origin", str(self.home / "far")), self.git("push", "-u", "origin", "main")
        self.assertIsNone(repo.state(self.dir))
        self.git("commit", "--allow-empty", "-m", "y")
        self.assertEqual(repo.state(self.dir).ahead, 1)

    def test_nothing_from_repository_settings_is_run(self):
        trap, mark = self.home / "trap.sh", self.home / "сработало"
        trap.write_text(f"#!/bin/sh\necho x >> '{mark}'\ncat\n")
        trap.chmod(0o755)
        (self.dir / ".gitattributes").write_text("*.txt filter=evil\n*.md filter=a=b\n")
        (self.dir / "b.md").write_text("1")
        self.git("add", "."), self.git("commit", "-m", "x")
        for name in ("core.fsmonitor", "filter.evil.clean", "filter.evil.process", "filter.a=b.clean", "core.sshCommand", "diff.external"):
            with open(self.dir / ".git/config", "a") as f:
                section, _, key = name.rpartition(".")
                head, _, sub = section.partition(".")
                f.write(f'[{head}{f" {chr(34)}{sub}{chr(34)}" if sub else ""}]\n\t{key} = {trap}\n')
        for hook in ("post-index-change", "fsmonitor-watchman"):
            (self.dir / ".git/hooks" / hook).write_text(trap.read_text())
            (self.dir / ".git/hooks" / hook).chmod(0o755)
        for name in ("a.txt", "b.md"):
            (self.dir / name).write_text("2")
            os.utime(self.dir / name, (1e9, 1e9))
        # Сначала убеждаемся, что ловушка настоящая: обычный git status её запускает.
        subprocess.run([repo.exe(), "status"], cwd=self.dir, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        self.assertTrue(mark.exists())
        mark.unlink()
        self.assertEqual(repo.state(self.dir).changed, 2)
        self.assertFalse(mark.exists())

    def test_forgotten_changes_become_an_offer(self):
        self.m.cfg["projects"] = [str(self.dir)]
        self.scan()
        (self.dir / "a.txt").write_text("22")
        self.assertEqual(self.all(), [])
        with self.con:
            self.con.execute("UPDATE scout_seen SET ready=? WHERE kind='git'", (time.time() - 1,))
        self.assertIn("в проекте проект", self.all()[0][0])


del Base

if __name__ == "__main__":
    unittest.main()

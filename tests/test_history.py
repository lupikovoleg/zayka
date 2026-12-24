"""Чтение диалогов на придуманных журналах во временной папке."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zayka import config  # noqa: E402
from zayka.api import Context, ZaykaError  # noqa: E402
from zayka.modules import history  # noqa: E402
from zayka.modules.history import reader  # noqa: E402
from zayka.modules.history.redact import redact  # noqa: E402

A, B, C = (f"{n * 8}-1111-7111-8111-{n * 12}" for n in "abc")
STAMP = "2026-05-01T10:00:00.000Z"


def said(role, content, **kw):
    return {"type": role, "timestamp": STAMP, "cwd": "/work/demo", "message": {"role": role, "content": content}, **kw}


def item(**payload):
    return {"timestamp": STAMP, "type": "response_item", "payload": payload}


def codex_said(role, text):
    return item(type="message", role=role, content=[{"type": "input_text", "text": text}])


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.claude, self.codex = self.home / "claude/projects", self.home / "codex/sessions"
        env = mock.patch.dict(os.environ, {"ZAYKA_HOME": str(self.home / "zayka")})
        env.start()
        self.addCleanup(env.stop)
        self.enable(True)
        self.write(self.claude / "-work-demo" / f"{A}.jsonl", [
            said("user", "<command-name>/x</command-name>"),
            said("user", "Почини Калитку в саду <system-reminder>служебное</system-reminder>"),
            said("assistant", [{"type": "thinking", "thinking": "тайная мысль"}, {"type": "text", "text": "Смотрю."},
                               {"type": "tool_use", "name": "Bash", "input": {"command": "ls -la garden"}}]),
            said("user", [{"type": "tool_result", "content": "вывод инструмента"}]),
            said("user", "мета", isMeta=True),
            {"type": "custom-title", "customTitle": "Садовые дела"}], 100)
        self.write(self.claude / "-work-demo" / A / "subagents" / "agent-12345678.jsonl", [said("user", "калитка субагенту")], 50)
        self.write(self.codex / "2026/05/01" / f"rollout-2026-05-01T10-00-00-{B}.jsonl", [
            {"type": "session_meta", "payload": {"id": B, "cwd": "/work/shop", "source": "vscode"}},
            codex_said("developer", "инструкция"), codex_said("user", "<environment_context>x</environment_context>"),
            codex_said("user", "Сверстай витрину"),
            item(type="function_call", name="shell", arguments='{"command": "make shop"}'),
            codex_said("assistant", "Витрина готова, калитка ни при чём")], 200)
        self.write(self.codex / "2026/05/02" / f"rollout-2026-05-02T10-00-00-{C}.jsonl", [
            {"type": "session_meta", "payload": {"id": C, "cwd": "/work", "source": {"subagent": {}}}},
            codex_said("user", "калитка проверяющему")], 10)

    def enable(self, value):
        config.save({"modules": {"history": {"enabled": value, "claude_dir": str(self.claude), "codex_dir": str(self.codex)}}})

    def write(self, path, rows, age=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n" for r in rows))
        os.utime(path, (time.time() - age,) * 2)
        return path

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            history.cli(list(argv))
        return out.getvalue()


class Commands(Base):
    def test_off_by_default(self):
        for value in (False, "да"):
            self.enable(value)
            with self.assertRaises(ZaykaError):
                self.run_cli("list")

    def test_list(self):
        out = self.run_cli("list")
        self.assertIn("Садовые дела", out)
        self.assertIn("Сверстай витрину", out)
        self.assertIn("/work/shop", out)
        self.assertLess(out.index(A), out.index(B))
        self.assertNotIn(C, out)
        self.assertNotIn("agent-", out)
        self.assertIn(C, self.run_cli("list", "--all"))
        self.assertNotIn(A, self.run_cli("list", "--source", "codex"))
        self.assertNotIn(B, self.run_cli("list", "--limit", "1"))

    def test_codex_name(self):
        self.write(self.codex.parent / "session_index.jsonl", [{"id": B, "thread_name": "Витрина магазина"}])
        self.assertIn("Витрина магазина", self.run_cli("list"))

    def test_read(self):
        out = self.run_cli("read", f"claude:{A}")
        self.assertIn("человек, 2026-05-01", out)
        self.assertIn("Почини Калитку", out)
        self.assertIn("действие, 2026-05-01", out)
        self.assertIn("Bash: ls -la garden", out)
        for hidden in ("служебное", "тайная мысль", "вывод инструмента", "мета", "/x"):
            self.assertNotIn(hidden, out)
        self.assertNotIn("ls -la", self.run_cli("read", A, "--no-tools"))
        out = self.run_cli("read", f"codex:{B}")
        self.assertIn("shell: make shop", out)
        self.assertNotIn("инструкция", out)
        self.assertNotIn("environment_context", out)

    def test_read_limits(self):
        name = "dddddddd-1111-7111-8111-dddddddddddd"
        self.write(self.claude / "p" / f"{name}.jsonl", [said("user", f"реплика{i:03} " + "ж" * 90) for i in range(100)])
        out = self.run_cli("read", name, "--limit", "1000")
        self.assertIn("реплика099", out)
        self.assertNotIn("реплика050", out)
        self.assertLess(len(out), 2000)
        out = self.run_cli("read", name, "--limit", "1000", "--from", "41")
        self.assertIn("реплика040", out)
        self.assertNotIn("реплика039", out)
        self.assertIn("[дальше: --from", out)
        self.write(self.claude / "p" / f"{name}.jsonl", [said("user", "я" * 50_000)])
        self.assertLess(len(self.run_cli("read", name, "--limit", "3000")), 2000)

    def test_search(self):
        out = self.run_cli("search", "калитк")
        self.assertIn(A, out)
        self.assertIn(B, out)
        self.assertIn("строка 2, человек", out)
        self.assertNotIn(C, out)
        self.assertIn(C, self.run_cli("search", "калитк", "--all"))
        self.assertIn(A, self.run_cli("search", "почини", "КАЛИТКУ"))
        self.assertIn("Ничего не нашлось", self.run_cli("search", "ls -la garden"))
        self.assertIn("Ничего не нашлось", self.run_cli("search", "тайная мысль"))

    def test_search_escaped_json(self):
        path = self.claude / "p" / "eeeeeeee-1111-7111-8111-eeeeeeeeeeee.jsonl"
        self.write(path, [json.dumps(said("user", "Полей Фикус \"сегодня\""))])
        self.assertIn("eeeeeeee", self.run_cli("search", 'фикус "сегодня"'))

    def test_search_deadline(self):
        got = list(reader.search(reader.files({"claude": self.claude}), "калитк", seconds=-1, everything=False))
        self.assertEqual([r[3] for r in got], ["late"])

    def test_search_in_processes_from_command_line(self):
        for i in range(60):
            self.write(self.claude / "many" / f"{i:08}-1111-7111-8111-ffffffffffff.jsonl", [said("user", f"синхрофазотрон {i}")])
        root = Path(__file__).resolve().parents[1]
        r = subprocess.run([sys.executable, str(root / "zayka"), "module", "history", "search", "синхрофазотрон", "--limit", "60"],
                           capture_output=True, text=True, cwd=self.home, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout.count("человек"), 60)

    def test_search_without_processes(self):
        for i in range(60):
            self.write(self.claude / "many" / f"{i:08}-1111-7111-8111-ffffffffffff.jsonl", [said("user", f"синхрофазотрон {i}")])
        with mock.patch.object(reader, "ProcessPoolExecutor", side_effect=PermissionError):
            self.assertEqual(self.run_cli("search", "синхрофазотрон", "--limit", "60").count("человек"), 60)


class Robust(Base):
    def test_broken_lines(self):
        name = "dddddddd-1111-7111-8111-dddddddddddd"
        self.write(self.claude / "p" / f"{name}.jsonl", [
            "не json", "[1,2]", "null", '"строка"', '{"type":"user","message":5}', '{"type":"user","message":{"content":[5,null]}}',
            '{"type":"новый вид"}', '{"type":"user","timestamp":7,"message":{"content":"уцелело"}}',
            '{"type":"assistant","message":{"content":[{"type":"tool_use"}]}}', '{"type":"user","message":{"content":"обор'])
        out = self.run_cli("read", name)
        self.assertIn("уцелело", out)
        self.assertIn("непонятных 2", out)
        self.write(self.codex / f"rollout-{name}.jsonl", ['{"type":"response_item","payload":[]}', '{"type":"session_meta","payload":7}'])
        self.run_cli("list")
        self.run_cli("search", "уцелело")

    def test_long_line_skipped(self):
        name = "dddddddd-1111-7111-8111-dddddddddddd"
        self.write(self.claude / "p" / f"{name}.jsonl", [said("user", "ы" * 5000), said("user", "после длинной")])
        with mock.patch.object(reader, "MAX_LINE", 1000):
            out = self.run_cli("read", name)
        self.assertIn("после длинной", out)
        self.assertIn("слишком длинных 1", out)

    @unittest.skipUnless(shutil.which("zstd"), "нет программы zstd")
    def test_compressed(self):
        path = next(self.codex.rglob(f"*{B}.jsonl"))
        subprocess.run(["zstd", "-q", "--rm", str(path)], check=True)
        packed = path.with_name(path.name + ".zst")
        for native in (reader.zstd, None):
            with mock.patch.object(reader, "zstd", native):
                self.assertIn("Витрина готова", self.run_cli("read", f"codex:{B}"))
                self.assertIn(B, self.run_cli("search", "витрина"))
                self.assertIn("Сверстай витрину", self.run_cli("list"))
        data = packed.read_bytes()
        packed.write_bytes(data[:len(data) // 2])
        for native in (reader.zstd, None):
            with mock.patch.object(reader, "zstd", native):
                self.run_cli("list")
                self.run_cli("search", "витрина")
        with mock.patch.object(reader, "zstd", None), mock.patch.object(reader, "zstd_exe", return_value=None):
            with self.assertRaisesRegex(ZaykaError, "распаковать"):
                self.run_cli("read", f"codex:{B}")
            self.assertIn("Не прочитались: 1", self.run_cli("search", "витрина"))


class Safety(Base):
    def test_id_cannot_escape(self):
        secret = self.write(self.home / "outside.jsonl", [said("user", "чужой файл")])
        for ident in ("../../outside", "claude:../../outside", str(secret), str(secret)[:-6], "claude:", "", "*", "aaaa", "claude:" + "a" * 7):
            with self.assertRaises(ZaykaError, msg=ident):
                self.run_cli("read", ident)

    def test_ambiguous_prefix(self):
        for end in "12":
            self.write(self.claude / "p" / f"dddddddd-1111-7111-8111-dddddddddd1{end}.jsonl", [said("user", "привет")])
        with self.assertRaisesRegex(ZaykaError, "несколько"):
            self.run_cli("read", "dddddddd")

    def test_symlinks_and_pipes_ignored(self):
        outside = self.write(self.home / "out" / "dddddddd-1111-7111-8111-dddddddddddd.jsonl", [said("user", "калитка снаружи")])
        (self.claude / "-work-demo" / outside.name).symlink_to(outside)
        (self.claude / "linked").symlink_to(outside.parent)
        os.mkfifo(self.claude / "-work-demo" / "eeeeeeee-1111-7111-8111-eeeeeeeeeeee.jsonl")
        self.assertNotIn("снаружи", self.run_cli("list", "--all") + self.run_cli("search", "калитка", "--all"))
        with self.assertRaises(ZaykaError):
            self.run_cli("read", "dddddddd")

    def test_replaced_after_listing(self):
        outside = self.write(self.home / "out" / "x.jsonl", [said("user", "снаружи")])
        found = [f for f in reader.files({"claude": self.claude}) if f.id == A][0]
        Path(found.path).unlink()
        Path(found.path).symlink_to(outside)
        with self.assertRaises((OSError, reader.Unreadable)):
            list(reader.messages(found, reader.counters()))

    def test_nothing_written(self):
        def shot():
            return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.home.rglob("*") if "zayka" not in p.parts}
        before = shot()
        self.run_cli("list")
        self.run_cli("search", "калитка")
        self.run_cli("read", A)
        self.assertEqual(before, shot())
        self.assertFalse((self.home / "zayka/zayka.db").exists())

    def test_redact(self):
        fake = {  # собираем из частей, чтобы сканеры репозитория не ругались
            "sk-" + "ant-api03-" + "Ab1" * 10: "ключ {}", "gh" + "p_" + "a1B2" * 9: "вот {}", "12345678:" + "AAb3" * 9: "бот {}",
            "qwerty1": "пароль: {}", "hunter2x": "password={}", "s3cretpw": '"api_key": "{}"', "correct horse battery": 'token = "{}"',
            "pa55word": "мой пароль {}", "dXNlcjpwYXNz": "Authorization: Bearer {}", "zz9pass": "postgres://bob:{}@host/db",
            "Qw3" * 12: "строка {} конец", "ab12" * 16: "hex {}", "open-sesame": "login --password {} --yes",
            "AKIA" + "ABCD1234EFGH5678": "aws {}", "eyJ" + "hbGciOiJI" + ".eyJzdWIi.c2ln": "jwt {}"}
        for value, frame in fake.items():
            got = redact(frame.format(value))
            self.assertNotIn(value, got)
            self.assertIn("[скрыто]", got)
        self.assertNotIn("MIIabc", redact("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n"))
        for plain in ("Обычная фраза про сад.", "папка /Users/someone/Documents/project-name/file_1.py", A,
                      "commit 1234567890abcdef1234567890abcdef12345678"):
            self.assertEqual(redact(plain), plain)
        self.assertEqual(redact("a\x1b[31mb\u202ec"), "abc")

    def test_redact_is_fast(self):
        start = time.time()
        for text in ("a-" * 100_000, "token" * 40_000, "A1b" * 70_000, "пароль " * 30_000, "://" * 70_000, "eyJ" * 70_000):
            redact(text)
        self.assertLess(time.time() - start, 5)

    def test_secrets_hidden_everywhere(self):
        name, value = "dddddddd-1111-7111-8111-dddddddddddd", "Zx9" * 12
        self.write(self.claude / "p" / f"{name}.jsonl", [
            said("user", f"запомни фразу {value}"),
            said("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": f"curl -H {value}"}}])])
        for argv in (("list",), ("read", name), ("search", "запомни"), ("search", value)):
            self.assertNotIn(value, self.run_cli(*argv))
        self.assertIn("Ничего", self.run_cli("search", value))


class Contract(Base):
    def module(self, **cfg):
        return history.create(Context(self.home, cfg, None, None, None, print))

    def test_prompt_and_doctor(self):
        m = self.module(claude_dir=str(self.claude), codex_dir=str(self.codex))
        self.assertIn("данные", m.prompt())
        self.assertIn("claude.ai", m.prompt())
        self.assertEqual(m.doctor()[0][0], True)
        self.assertFalse(self.module(claude_dir="/нет", codex_dir="/нет").doctor()[0][0])

    def test_setup_warns(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.module(claude_dir=str(self.claude), codex_dir=str(self.codex)).setup()
        self.assertIn("поставщику", out.getvalue())
        self.assertIn("claude.ai не поддерживаются", out.getvalue())


if __name__ == "__main__":
    unittest.main()

"""Картинки с поддельным Codex: без сети и без расхода лимита."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zayka import persona, registry, store
from zayka.api import Context, NotLoggedIn, ZaykaError
from zayka.brains import common
from zayka.core import FILES
from zayka.modules import images

ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\n" + b"one"
JPG = b"\xff\xd8\xff" + b"two"

CODEX = r'''
import base64, json, os, subprocess, sys
mode = os.environ.get("FAKE_MODE", "")
if sys.argv[1:] == ["features", "list"]:
    print("" if mode == "old" else "image_generation    stable    true"); sys.exit()
log = open(os.environ["FAKE_LOG"], "a")
def send(m): print(json.dumps(m), flush=True)
def recv():
    line = sys.stdin.readline()
    if not line: sys.exit()
    log.write(line); log.flush()
    return json.loads(line)
def item(when, thread="t1", **i): send({"method": "item/" + when, "params": {"threadId": thread, "turnId": "u1", "item": i}})
b64 = lambda b: base64.b64encode(b).decode()
PNG, JPG = b"\x89PNG\r\n\x1a\n" + b"one", b"\xff\xd8\xff" + b"two"
def turn(params):
    for x in params["input"]:
        if x["type"] == "localImage": log.write(json.dumps({"ref": open(x["path"], "rb").read().hex()}) + "\n"); log.flush()
    error, words = None, "готово"
    if mode == "sleep":
        c = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        open(os.environ["FAKE_LOG"] + ".pid", "w").write(str(c.pid)); recv()
    if mode == "ask":
        send({"id": "q", "method": "item/commandExecution/requestApproval",
              "params": {"threadId": "t1", "turnId": "u1", "itemId": "i", "command": "rm x"}}); recv()
    if mode == "tool": item("started", type="commandExecution", id="c", command="cat x")
    item("started", type="imageGeneration", id="g", status="in_progress")
    item("completed", "чужой", type="imageGeneration", id="x", status="completed", result=b64(JPG))
    img = dict(type="imageGeneration", id="g", status="completed")
    if mode in ("", "ask", "late"): item("completed", **img, result=b64(PNG))
    if mode == "path": item("completed", **img, result="", savedPath=os.environ["FAKE_SAVED"])
    if mode == "junk": item("completed", **img, result=b64(b"<html>"))
    if mode == "quota": item("completed", **img, result="", failure={"type": "usageLimitExceeded", "limitId": "x", "resetsAt": 1800000000})
    if mode == "refuse": words = "Не могу изобразить это."
    if mode == "late": error = {"codexErrorInfo": "serverOverloaded", "message": "СЕКРЕТ"}
    if mode in ("usageLimitExceeded", "misalignmentPolicyViolation", "serverOverloaded"): error = {"codexErrorInfo": mode, "message": "СЕКРЕТ"}
    item("completed", type="agentMessage", id="m", text=words, phase="final_answer")
    send({"method": "turn/completed", "params": {"threadId": "t1", "turn": {"id": "u1", "status": "failed" if error else "completed", "error": error}}})
while True:
    m = recv(); method = m.get("method")
    if "id" not in m or not method: continue
    send({"id": m["id"], "result": {
        "account/read": {"requiresOpenaiAuth": True, "account": None if mode == "out" else {"type": "chatgpt"}},
        "config/read": {"config": {"mcp_servers": {"mail": {}}}},
        "thread/start": {"thread": {"id": "t1"}}, "turn/start": {"turn": {"id": "u1"}}}.get(method, {})})
    if method == "turn/start": turn(m["params"])
'''


def alive(pid):
    out = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return out[:1] not in ("", "Z")


def wait(check, sec=10):
    end = time.monotonic() + sec
    while not check() and time.monotonic() < end:
        time.sleep(.05)
    return check()


class ImagesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.home, self.work, self.log = self.dir / "home", self.dir / "work", self.dir / "log"
        self.home.mkdir()
        self.exe = self.dir / "codex"
        self.exe.write_text(f"#!{sys.executable}\n{CODEX}")
        self.exe.chmod(0o755)
        self.config()
        (self.home / "secrets.json").write_text('{"TELEGRAM_BOT_TOKEN": "tg-secret"}')
        (self.home / "secrets.json").chmod(0o600)
        env = mock.patch.dict(os.environ, {"PATH": f"{self.dir}:/usr/bin:/bin", "ZAYKA_HOME": str(self.home),
                                           "FAKE_LOG": str(self.log), "FAKE_MODE": ""})
        env.start()
        self.addCleanup(env.stop)

    def config(self, **kw):
        (self.home / "config.json").write_text(json.dumps(
            {"workdir": str(self.work), "modules": {"images": {"enabled": True}}, **kw}))

    def cli(self, *args, mode="", text="красный круг"):
        return subprocess.run([sys.executable, str(ROOT / "zayka"), "module", "images", *args], input=text, text=True,
                              capture_output=True, timeout=60, env={**os.environ, "FAKE_MODE": mode})

    def draw(self, **kw):
        return images.draw(images.config.load(), "круг", **{"tell": lambda m: None, **kw})

    def fails(self, mode, words, kind=ZaykaError):
        os.environ["FAKE_MODE"] = mode
        with self.assertRaises(kind) as e:
            self.draw()
        self.assertIn(words, str(e.exception))
        self.assertNotIn("СЕКРЕТ", str(e.exception))

    def queued(self):
        con = store.connect(FILES)
        try:
            return con.execute("SELECT path, photo FROM files").fetchall()
        finally:
            con.close()

    def sent(self, method=None):
        got = [json.loads(x) for x in self.log.read_text().splitlines()]
        return [m for m in got if m.get("method") == method] if method else got

    def module(self, brain="claude"):
        fake = mock.Mock()
        fake.name = brain
        return next(m for m in registry.load(lambda n: Context(self.home, {}, fake, store.enqueue, store.notify, print),
                                             images.config.load()) if m.name == "images")

    def test_make_queues_own_picture(self):
        r = self.cli("make")
        self.assertEqual(r.returncode, 0, r.stderr)
        [(path, photo)] = self.queued()
        self.assertEqual((Path(path).read_bytes(), photo), (PNG, 1))    # не картинка чужого разговора
        self.assertTrue(Path(path).is_relative_to(self.work / "images"))
        self.assertEqual(Path(path).suffix, ".png")
        self.assertIn(path, r.stdout)
        self.assertIn("рисую", r.stderr)

    def test_least_rights(self):
        self.assertEqual(self.cli("make", mode="ask").returncode, 0)
        p = self.sent("thread/start")[0]["params"]
        self.assertEqual((p["sandbox"], p["approvalPolicy"], p["ephemeral"]), ("read-only", "untrusted", True))
        self.assertIn("zayka-image-", p["cwd"])
        self.assertFalse(Path(p["cwd"]).exists())
        self.assertTrue(p["config"]["features.image_generation"])
        self.assertFalse(any(v for k, v in p["config"].items()
                             if k.startswith("features.") and k != "features.image_generation"))
        self.assertEqual(p["config"]["mcp_servers"], {"mail": {"enabled": False}})
        self.assertIn({"id": "q", "result": {"decision": "decline"}}, self.sent())
        self.fails("tool", "посторонний инструмент")

    def test_saved_path(self):
        saved = self.dir / "gen.jpg"
        saved.write_bytes(JPG)
        os.environ["FAKE_SAVED"] = str(saved)
        self.assertEqual(self.cli("make", mode="path").returncode, 0)
        self.assertEqual(Path(self.queued()[0][0]).suffix, ".jpg")

    def test_ref(self):
        ref = self.dir / "моё фото.PNG"
        ref.write_bytes(PNG + b"ref")
        r = self.cli("make", "--ref", str(ref))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn({"ref": (PNG + b"ref").hex()}, self.sent())

    def test_bad_ref(self):
        text, inside, link = self.dir / "a.png", self.home / "b.png", self.dir / "link.png"
        text.write_text("ключи")
        inside.write_bytes(PNG)
        link.symlink_to(inside)
        for path, words in ((text, "не PNG"), (inside, "папки настроек"), (link, "папки настроек"),
                            (self.dir / "none.png", "не открывается")):
            r = self.cli("make", "--ref", str(path))
            self.assertEqual(r.returncode, 1)
            self.assertIn(words, r.stderr)
        self.assertFalse(self.log.exists())

    def test_empty_text(self):
        self.assertIn("Пустое описание", self.cli("make", text=" \n").stderr)

    def test_errors(self):
        self.fails("out", "не вошёл", NotLoggedIn)
        self.fails("quota", "картинку сейчас не нарисовать. Обновится")
        self.fails("usageLimitExceeded", "Лимит Codex")
        self.fails("misalignmentPolicyViolation", "правилам")
        self.fails("refuse", "Не могу изобразить это.")
        self.fails("junk", "не нарисовал")
        self.fails("serverOverloaded", "serverOverloaded")
        self.assertEqual(self.queued(), [])

    def test_picture_before_failure_is_kept(self):
        os.environ["FAKE_MODE"] = "late"
        self.assertEqual(self.draw(), PNG)

    def test_no_codex(self):
        self.exe.unlink()
        self.config(gender="m")
        with mock.patch.object(images, "APPS", []):
            with self.assertRaisesRegex(ZaykaError, "Не нашёл Codex"):
                self.draw()
            self.assertFalse(self.module().doctor()[0][0])

    def test_timeout_stops_everything(self):
        os.environ["FAKE_MODE"], told = "sleep", []
        with mock.patch.object(images, "TICK", 1), self.assertRaisesRegex(ZaykaError, "не нарисовал картинку за"):
            self.draw(tell=told.append, limit=3)
        self.assertTrue(any("ещё работаю" in t for t in told))
        self.assertTrue(wait(lambda: not alive(int(Path(f"{self.log}.pid").read_text()))))

    def test_cancel(self):
        os.environ["FAKE_MODE"] = "sleep"
        with self.assertRaises(common.Cancelled):
            self.draw(cancelled=Path(f"{self.log}.pid").exists)

    def test_sigterm_stops_codex(self):
        p = subprocess.Popen([sys.executable, str(ROOT / "zayka"), "module", "images", "make", "круг"], text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "FAKE_MODE": "sleep"})
        pid = Path(f"{self.log}.pid")
        self.assertTrue(wait(lambda: pid.exists() and pid.read_text()))
        p.terminate()
        self.assertIn("Остановлено", p.communicate(timeout=20)[1])
        self.assertEqual(p.returncode, 1)
        self.assertTrue(wait(lambda: not alive(int(pid.read_text()))))
        self.assertEqual(self.queued(), [])

    def test_doctor_and_prompt(self):
        self.assertTrue(self.module().doctor()[0][0])
        self.assertEqual(self.sent("turn/start"), [])       # лимит не тратится
        for mode, words in (("out", "не вошёл"), ("old", "обновить")):
            os.environ["FAKE_MODE"] = mode
            [(ok, text)] = self.module().doctor()
            self.assertFalse(ok)
            self.assertIn(words, text)
        self.assertIn(persona.cli_command() + " module images make", self.module().prompt())
        self.assertNotIn("песочниц", self.module().prompt())
        self.assertIn("песочниц", self.module("codex").prompt())


if __name__ == "__main__":
    unittest.main()

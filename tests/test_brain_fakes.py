"""Поддельные claude и codex для test_brain_*.py: без сети и без расхода токенов."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zayka import store
from zayka.brains import Cancelled

CLAUDE = r'''
import json, os, subprocess, sys, time
mode = os.environ.get("FAKE_MODE", "")
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"loggedIn": mode == "in"})); sys.exit(mode != "in")
text = sys.stdin.read()
for key in "--append-system-prompt-file", "--system-prompt-file":       # к концу хода файла уже нет
    if key in sys.argv:
        path = sys.argv[sys.argv.index(key) + 1]
        os.environ["FAKE_SYSTEM"], os.environ["FAKE_RIGHTS"] = open(path).read(), oct(os.stat(path).st_mode & 0o777)
judge = "проверяешь одно действие" in os.environ.get("FAKE_SYSTEM", "")
with open(os.devnull if judge else os.environ["FAKE_LOG"], "w") as f:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ), "text": text, "cwd": os.getcwd()}, f)
d = {"is_error": False, "result": text if len(text) < 100 else str(len(text)), "session_id": "s1",
     "usage": {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5, "server_tool_use": {"x": 1}}}
if judge:
    d["result"] = os.environ.get("FAKE_JUDGE", "SAFE")
    with open(os.environ["FAKE_LOG"] + ".judge", "a") as f: f.write(json.dumps({"env": dict(os.environ), "text": text}) + "\n")
if mode == "sleep":     # команда в своей группе процессов, как у настоящего Claude
    c = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; sleep 60 & wait; sleep 60"], start_new_session=True)
    open(os.environ["FAKE_LOG"] + ".pid", "w").write(str(c.pid)); time.sleep(60)
if mode == "lost": sys.exit("No conversation found with session ID: " + sys.argv[sys.argv.index("--resume") + 1])
if mode == "late": print("{"); sys.exit("No conversation found with session ID: old")
if mode == "junk": print("СЕКРЕТ не json"); sys.exit(1)
if mode.startswith("{"): d.update(json.loads(mode), is_error=True)
print(json.dumps(d)); sys.exit(d["is_error"])
'''

CODEX = r'''
import json, os, subprocess, sys
mode, log = os.environ.get("FAKE_MODE", ""), open(os.environ["FAKE_LOG"], "a")
def send(m): print(json.dumps(m), flush=True)
def recv():
    line = sys.stdin.readline()
    if not line: sys.exit()
    log.write(line); log.flush()
    return json.loads(line)
def note(method, **p): send({"method": method, "params": {"threadId": "t1", "turnId": "u1", **p}})
def ask(i, method, **p):
    send({"id": i, "method": method, "params": {"threadId": "t1", "turnId": "u1", **p}})
def answer(i):
    while True:
        m = recv()
        if m.get("id") == i and "method" not in m: return m
def item(when, **i): note("item/" + when, item=i)
CMD = "item/commandExecution/requestApproval"
def turn(text):
    if mode == "die": sys.exit()
    if mode in ("steer", "late steer"):
        while (m := recv()).get("method") != "turn/steer": pass
        send({"id": m["id"], **({"error": {"code": -32600, "message": "no active turn to steer"}} if mode == "late steer" else {"result": {"turnId": "u1"}})})
        text = m["params"]["input"][0]["text"]
    if mode == "sleep":
        c = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        open(os.environ["FAKE_LOG"] + ".pid", "w").write(str(c.pid)); recv()
    if mode == "twice":     # повтор того же, затем другое действие с тем же itemId
        ask("a", CMD, itemId="i1", command="touch a", cwd="/w"); ask("b", CMD, itemId="i1", command="touch a", cwd="/w")
        ask("c", CMD, itemId="i1", command="rm b", cwd="/w")
        for i in "abc": answer(i)
    if mode == "cmd":
        ask("a", CMD, itemId="i1", command=os.environ["FAKE_CMD"], cwd="/w"); answer("a")
    if mode == "file":
        item("started", type="fileChange", id="f1", changes=[{"path": "/w/n.txt", "kind": {"type": "add"}, "diff": "+привет"}])
        ask("a", "item/fileChange/requestApproval", itemId="f1"); answer("a")
        ask("b", "item/fileChange/requestApproval", itemId="unknown"); answer("b")
    if mode == "others":
        for i, x in enumerate(["item/permissions/requestApproval", "item/tool/requestUserInput", "mcpServer/elicitation/request",
                  "item/tool/call", "applyPatchApproval", "execCommandApproval", "attestation/generate", "new/thing"]):
            ask(f"o{i}", x, itemId="z"); answer(f"o{i}")
    if mode == "tool": item("started", type="commandExecution", id="c", command="cat x")
    if mode == "list": item("started", type="mcpToolCall", id="c", server="codex", tool="list_mcp_resources")
    send({"method": "turn/completed", "params": {"threadId": "helper", "turn": {"id": "u9", "status": "completed"}}})
    item("completed", type="agentMessage", id="m1", text="сейчас сделаю", phase="commentary")
    item("completed", type="agentMessage", id="m2", text=text if len(text) < 100 else str(len(text)), phase="final_answer")
    for _ in 1, 2: note("thread/tokenUsage/updated", tokenUsage={"total": {"totalTokens": 50}, "last": {"totalTokens": 7}})
    bad = json.loads(mode) if mode.startswith("{") else None
    note("turn/completed", turn={"id": "u1", "status": "failed" if bad else "completed", "error": bad})
while True:
    m = recv(); method = m.get("method")
    if "id" not in m or not method: continue
    if method == "thread/resume" and mode in ("lost", "locked"):
        say = "no rollout found for thread id t1" if mode == "lost" else "СЕКРЕТ"
        send({"id": m["id"], "error": {"code": -32600, "message": say}}); continue
    send({"id": m["id"], "result": {
        "account/read": {"requiresOpenaiAuth": True, "account": None if mode == "out" else {"type": "chatgpt", "email": "СЕКРЕТ", "planType": "plus"}},
        "config/read": {"config": {"mcp_servers": {"mail": {}}}},
        "thread/start": {"thread": {"id": "t1"}, "activePermissionProfile": None if mode == "old" else
                         {"id": m["params"].get("config", {}).get("default_permissions")}}, "turn/start": {"turn": {"id": "u1"}}}.get(method, {})})
    if method == "turn/start": turn(m["params"]["input"][0]["text"])
'''


def gone(pid):
    for _ in range(30):
        if subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()[:1] in ("", "Z"):
            return True
        time.sleep(.1)
    return False


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        for name, body in (("claude", CLAUDE), ("codex", CODEX)):
            (self.dir / name).write_text(f"#!{sys.executable} -IS\n{body}")
            (self.dir / name).chmod(0o755)
        self.work, self.log = self.dir / "work dir", self.dir / "log"
        self.work.mkdir()
        p = mock.patch.dict(os.environ, {
            "PATH": f"{self.dir}:/usr/bin:/bin", "FAKE_LOG": str(self.log), "ZAYKA_HOME": str(self.dir / "home"),
            "TELEGRAM_BOT_TOKEN": "tg-secret", "OTHER": "x tg-secret x", "ANTHROPIC_BASE_URL": "http://old",
            "CLAUDECODE": "1", "CODEX_HOME": str(self.dir / "codex-home"), "CLAUDE_CODE_OAUTH_TOKEN": "old"})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ZAYKA_TURN", None)

    def judged(self):
        p = Path(f"{self.log}.judge")
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def mode(self, m):
        os.environ["FAKE_MODE"] = m if isinstance(m, str) else json.dumps(m)

    def go(self, brain, text="привет", sid=None, ask=lambda a: "no", cancelled=lambda: False, system="Ты Зайка", **kw):
        return brain.run(text, sid, system=system, workdir=self.work, ask=ask, cancelled=cancelled, **kw)

    def live(self, turn, source="telegram", mixed=0):
        con = store.connect()
        with con:
            con.execute("INSERT INTO inbox(source,text,status,turn,mixed) VALUES(?,'x','running',?,?)", (source, turn, mixed))
        con.close()

    def stops(self, brain):
        """Отмена завершает и команду, которая живёт в своей группе процессов."""
        self.mode("sleep")
        pid = Path(f"{self.log}.pid")
        start = []

        def cancelled():
            if pid.exists() and pid.read_text() and not start:
                start.append(time.monotonic())
            return bool(start)
        with self.assertRaises(Cancelled):
            self.go(brain, cancelled=cancelled)
        self.assertLess(time.monotonic() - start[0], 6)
        self.assertTrue(gone(int(pid.read_text())))

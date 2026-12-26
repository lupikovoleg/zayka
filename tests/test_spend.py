import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import closing
from unittest import mock

from zayka import config, spend, store
from zayka.brains import codex
from zayka.brains.claude import Claude, Watch

A, S = "claude-opus-5-6", "claude-sonnet-5-6"


def use(i, w, r, o, **kw):
    return {"inputTokens": i, "cacheCreationInputTokens": w, "cacheReadInputTokens": r, "outputTokens": o, **kw}


class SpendTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.dict(os.environ, {"ZAYKA_HOME": d.name})
        p.start()
        self.addCleanup(p.stop)
        self.con = store.connect()
        self.addCleanup(self.con.close)

    def rows(self, what="what,brain,link,model,runs,failed,input,cache_write,cache_read,output,usd"):
        return self.con.execute(f"SELECT {what} FROM spend ORDER BY model").fetchall()

    def test_claude_takes_only_what_is_new(self):
        c = Claude({"auth": "gateway"}, {})
        end = {"type": "result", "modelUsage": {A: use(999, 999, 999, 999)}, "model_usage_since_last_result": {A: use(100, 30, 2000, 7, costUSD=1.5, costBasis="list"), S: use(5, 0, 0, 1)}}
        with spend.on("talk"):
            c.paid(end, resumed=True)
            c.paid({**end, "is_error": True}, resumed=True)
        self.assertEqual(self.rows(), [("talk", "claude", "gateway", A, 2, 1, 200, 60, 4000, 14, None), ("talk", "claude", "gateway", S, 0, 0, 10, 0, 0, 2, None)])

    def test_old_claude(self):
        c, u = Claude({"model": "opus"}, {}), {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5}
        c.paid({"modelUsage": {A: use(1, 2, 3, 4)}, "usage": u})        # новый разговор: весь расход его
        c.paid({"modelUsage": {A: use(1, 2, 3, 4)}, "usage": u}, resumed=True)
        self.assertEqual(self.rows("model,input,cache_write,cache_read,output"), [(A, 1, 2, 3, 4), ("opus", 3, 0, 5, 4)])

    def test_stopped_turn_is_counted_once(self):
        w = Watch()
        for d in ({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "m1", "model": A, "usage": {"input_tokens": 10, "cache_read_input_tokens": 50, "output_tokens": 1}}}},
                  {"type": "assistant", "message": {"id": "m1", "model": A, "usage": {"input_tokens": 10, "output_tokens": 1}, "content": []}},
                  {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 40}}},
                  {"type": "assistant", "parent_tool_use_id": "t", "message": {"id": "h1", "model": S, "usage": {"input_tokens": 7, "output_tokens": 2}, "content": []}}):
            self.assertFalse(w(json.dumps(d)))
        Claude({}, {}).paid(w.end, w, True)
        self.assertEqual(self.rows("model,runs,failed,input,cache_read,output"), [(A, 1, 1, 10, 50, 40), (S, 0, 0, 7, 0, 2)])

    def test_money_only_by_price_list(self):
        c = Claude({"auth": "api_key"}, {})
        c.paid({"modelUsage": {A: use(1, 0, 0, 1, costUSD=0.5, costBasis="list")}})
        c.paid({"modelUsage": {A: use(1, 0, 0, 1, costUSD=0.25, costBasis="list")}})
        c.paid({"modelUsage": {S: use(1, 0, 0, 1, costUSD=9, costBasis="unknown")}})
        self.assertEqual(self.rows("model,usd"), [(A, 0.75), (S, None)])

    def test_codex_does_not_count_cache_twice(self):
        bill = dict.fromkeys(spend.KINDS, 0)
        for _ in 1, 2:
            codex.count(bill, {"inputTokens": 1000, "cachedInputTokens": 800, "cacheWriteInputTokens": 50, "outputTokens": 60, "reasoningOutputTokens": 20})
        self.assertEqual(bill, {"input": 300, "cache_write": 100, "cache_read": 1600, "output": 120})

    def test_never_gets_in_the_way(self):
        spend.add("claude", "login", {A: {"input": "много"}})
        spend.add("claude", "login", {A: None})
        spend.add("claude", "login", {A: dict.fromkeys(spend.KINDS, 0)}, False)
        self.con.execute("BEGIN IMMEDIATE")         # база занята
        with mock.patch.object(spend.sqlite3, "connect", side_effect=spend.sqlite3.OperationalError):
            spend.add("claude", "login", {A: {"input": 1}})
        self.con.rollback()
        self.assertEqual(self.rows(), [])

    def test_threads(self):
        def work(what):
            with spend.on(what):
                for _ in range(20):
                    spend.add("claude", "login", {A: {"input": 1}})
        all_ = [threading.Thread(target=work, args=(w,)) for w in ("talk", "check", "talk")]
        [t.start() for t in all_], [t.join() for t in all_]
        self.assertEqual(sorted(self.rows("what,input,runs")), [("check", 20, 20), ("talk", 40, 40)])

    def test_module_pays_for_itself(self):
        class Brain:
            name = "claude"

            def think(self, text):
                spend.add("claude", "login", {A: {"input": 1}})
                return text
        named = spend.Named(Brain(), "inbox")
        self.assertEqual((named.think("a"), named.name, getattr(named, "compact", None)), ("a", "claude", None))
        self.assertEqual(self.rows("what"), [("inbox",)])

    def test_report(self):
        empty = spend.report(self.con, 30)
        self.assertEqual((empty["since"], empty["days"], empty["uses"]), ("", [], []))
        now = time.time()
        with self.con:
            for ago, n in ((0, 5), (2, 7), (20, 11), (500, 1)):
                self.con.execute("INSERT INTO spend(day,what,brain,link,model,runs,input) VALUES(?,?,?,?,?,1,?)", (spend.day(now - ago * 86400), "talk", "claude", "login", A, n))
        with spend.on("talk"):
            spend.add("claude", "login", {A: {"input": 1}})     # заодно убирает то, что старше срока
        with self.con:
            for ago, n in ((1, 100), (40, 900)):
                self.con.execute("INSERT INTO inbox(ext_id,created,tokens) VALUES(?,?,?)", (str(ago), now - ago * 86400, n))
        got = spend.report(self.con, 7)
        self.assertEqual([d["input"] for d in got["days"]], [0, 0, 0, 0, 7, 0, 6])
        self.assertEqual((got["uses"][0]["input"], got["models"][0]["model"], got["old"]), (13, A, 900))
        self.assertEqual(len(spend.report(self.con, 30)["days"]), 21)      # до начала учёта дней не рисуем


if __name__ == "__main__":
    unittest.main()

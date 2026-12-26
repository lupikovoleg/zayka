"""Local stand-in for both gateways. Gate(mode).url; modes: ok, notools, auth, limit, nomodel."""
import json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ERR = {"auth": (401, "authentication_error"), "limit": (429, "rate_limit_error"), "nomodel": (404, "not_found_error")}


class Gate:
    def __init__(self, mode="ok", key="dummy-key"):
        self.mode, self.key, self.seen, gate = mode, key, [], self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def send(self, code, data, kind="application/json"):
                self.send_response(code); self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data))); self.end_headers(); self.wfile.write(data)

            def do_HEAD(self): self.send(200, b"")

            def do_GET(self):
                gate.seen.append({"path": self.path, "body": {}})
                self.send(200, json.dumps({"data": [{"id": "claude-mock", "display_name": "Mock"}]}).encode())

            def do_POST(self):
                b = json.loads(self.rfile.read(int(self.headers["content-length"])))
                path = self.path.split("?")[0]
                gate.seen.append({"path": path, "body": b})
                good = self.headers.get("authorization") == "Bearer " + gate.key
                if gate.mode in ERR or not good:
                    code, kind = ERR.get(gate.mode, ERR["auth"])
                    return self.send(code, json.dumps({"type": "error", "error": {"type": kind, "message": kind}}).encode())
                ev = (gate.claude if path.endswith("/messages") else gate.codex)(b)
                self.send(200, "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in ev).encode(), "text/event-stream")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self): self.server.shutdown(); self.server.server_close()

    def claude(self, b):
        """First asks to Read the file named in the prompt, then repeats what the tool returned."""
        text = json.dumps(b["messages"], ensure_ascii=False)
        res = [c for m in b["messages"] if isinstance(m["content"], list) for c in m["content"] if c.get("type") == "tool_result"]
        path = re.search(r"/[^\s\"\\]+/probe\.txt", text)
        if self.mode == "ok" and not res and path and any(t.get("name") == "Read" for t in b.get("tools", [])):
            block, stop = {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {}}, "tool_use"
            delta = {"type": "input_json_delta", "partial_json": json.dumps({"file_path": path[0]})}
        else:
            m = re.search(r"word-[0-9a-f]+", json.dumps(res))
            block, stop = {"type": "text", "text": ""}, "end_turn"
            delta = {"type": "text_delta", "text": m[0] if m else "ok"}
        return [{"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": b["model"], "content": [],
                                                       "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": block}, {"type": "content_block_delta", "index": 0, "delta": delta},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}, {"type": "message_stop"}]

    def codex(self, b):
        """First runs cat on the file named in the prompt (or self.command), then repeats the output."""
        last = max((i for i, x in enumerate(b["input"]) if x.get("role") == "user"), default=0)
        outs = [x for x in b["input"][last:] if x.get("type") == "function_call_output"]
        path = re.search(r"/[^\s\"\\]+/probe\.txt", json.dumps(b["input"]))
        cmd = getattr(self, "command", None) or path and f"cat '{path[0]}'"
        if self.mode == "ok" and not outs and cmd and any(t.get("name") == "exec_command" for t in b.get("tools") or []):
            item = {"type": "function_call", "id": "fc_1", "call_id": f"call_{len(self.seen)}", "name": "exec_command", "arguments": json.dumps({"cmd": cmd})}
        else:
            out = json.dumps(outs); m = re.search(r"word-[0-9a-f]+|KEY_\w+", out)
            item = {"type": "message", "id": "m_1", "role": "assistant", "content": [{"type": "output_text", "text": m[0] if m else "ok"}]}
        use = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "input_tokens_details": None, "output_tokens_details": None}
        return [{"type": "response.created", "response": {"id": "r_1"}}, {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": {"id": "r_1", "usage": use}}]

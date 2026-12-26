"""Codex: один процесс `codex app-server` на ход, JSON-RPC построчно через stdio."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ..api import Limit, NotLoggedIn, PermissionAsk, Result, ZaykaError
from .. import config, permissions, persona, spend, store
from . import common, judge, links
from .claude import media

APPS = [f"/Applications/{app}.app/Contents/Resources/{path}" for app in ("ChatGPT", "Codex")
        for path in ("codex-cli/bin/codex", "codex")]
RPC_LIMIT = 60
FAREWELL = 1            # сколько после отмены ждать, что Codex закончит сам
LOGIN = "Codex не вошёл в аккаунт. Войдите в приложении или в терминале: codex login"
GATE = "ZAYKA_GATE_KEY"     # ключ чужого сервиса. Codex берёт его из окружения, а командам не передаёт
DENIED = "Недоступно: запрос отклонён."

# Чем модель могла бы читать файлы или ходить наружу. Для think всё это выключено.
OFF = ("shell_tool unified_exec apps plugins remote_plugin hooks multi_agent multi_agent_v2 view_image image_generation "
       "memories goals browser_use browser_use_external computer_use in_app_browser code_mode code_mode_host "
       "tool_suggest sleep_tool skill_mcp_dependency_install request_permissions_tool standalone_web_search").split()
# У Зайки своя память, модуль memory. Воспоминания самого Codex в её разговорах не читаются и не пишутся.
NO_MEMORY = {"features.memories": False, "memories.use_memories": False, "memories.generate_memories": False}
PERSONAL = ("plugins", "remote_plugin", "apps")      # личное владельца, включает настройка personal
# Всё остальное в think означает, что инструмент всё-таки сработал.
PLAIN = {"userMessage", "agentMessage", "reasoning", "plan", "contextCompaction", "hookPrompt"}

# Списки ресурсов MCP не отключаются, но серверы в think выключены, и списки эти пустые.
EMPTY = {"list_mcp_resources", "list_mcp_resource_templates"}


def harmless(item: dict) -> bool:
    return item.get("type") in PLAIN or (item.get("type") == "mcpToolCall" and item.get("server") == "codex"
                                         and item.get("tool") in EMPTY)


# Отказы в той форме, которую ждёт каждый запрос. Чего здесь нет, получает ошибку JSON-RPC.
REFUSE = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
    "item/tool/requestUserInput": {"answers": {}},
    "mcpServer/elicitation/request": {"action": "decline", "content": None},
    "item/tool/call": {"success": False, "contentItems": [{"type": "inputText", "text": DENIED}]},
    "applyPatchApproval": {"decision": {"denied": {"rejection": DENIED}}},
    "execCommandApproval": {"decision": {"denied": {"rejection": DENIED}}},
}


def count(bill: dict, u: dict):
    """У Codex прочитанное из кеша входит в inputTokens, а рассуждения в outputTokens."""
    read, write = u.get("cachedInputTokens") or 0, u.get("cacheWriteInputTokens") or 0
    for k, v in (("input", max(0, (u.get("inputTokens") or 0) - read - write)), ("cache_write", write), ("cache_read", read), ("output", u.get("outputTokens") or 0)):
        bill[k] += v


class Server:
    """Процесс app-server. Читает отдельный поток, вопросы владельцу задаёт другой: ход при этом не замирает."""

    def __init__(self, exe: str, cwd, env: dict, ask=None, cancelled=lambda: False, limit: float = common.TURN_LIMIT, turn="", progress=None, login=LOGIN):
        self.progress, self.login = progress or (lambda *a: None), login
        self.turn_id, self.who = turn, ""      # чей ход: владельца, модуля или сторожа
        self.ask, self.cancelled = ask, cancelled
        self.inbox, self.asks = queue.Queue(), queue.Queue()
        self.lock, self.n, self.pending = threading.Lock(), 0, 0
        self.closed = False
        self.changes: dict[str, list] = {}     # itemId -> правки файлов
        self.cwd = str(cwd)
        self.first: dict[str, tuple] = {}      # itemId -> что именно спросили первым
        self.answers: dict[str, str] = {}      # ключ -> ответ владельца
        self.resolved: set = set()             # запросы, которые сервер закрыл сам
        self.link, self.model = "login", ""
        self.p = common.spawn([exe, "app-server"], cwd, env, stderr=subprocess.DEVNULL)
        self.patience = common.Patience(limit, self.p.pid, alive=bool(ask))
        threading.Thread(target=self.read, daemon=True).start()
        if ask:
            threading.Thread(target=self.asking, daemon=True).start()

    def __enter__(self):
        try:
            self.call("initialize", {"clientInfo": {"name": "zayka", "title": "Zayka", "version": "1"}})
            self.write({"method": "initialized", "params": {}})
        except BaseException:
            self.__exit__(True)
            raise
        return self

    def __exit__(self, failed, *_):
        self.closed = True
        known = {}
        if not failed:      # дать серверу самому сохранить разговор
            known = common.tree([self.p.pid])
            try:
                self.p.stdin.close()
                self.p.wait(3)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        common.stop(self.p, known)
        self.asks.put((None, None, False))     # отпустить поток вопросов

    def read(self):
        try:
            for line in self.p.stdout:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if isinstance(m, dict):
                    self.inbox.put(m)
        except (OSError, ValueError):
            pass
        self.inbox.put(None)
        self.p.stdout.close()

    def write(self, m: dict):
        try:
            with self.lock:
                self.p.stdin.write(json.dumps(m, ensure_ascii=False) + "\n")
                self.p.stdin.flush()
        except (OSError, ValueError):
            if not self.closed:
                raise ZaykaError("Codex неожиданно завершился.") from None

    def recv(self, wait: float = common.POLL) -> dict | None:
        """Следующее сообщение или None, если пока тихо. Запросы сервера разбираются здесь же."""
        try:
            m = self.inbox.get(timeout=wait)
        except queue.Empty:
            return None
        if m is None:
            raise ZaykaError("Codex неожиданно завершился.")
        if "method" in m:
            pr = m["params"] = m.get("params") or {}
            if "id" in m:
                self.request(m)
            elif m["method"] == "item/started" and pr.get("item", {}).get("type") == "fileChange":
                self.changes[pr["item"]["id"]] = pr["item"].get("changes") or []
            elif m["method"] == "item/fileChange/patchUpdated":
                self.changes[pr.get("itemId")] = pr.get("changes") or []
            elif m["method"] == "serverRequest/resolved":
                self.resolved.add(pr.get("requestId"))
        return m

    def call(self, method: str, params: dict) -> dict:
        self.n += 1
        me, end = self.n, time.monotonic() + RPC_LIMIT
        self.write({"id": me, "method": method, "params": params})
        while True:
            m = self.recv()
            if m and m.get("id") == me and "method" not in m:
                if "error" in m:
                    raise RpcError(method, m["error"])
                got = m.get("result") or {}
                if method in ("thread/start", "thread/resume"):
                    self.model = got.get("model") or params.get("model") or ""
                return got
            if self.cancelled():
                raise common.Cancelled
            if time.monotonic() > end:
                raise ZaykaError(f"Codex не ответил вовремя ({method}).")

    # Запросы сервера

    def request(self, m: dict):
        pr = m["params"]
        ask = self.to_ask(m["method"], pr) if self.ask else None
        self.who = common.source(self.turn_id)  # посреди хода мозг мог прочитать пересланное
        got = self.verdict(ask, pr) if ask else ""
        if got == "allow":
            self.write({"id": m["id"], "result": {"decision": "accept"}})
        elif got == "deny" or ask and self.who == "scout":      # сторож только смотрит и владельца кнопками не беспокоит
            self.write({"id": m["id"], "result": {"decision": "decline"}})
        elif ask:
            self.pending += 1
            self.asks.put((m["id"], ask, got == "judge"))
        elif m["method"] in REFUSE:
            self.write({"id": m["id"], "result": REFUSE[m["method"]]})
        else:
            self.write({"id": m["id"], "error": {"code": -32601, "message": "not supported"}})

    def verdict(self, ask: PermissionAsk, pr: dict) -> str:
        """То же решение, что у хука Claude: "allow", "deny", "ask" или "judge"."""
        try:
            if ask.tool == "Bash":
                plain = pr.get("kind") in (None, "command") and not pr.get("networkApprovalContext")
                got = common.bash(ask.body, ask.cwd, self.who, True)
                return "judge" if got == "allow" and (not plain or common.foreign_note(self.turn_id, ask.body)) else got
            files = [p for c in self.changes.get(pr.get("itemId"), []) for p in (c.get("path"), (c.get("kind") or {}).get("move_path")) if p]
            got = {common.write(p, ask.cwd or self.cwd, self.who) for p in files}
            if pr.get("grantRoot"):
                got.add("ask")
            return next((v for v in ("deny", "ask", "judge") if v in got), "allow" if got else "ask")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            return "ask"

    def to_ask(self, method: str, pr: dict) -> PermissionAsk | None:
        """Вопрос владельцу или None, если показать нечего: тогда отказ."""
        item, why = pr.get("itemId") or "", pr.get("reason") or ""
        cwd = pr.get("cwd") or ""
        if not item:
            return None
        if method == "item/commandExecution/requestApproval":
            net, kind, cmd = pr.get("networkApprovalContext"), pr.get("kind") or "command", pr.get("command") or ""
            lines = [f"Доступ в сеть: {net.get('protocol')} {net.get('host')}"] if net else []
            if cmd:
                lines.append(("Ввод в запущенную команду:\n" if kind == "writeStdin" else "") + cmd)
            tool, body = "Bash", "\n".join(lines)
        elif method == "item/fileChange/requestApproval":
            verbs = {"add": "Создать", "delete": "Удалить", "update": "Изменить"}
            parts = []
            for c in self.changes.get(item, []):
                kind = c.get("kind") or {}
                move = f" -> {kind['move_path']}" if kind.get("move_path") else ""
                parts.append(f"{verbs.get(kind.get('type'), 'Изменить')} {c.get('path')}{move}\n{c.get('diff', '')}".rstrip())
            if not parts:
                return None
            if pr.get("grantRoot"):
                parts.insert(0, f"До конца хода разрешить запись в папку {pr['grantRoot']}")
            tool, body = "Изменение файлов", "\n\n".join(parts)
        else:
            return None
        if not body.strip():
            return None
        # Повтор того же действия идёт с тем же itemId. Но и другое действие (подкоманда, ввод, сеть) бывает
        # с тем же itemId: ему нужен свой ключ, иначе оно пройдёт по чужому «да».
        what = (tool, body, cwd)
        key = item
        if self.first.setdefault(item, what) != what:
            key += ":" + hashlib.sha256(repr(what).encode()).hexdigest()[:12]
        # До конца дела разрешаем только обычные команды: у правок файлов, ввода и доступа в сеть вопрос каждый раз свой.
        plain = tool == "Bash" and kind == "command" and not net
        return PermissionAsk(tool=tool, body=body, why=why, cwd=cwd, key=key, act=("bash",) if plain else ())

    def asking(self):
        while True:
            rid, ask, weigh = self.asks.get()
            try:
                if self.closed:
                    return
                if rid in self.resolved:
                    continue
                if ask.key not in self.answers:
                    try:
                        got, ask.doubt, ask.what, ask.risk = judge.settle(self.turn_id, self.who, ask.tool, ask.body, ask.cwd or self.cwd, not weigh, ask.why)
                        ask.facts = permissions.facts({"tool_name": ask.tool, "tool_input": {"command": common.unwrap(ask.body)}})
                        if ask.act == ("bash",):
                            from .. import grants
                            ask.cwd = ask.cwd or self.cwd
                            ask.act = grants.act("Bash", {"command": common.unwrap(ask.body)}, ask.cwd, not weigh)
                        self.answers[ask.key] = "yes" if got == "safe" else "no" if got == "deny" else "expired" if self.closed else self.ask(ask)
                    except Exception:       # любой сбой вопроса означает отказ
                        self.answers[ask.key] = "no"
                if not self.closed:
                    yes = self.answers[ask.key] == "yes"
                    if yes:
                        judge.outside(self.turn_id, ask.tool, ask.body)
                    self.write({"id": rid, "result": {"decision": "accept" if yes else "decline"}})
            except ZaykaError:
                return                      # сервер умер, об этом скажет основной поток
            finally:
                self.pending -= 1

    # Ход

    def turn(self, thread: str, text: str, strict=False, images=()) -> Result:
        bill, ok = dict.fromkeys(spend.KINDS, 0), False
        try:
            got = self.talk(thread, text, strict, images, bill)
            ok = True
            return got
        finally:        # остановили или сломалось: токены уже потрачены
            spend.add("codex", self.link, {self.model: bill}, ok)

    def talk(self, thread, text, strict, images, bill) -> Result:
        tid, last, final, used, total, size, live = None, "", "", 0, None, 0, ("", "")
        me = self.n = self.n + 1
        self.write({"id": me, "method": "turn/start",
                    "params": {"threadId": thread, "input": [{"type": "text", "text": text}, *images]}})
        spent, tick, looked, steers = 0.0, time.monotonic(), 0.0, {}
        while True:
            m = self.recv() or {}
            now = time.monotonic()
            if tid and not strict and now - looked > 1:
                looked = now
                self.steer(thread, tid, steers)
            if m.get("id") in steers and "method" not in m:
                got = steers.pop(m["id"])
                if "error" in m:            # ход как раз закончился
                    self.give_back(got)
            if not self.pending:
                spent += now - tick
            tick = now
            if self.cancelled():
                self.interrupt(thread, tid)
                raise common.Cancelled
            if self.patience.over(spent):
                raise ZaykaError("Мозг не ответил вовремя, ход остановлен.")
            method, pr = m.get("method"), m.get("params") or {}
            if m.get("id") == me and not method:
                if "error" in m:
                    raise RpcError("turn/start", m["error"])
                tid = m["result"]["turn"]["id"]
            if pr.get("threadId") != thread:
                continue                    # помощники Codex ведут собственные разговоры
            if method == "turn/started":
                tid = pr["turn"]["id"]
            elif method in ("item/started", "item/completed"):
                item = pr.get("item") or {}
                if strict and not harmless(item):
                    raise ZaykaError("Codex попытался применить инструмент при разборе чужого текста, разбор остановлен.")
                if item.get("type") in ("webSearch", "mcpToolCall"):
                    judge.outside(self.turn_id, "WebSearch")
                if method == "item/started" and item.get("type") in DOING:
                    self.progress(DOING[item["type"]], "", "")
                if method == "item/completed" and item.get("type") == "agentMessage":
                    last = item.get("text") or last
                    if item.get("phase") == "final_answer":
                        final = item.get("text") or final
            elif method == "item/agentMessage/delta":
                live = (pr.get("itemId"), (live[1] if live[0] == pr.get("itemId") else "") + str(pr.get("delta") or ""))
                self.progress("", "", live[1])
            elif method == "thread/tokenUsage/updated" and pr.get("turnId") == tid:
                usage = pr.get("tokenUsage") or {}
                if usage.get("total") != total:
                    total = usage.get("total")
                    size = (usage.get("last") or {}).get("totalTokens") or 0
                    used += size
                    count(bill, usage.get("last") or {})
            elif method == "turn/completed" and pr["turn"].get("id") == tid:
                self.give_back([x for got in steers.values() for x in got])
                if pr["turn"].get("status") != "completed":
                    raise failure(pr["turn"].get("error"), self.login)
                return Result(final or last, thread, used, size)

    def steer(self, thread, tid, steers):
        """Поправка владельца идёт прямо в работающий ход."""
        if not self.turn_id:
            return
        con = store.connect()
        try:
            if got := store.corrections(con, self.turn_id):
                text = persona.t(config.load(), "midway_steer", mark=store.owner_mark(con), text="\n\n".join(t for _, t in got))
                self.n += 1
                steers[self.n] = got
                self.write({"id": self.n, "method": "turn/steer",
                            "params": {"threadId": thread, "expectedTurnId": tid, "input": [{"type": "text", "text": text}]}})
        finally:
            con.close()

    @staticmethod
    def give_back(got):
        """Ход их не принял: ядро поставит следующей просьбой."""
        if got:
            con = store.connect()
            try:
                store.return_corrections(con, got)
            finally:
                con.close()

    def interrupt(self, thread, tid):
        """Попросить закончить самому, чтобы разговор сохранился целым. Недолго: дальше остановка силой."""
        if not tid:
            return
        try:
            self.write({"id": 0, "method": "turn/interrupt", "params": {"threadId": thread, "turnId": tid}})
            end = time.monotonic() + FAREWELL
            while time.monotonic() < end:
                m = self.recv(0.1) or {}
                if m.get("method") == "turn/completed" and m["params"].get("threadId") == thread:
                    return
        except ZaykaError:
            pass


# Чем занят ход, теми же именами, что у Claude
DOING = {"commandExecution": "Bash", "fileChange": "Edit", "webSearch": "WebSearch", "mcpToolCall": "mcp"}


class RpcError(ZaykaError):
    def __init__(self, method: str, error: dict):
        text = str((error or {}).get("message"))
        # Чужой сервис сменили или убрали: разговор привязан к прежнему и в новом не откроется.
        self.lost = (method == "thread/resume" and (error or {}).get("code") == -32600
                     and (text.startswith(("no rollout found for thread id", "invalid session id", "Cannot change this thread's model provider"))
                          or ((error or {}).get("data") or {}).get("type") == "modelProviderNotConfigured"))
        super().__init__(f"Codex: ошибка {method} (код {(error or {}).get('code')}).")


def failure(error: dict | None, login=LOGIN) -> ZaykaError:
    """Только служебный код: в сообщении сервера бывают адреса и куски запроса."""
    info = (error or {}).get("codexErrorInfo")
    status = None
    if isinstance(info, dict) and info:
        info, body = next(iter(info.items()))
        status = body.get("httpStatusCode") if isinstance(body, dict) else None
    if info == "unauthorized" or status == 401:
        return NotLoggedIn(login)
    if status == 404 and login != LOGIN:
        return ZaykaError(links.UNKNOWN)
    if status == 429:
        return Limit("Codex: просит подождать, запросов слишком много.")
    if info == "usageLimitExceeded":
        return Limit("Codex: лимит подписки исчерпан.")
    code = info if isinstance(info, str) and re.fullmatch(r"\w{1,50}", info) else "без кода"
    return ZaykaError(f"Codex: ход не завершён ({code}{f', {status}' if status else ''}).")


class Codex:
    name = "codex"

    def __init__(self, cfg: dict, secrets: dict):
        self.cfg, self.secrets = cfg, secrets
        self.auth = cfg.get("auth") or "login"
        if self.auth not in ("login", "gateway"):
            raise ZaykaError("Codex: auth может быть login или gateway.")
        self.told: dict[str, str] = {}      # разговор -> system, который он уже знает
        self.sandbox = cfg.get("sandbox") or "workspace-write"
        if self.sandbox not in ("read-only", "workspace-write", "danger-full-access"):
            raise ZaykaError("Codex: sandbox может быть read-only, workspace-write или danger-full-access.")

    def exe(self) -> str:
        got = common.find("codex", *APPS, Path.home() / ".local/bin/codex")
        if not got:
            raise ZaykaError("Codex не найден. Установите приложение ChatGPT или Codex CLI.")
        return got

    def home(self) -> str | None:
        """Личные правила Codex выполняют команды без нашего вопроса, а выключателя у app-server нет: проверено.
        Поэтому при них даём ему отдельную папку, где из личного только вход и настройки."""
        mine = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        if not any(mine.glob("rules/*.rules")):
            return None
        if self.auth == "login" and not (mine / "auth.json").is_file():
            raise ZaykaError("Codex: у тебя есть личные правила, которые выполняют команды без вопроса, а отделить их не "
                             "получилось: вход хранится не в файле. Убери правила из папки rules или выбери мозгом Claude.")
        own = config.home().expanduser().absolute() / "codex"
        own.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("auth.json", "config.toml"):
            link = own / name
            if link.is_file() and not link.is_symlink():
                # Codex обновил вход и положил на место ссылки новый файл. Старый вход уже не действует, поэтому новый
                # возвращаем владельцу. Настройки и вход старее личного не трогаем: пусть лежат.
                if name != "auth.json":
                    continue
                if link.stat().st_mtime < (mine / name).stat().st_mtime:
                    os.replace(link, own / "auth.old.json")
                else:
                    config.write_private((mine / name).resolve(), link.read_text())
            if not link.is_symlink() or os.readlink(link) != str(mine / name):
                link.unlink(missing_ok=True)
                link.symlink_to(mine / name)
        return str(own)

    def server(self, cwd, turn="", isolate=True, **kw) -> Server:
        exe, env = self.exe(), common.clean_env(self.secrets)
        if turn:
            env = common.turn_env(env, turn)
        if isolate and (home := self.home()):
            env["CODEX_HOME"] = home
        if self.auth == "gateway":
            env[GATE], kw["login"] = self.secret("CODEX_GATEWAY_TOKEN"), links.REFUSED
        s = Server(exe, cwd, env, turn=turn, **kw)
        s.link = self.auth
        return s

    def secret(self, name: str) -> str:
        if not self.secrets.get(name):
            raise NotLoggedIn(f"Codex: не задан {name}.")
        return self.secrets[name]

    def service(self, **more) -> dict:
        """Чужой сервис вместо OpenAI. Описание нужно и при продолжении разговора: сам Codex его не помнит."""
        if self.auth != "gateway":
            return {}
        return {"model_providers": {"zayka": {"name": "Gateway", "base_url": self.secret("CODEX_GATEWAY_URL"), "env_key": GATE, "wire_api": "responses", **more}},
                "shell_environment_policy": {"filters": {GATE: "exclude"}}}

    def login(self, s: Server) -> dict:
        if self.auth == "gateway":
            return {}
        d = s.call("account/read", {"refreshToken": False})
        if d.get("requiresOpenaiAuth") and not d.get("account"):
            raise NotLoggedIn(LOGIN)
        return d.get("account") or {}

    def options(self, cwd, model: str | None) -> dict:
        opts = {"cwd": str(cwd), "approvalPolicy": "untrusted", "approvalsReviewer": "user"}
        if self.auth == "gateway":
            opts["modelProvider"] = "zayka"
        return {**opts, "model": model} if model else opts

    def run(self, text, session_id, *, system, workdir, ask, cancelled, turn="", progress=None) -> Result:
        if self.sandbox != "danger-full-access" or common.source(turn) in ("scout", common.PART):
            # Штатный узкий выход: из песочницы выходит одна команда, а папка с секретами в неё не добавляется.
            system += (f"\n\nКоманды, которые начинаются с {persona.cli_command()}, сразу запускай вне песочницы: "
                       "sandbox_permissions со значением require_escalated. Внутри им недоступны база и сеть.")
        system = system.replace(persona.cli_command(), common.SHORT)
        # Папку с секретами здесь закрывает вопрос владельцу: untrusted спрашивает и о cat. Запрет чтения в профиле
        # песочницы не годится: с ним и разрешённые владельцем команды остаются в песочнице и не работают.
        # Ходам, где говорить мог посторонний, запись закрыта и в рабочей папке: её откроет только ответ владельца.
        sandbox = "read-only" if common.source(turn) in ("scout", common.PART) else self.sandbox
        opts = {**self.options(workdir, self.cfg.get("model")), "sandbox": sandbox, "developerInstructions": system,
                "config": {**NO_MEMORY, **self.service(), "features.hooks": False, "notify": []}}
        with self.server(workdir, turn, limit=common.turn_limit(), ask=ask, cancelled=cancelled, progress=progress) as s:
            self.login(s)
            if self.cfg.get("effort"):
                opts["config"]["model_reasoning_effort"] = self.cfg["effort"]
            if not self.cfg.get("personal"):
                mine = s.call("config/read", {"cwd": str(workdir)}).get("config") or {}
                opts["config"].update({f"features.{f}": False for f in PERSONAL},
                                      mcp_servers={n: {"enabled": False} for n in mine.get("mcp_servers") or {}})
            if session_id:
                try:
                    s.call("thread/resume", {**opts, "threadId": session_id, "excludeTurns": True})
                except RpcError as e:
                    say = "Codex: прошлый разговор не открывается. Начните новый: /new"
                    raise common.session_lost(say) if e.lost else ZaykaError(say) from None
                if self.told.get(session_id) != system:
                    self.retell(s, session_id, system)
            else:
                session_id = s.call("thread/start", opts)["thread"]["id"]
            self.told[session_id] = system
            return s.turn(session_id, text)

    @staticmethod
    def retell(s: Server, thread: str, system: str):
        """Продолженный разговор не замечает новых developerInstructions, поэтому добавляем их сообщением."""
        try:
            s.call("thread/inject_items", {"threadId": thread, "items": [{
                "type": "message", "role": "developer",
                "content": [{"type": "input_text", "text": "Действующие инструкции, прежние заменены:\n" + system}]}]})
        except RpcError:
            pass        # старый Codex так не умеет: останутся инструкции из начала разговора

    def think(self, text, *, system, timeout=180, images=()) -> Result:
        # Картинка идёт прямо в запросе, а не файлом: читать с диска по-прежнему нечего и незачем.
        images = [{"type": "image", "url": f"data:{media(i)};base64,{base64.b64encode(i).decode()}"} for i in images]
        with tempfile.TemporaryDirectory(prefix="zayka-think-") as d, self.server(d, isolate=False, limit=timeout) as s:
            self.login(s)
            opts = self.options(d, self.cfg.get("think_model") or self.cfg.get("model"))
            off = {f"features.{f}": False for f in OFF}
            if self.cfg.get("think_effort"):
                off["model_reasoning_effort"] = self.cfg["think_effort"]
            got = s.turn(self.closed(s, d, {**opts, "baseInstructions": system, "developerInstructions": ""}, {**off, "agents.enabled": False}),
                         text, strict=True, images=images)
        return Result(got.text, None, got.tokens)

    def closed(self, s: Server, d, opts: dict, more: dict) -> str:
        """Разговор на один раз, которому не видны ни домашняя папка, ни секреты, ни сеть, ни чужие серверы MCP."""
        mine = s.call("config/read", {"cwd": d}).get("config") or {}
        got = s.call("thread/start", {**opts, "ephemeral": True, "config": {
            **self.service(), **more, "web_search": "disabled", "project_doc_max_bytes": 0, "notify": [],
            "mcp_servers": {n: {"enabled": False} for n in mine.get("mcp_servers") or {}},
            "default_permissions": "zayka", "permissions": {"zayka": {"extends": ":read-only", "filesystem": {
                p: "deny" for p in [str(Path.home()), *common.secret_dirs()]}}}}})
        # Старый Codex мог не понять профиль и взять песочницу из личных настроек, а там бывает полный доступ.
        if (got.get("activePermissionProfile") or {}).get("id") != "zayka":
            raise ZaykaError("Codex не включил запрет чтения файлов, разбор остановлен. Его нужно обновить.")
        return got["thread"]["id"]

    def models(self) -> dict:
        """Какие модели есть и какая работает, когда своей не выбрали. Токены не тратятся."""
        if self.auth == "gateway":
            return {"now": "", "models": [{**m, "real": ""} for m in links.listed(self.secret("CODEX_GATEWAY_URL"), self.secret("CODEX_GATEWAY_TOKEN"))]}
        rows, more = [], None
        with tempfile.TemporaryDirectory(prefix="zayka-models-") as d, self.server(d, isolate=False) as s:
            self.login(s)
            for _ in range(10):
                got = s.call("model/list", {"limit": 100, "includeHidden": False, **({"cursor": more} if more else {})})
                rows += got.get("data") or []
                if not (more := got.get("nextCursor")):
                    break
            now = s.call("thread/start", {"cwd": d, "ephemeral": True, "config": {**NO_MEMORY, "features.hooks": False, "notify": []}}).get("model") or ""
        return {"now": now, "models": [{"id": str(m["model"]), "title": str(m.get("displayName") or m["model"]), "real": ""} for m in rows if m.get("model")]}

    def probe(self, model: str | None = None) -> None:
        """То же, что у Claude: короткий ход с файлом, который модель должна открыть сама."""
        with spend.on("setup"), links.riddle() as (d, word, ask), self.server(d, isolate=False, limit=links.WAIT) as s:
            self.login(s)
            opts = {**self.options(d, model or self.cfg.get("model")), "approvalPolicy": "never"}
            got = s.turn(self.closed(s, d, opts, {**NO_MEMORY, "features.hooks": False, **self.service(request_max_retries=0, stream_max_retries=0)}), ask)
        if word not in got.text:
            raise ZaykaError(links.DUMB)

    def check(self) -> str:
        if self.auth == "gateway":
            self.secret("CODEX_GATEWAY_URL"), self.secret("CODEX_GATEWAY_TOKEN")
            return "Codex: другой сервис задан, проверится первым ответом"
        with tempfile.TemporaryDirectory(prefix="zayka-check-") as d, self.server(d) as s:
            a = self.login(s)
        plan = f", план {a['planType']}" if a.get("planType") else ""
        return f"Codex: вход выполнен ({a.get('type') or 'свой поставщик'}{plan})"

"""Хук Claude PreToolUse. Сам решает и сам спрашивает владельца: ответ "ask" в режиме -p означал бы отказ, а молчание
при личных настройках отдало бы решение личным правилам владельца. Наш deny сильнее любых правил, это проверено пробой."""
import json
import os
import re
import sys
import time

from .. import config, permissions, persona, safe, store
from . import common, judge

# Не трогают ни файлов, ни сети: списки дел, помощники (их действия идут через этот же хук), навыки.
QUIET = set("TodoWrite TaskCreate TaskGet TaskList TaskUpdate TaskOutput BashOutput Task Agent Skill ToolSearch WebSearch "
            "ListMcpResourcesTool EnterPlanMode".split())
LOOKS = {"Read": "file_path", "Grep": "path", "Glob": "path", "LS": "path", "NotebookRead": "notebook_path"}
WRITES = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
# Сторожу можно только смотреть: остальное сразу отказ, без кнопки.
GUARD = {"Bash", "WebSearch", "WebFetch", "ToolSearch", "TodoWrite", *LOOKS}


def pattern(tool, inp, base):
    """Куда на самом деле ведёт маска Glob или Grep, если она выходит из папки поиска. None: никуда."""
    mask = str(inp.get("pattern" if tool == "Glob" else "glob") or "")
    if re.search(r"[{,](?:/|~|\.\.)", mask):
        raise ValueError("несколько путей в одной маске")
    if mask[:1] not in ("/", "~") and ".." not in mask.split("/"):
        return None
    fixed = re.split(r"[*?\[{]", mask)[0]
    return safe.real(fixed if fixed == mask else fixed.rpartition("/")[0] or "/", base)


def verdict(req, who="", seen=False):
    """"allow", "deny", "ask" (сразу кнопка) или "judge" (сначала судья). seen: ход уже читал чужие письма или чаты."""
    tool, inp, cwd = req.get("tool_name") or "", req.get("tool_input") or {}, str(req.get("cwd") or "")
    if tool in ("AskUserQuestion", "ExitPlanMode"):
        return "deny"
    got = "judge"
    if tool == "Bash":
        got = common.bash(str(inp.get("command") or ""), cwd, who)
    elif tool in LOOKS:
        path = str(inp.get(LOOKS[tool]) or cwd)
        real = safe.real(path, cwd or None)
        spots = [real]
        if tool in ("Glob", "Grep"):
            try:
                spots += [p for p in [pattern(tool, inp, real)] if p]
            except (ValueError, RuntimeError):
                return "deny" if who == "scout" else "judge"
        if safe.hidden(path) or any(map(safe.hidden, spots)):
            got = "ask"
        elif tool == "Grep" and any(p.is_dir() and safe.has_secret(p) for p in spots):
            got = "judge"
        elif who not in ("scout", common.PART) or all(map(safe.free, spots)):
            got = "allow"
    elif tool in WRITES:
        got = common.write(str(inp.get(WRITES[tool]) or ""), cwd, who)
    elif tool == "WebFetch" and not seen and safe.public_url(str(inp.get("url") or "")) or tool in QUIET:
        got = "allow"
    if who == "scout" and (got != "allow" or tool not in GUARD):
        return "deny"
    return got


def refusal(tool, who):
    return "hook_guard" if who == "scout" else "hook_question" if tool in ("AskUserQuestion", "ExitPlanMode") else \
        "hook_mixed" if who in ("mixed", common.PART) else "hook_code"


def main():
    req = json.load(sys.stdin)
    turn = permissions.hook_turn(req, os.environ)
    who, why = common.source(turn), ""
    if req.get("hook_event_name") == "Stop":
        if text := added(req, turn, "midway_end"):
            print(json.dumps({"decision": "block", "reason": text}))
        return
    if text := added(req, turn, "midway_step"):
        return say("deny", text)
    con = store.connect()
    seen = store.seen(con, turn)
    con.close()
    got = verdict(req, who, seen)
    if got == "allow" and req.get("tool_name") == "Bash" and common.foreign_note(turn, str((req.get("tool_input") or {}).get("command") or "")):
        got = "judge"
    if got == "deny":
        why = persona.t(config.load(), refusal(req["tool_name"], who))
    if got in ("judge", "ask"):
        fixed = got == "ask"
        body, about = permissions.describe(req)
        # Для поиска запускаемых файлов нужна команда без JSON с таймаутом. Судья по-прежнему видит все поля.
        inp = req.get("tool_input") or {}
        shell = inp.get("command") if req["tool_name"] == "Bash" and isinstance(inp.get("command"), str) else None
        got, *words = judge.settle(turn, who, req["tool_name"], body, str(req.get("cwd") or ""), fixed, about, shell=shell)
        answer = {"behavior": "allow"} if got == "safe" else permissions.alone(*words) if got == "deny" else permissions.decide(req, turn, words, fixed)
        got, why = answer["behavior"], answer.get("message", "")
        if got == "allow" and (text := added(req, turn, "midway_step")):    # пришло, пока ждали судью или кнопку
            got, why = "deny", text
    if got == "allow":
        inp = req.get("tool_input") or {}
        judge.outside(turn, req.get("tool_name") or "", " ".join(str(inp.get(k) or "") for k in ("command", *set(LOOKS.values()))))
    say(got, why)


def added(req, turn, key):
    """Что владелец дописал к просьбе. Помощнику внутри хода не отдаём: он не знает, о чём вся работа."""
    if not turn or req.get("agent_id"):
        return ""
    con = store.connect()
    try:
        got = store.corrections(con, turn)
        return persona.t(config.load(), key, mark=store.owner_mark(con), text="\n\n".join(t for _, t in got)) if got else ""
    finally:
        con.close()


def say(got, why):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": got,
                                             **({"permissionDecisionReason": why} if why and got == "deny" else {})}}))


def broken(e):
    """Проверка сломалась: действие не пройдёт, но молчать об этом нельзя. Не чаще раза в час."""
    judge.log(f"проверка разрешений: {type(e).__name__}")
    con = store.connect()
    with con:
        if time.time() - store.get(con, "hook_broken", 0) > 3600:
            store.put(con, "hook_broken", time.time())
            store.notify(con, persona.t(config.load(), "hook_broken"), html=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            broken(e)
        finally:
            sys.exit(2)

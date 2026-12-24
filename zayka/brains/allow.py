"""Хук Claude PreToolUse. Сам решает и сам спрашивает владельца: ответ "ask" в режиме -p означал бы отказ, а молчание
при личных настройках отдало бы решение личным правилам владельца. Наш deny сильнее любых правил, это проверено пробой."""
import json
import os
import re
import sys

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
    con = store.connect()
    seen = store.seen(con, turn)
    con.close()
    got = verdict(req, who, seen)
    if got == "deny":
        why = persona.t(config.load(), refusal(req["tool_name"], who))
    if got in ("judge", "ask"):
        got, *words = judge.settle(turn, who, req["tool_name"], permissions.describe(req)[0], str(req.get("cwd") or ""), got == "ask")
        answer = {"behavior": "allow"} if got == "safe" else permissions.decide(req, turn, words)
        got, why = answer["behavior"], answer.get("message", "")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": got,
                                             **({"permissionDecisionReason": why} if why and got == "deny" else {})}}))


if __name__ == "__main__":
    main()

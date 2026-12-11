"""Incident / change report from a conversation: problem, cause, what was run, resolution, follow-ups.

The chat model writes it from the conversation (questions, answers, tool calls and their output, clipped) and the
timeline of the tool calls recorded in the audit trail (times, hosts, commands, results)."""

from __future__ import annotations

import json
import time
from typing import Any

import hosts
import memory
import store

SYSTEM = (
    "You write incident and change reports for an operations team, from a conversation in which a user and an "
    "infrastructure assistant investigated or changed servers by running tools. Use only what the conversation and "
    "the timeline show: write 'unknown' or 'not verified' rather than guessing, and do not invent commands, times or "
    "results. Write in the language the user used in the conversation (headings too). Output Markdown only, with "
    "these sections:\n"
    "# <short title>\n"
    "**Summary**: two or three sentences.\n"
    "## Impact: what was affected (hosts, services, users) and for how long, if known.\n"
    "## Timeline: the key steps with their local time, from the timeline.\n"
    "## Root cause: what caused the problem, with the evidence; for a planned change, the reason for it.\n"
    "## Actions taken: per host, the commands that changed something, in code blocks, and what they did.\n"
    "## Resolution and current state: what was verified at the end and how.\n"
    "## Follow-ups: what remains to do or to watch (as a checklist).\n"
    "Keep it concise and factual. Never include passwords, tokens or private keys.")

MAX_CHARS = 60000


def timeline(st: Any, chat: str, limit: int = 300) -> list[str]:
    """One line per tool call of `chat` from the audit trail: local time, hosts, change/check, command or tool, status."""
    rows = st.execute("SELECT * FROM audit WHERE chat=? AND category='tool' ORDER BY id LIMIT ?", [chat, limit])
    smap = hosts.server_map()
    out = []
    for r in rows:
        d = json.loads(r["detail"]) if r["detail"] else {}
        args = d.get("args") or {}
        what = hosts.command_of(args) or r["action"] + " " + json.dumps({k: v for k, v in args.items()}, ensure_ascii=False)
        where = ", ".join(d.get("hosts") or hosts.hosts_of(args, smap)) or "-"
        kind = "CHANGE" if hosts.is_change(r["action"], args) else "check"
        out.append(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['ts']))} [{where}] {kind} {r['status']}: "
                   f"{what[:400]}" + (f"  — {d['purpose']}" if d.get("purpose") else ""))
    return [store.mask(x) for x in out]


def messages(history: list[dict], lines: list[str], budget: int = MAX_CHARS) -> list[dict]:
    """The request for the model: the conversation (tool output clipped; when too long, its beginning and end) and the
    timeline."""
    blocks = memory.transcript(history, tool_limit=1500)
    text = "\n".join(blocks)
    if len(text) > budget:
        head, tail, n = [], [], 0
        for b in blocks:                      # the start (the problem) and the end (the resolution) matter most
            if n + len(b) > budget // 3:
                break
            head.append(b)
            n += len(b)
        for b in reversed(blocks[len(head):]):
            if n + len(b) > budget:
                break
            tail.insert(0, b)
            n += len(b)
        text = "\n".join(head + [f"…[{len(blocks) - len(head) - len(tail)} messages in the middle left out]…"] + tail)
    tl = "\n".join(lines) if lines else "(no tool calls recorded)"
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"TIMELINE OF THE TOOL CALLS (from the audit trail):\n{tl}\n\nCONVERSATION:\n{text}"}]

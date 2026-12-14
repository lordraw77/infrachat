"""Chat modes (plan / auto / ask), approval of actions, per-user preferences (1.13)."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

import hosts


@pytest.mark.parametrize("tool,args,destructive", [
    ("execute_command", {"command": "rm -rf /var/lib/app"}, True),
    ("execute_command", {"command": "sudo systemctl stop nginx"}, True),
    ("execute_command", {"command": "qm destroy 105 --purge"}, True),
    ("execute_command", {"command": "DEBIAN_FRONTEND=noninteractive apt-get -y purge nginx"}, True),
    ("execute_command", {"command": "mysql -e 'DROP DATABASE app'"}, True),
    ("execute_command", {"command": "dnf install -y maven"}, False),
    ("execute_command", {"command": "systemctl restart chronyd"}, False),
    ("execute_command", {"command": "ls -la /etc; cat /etc/os-release"}, False),
    ("vm_delete", {"vmid": 1}, True), ("node_reboot", {}, True), ("delete_path", {}, True),
    ("service_control", {"action": "stop"}, True), ("service_control", {"action": "status"}, False),
    ("list_vms", {}, False), ("write_file", {}, False),
])
def test_destructive_detection(tool, args, destructive):
    assert hosts.is_destructive(tool, args) is destructive


def test_prompt_depends_on_the_mode(agent):
    plan = agent.build_system_prompt(["linux"], "plan")
    assert "Mode: PLAN" in plan and "read-only" in plan and "needs confirmation before" not in plan
    assert "the server stops and asks the user" in agent.build_system_prompt(["linux"], "auto", gate=True)
    assert "without confirmations" in agent.build_system_prompt(["linux"], "auto", gate=False)
    assert "Every tool call is shown to the user" in agent.build_system_prompt(["linux"], "ask")
    assert "needs confirmation before you do it" in agent.build_system_prompt(["linux"])   # the CLI: unchanged


def _gate(sv, session, mode, confirm, fn, args):
    events = []
    out = {}
    cancel = threading.Event()

    def run():
        out["r"] = sv.gate_tool(session, mode, confirm, "call1", fn, args, "why", lambda e, d: events.append((e, d)), cancel)
    t = threading.Thread(target=run)
    t.start()
    return t, events, out, cancel


def test_plan_blocks_changes_and_lets_checks_run(sv):
    assert sv.gate_tool("s", "plan", True, "c", "execute_command", {"command": "uptime"}, "", lambda *a: None, threading.Event()) == ""
    r = sv.gate_tool("s", "plan", True, "c", "execute_command", {"server_id": 1, "command": "dnf install -y x"}, "",
                     lambda *a: None, threading.Event())
    assert r.startswith("NOT RUN: PLAN mode")


def test_auto_runs_without_asking_unless_destructive(sv):
    sid = "aaaaaaaa-0000-0000-0000-000000000001"
    sv.S.turns[sid] = sv.Turn("", threading.Event())
    assert sv.gate_tool(sid, "auto", True, "c", "execute_command", {"command": "dnf install -y x"}, "", lambda *a: None, threading.Event()) == ""
    assert sv.gate_tool(sid, "auto", False, "c", "vm_delete", {"vmid": 1}, "", lambda *a: None, threading.Event()) == ""


def test_ask_waits_for_the_user_and_approve_all(sv):
    sid = "aaaaaaaa-0000-0000-0000-000000000002"
    sv.S.turns[sid] = turn = sv.Turn("", threading.Event())
    c = TestClient(sv.app)
    t, events, out, _ = _gate(sv, sid, "ask", True, "execute_command", {"command": "uptime"})
    for _ in range(50):
        if turn.approval:
            break
        time.sleep(0.02)
    assert events[0][0] == "approval" and events[0][1]["destructive"] is False
    assert c.post(f"/api/chats/{sid}/approval", json={"id": "other", "decision": "approve"}).status_code == 409
    assert c.post(f"/api/chats/{sid}/approval", json={"id": "call1", "decision": "maybe"}).status_code == 400
    assert c.post(f"/api/chats/{sid}/approval", json={"id": "call1", "decision": "approve_all"}).status_code == 200
    t.join(2)
    assert out["r"] == "" and events[-1][0] == "approval_result" and events[-1][1]["decision"] == "approve"
    # after "approve all" the next ordinary call runs at once, a destructive one still asks
    assert sv.gate_tool(sid, "ask", True, "c2", "execute_command", {"command": "df -h"}, "", lambda *a: None, threading.Event()) == ""
    t, events, out, _ = _gate(sv, sid, "ask", True, "execute_command", {"command": "reboot"})
    for _ in range(50):
        if turn.approval:
            break
        time.sleep(0.02)
    assert events[0][1]["destructive"] is True
    c.post(f"/api/chats/{sid}/approval", json={"id": "call1", "decision": "deny"})
    t.join(2)
    assert out["r"].startswith("NOT RUN: the user DENIED")


def test_stop_while_waiting(sv):
    sid = "aaaaaaaa-0000-0000-0000-000000000003"
    sv.S.turns[sid] = turn = sv.Turn("", threading.Event())
    t, events, out, cancel = _gate(sv, sid, "auto", True, "vm_delete", {"vmid": 9})
    for _ in range(50):
        if turn.approval:
            break
        time.sleep(0.02)
    cancel.set()
    t.join(2)
    assert out["r"] == "cancel" and turn.approval is None


def test_no_running_request(sv):
    c = TestClient(sv.app)
    assert c.post("/api/chats/aaaaaaaa-0000-0000-0000-00000000000f/approval", json={"id": "x", "decision": "approve"}).status_code == 404


def test_prefs(sv):
    c = TestClient(sv.app)
    assert c.get("/api/prefs").json()["prefs"] == {"mode": "auto", "confirm_destructive": True, "notify": True}
    r = c.put("/api/prefs", json={"mode": "plan", "notify": False})
    assert r.status_code == 200 and r.json()["prefs"]["mode"] == "plan" and r.json()["prefs"]["notify"] is False
    assert c.put("/api/prefs", json={"mode": "yolo"}).status_code == 400
    assert c.put("/api/prefs", json={"notify": "yes"}).status_code == 400
    assert c.put("/api/prefs", json={"colour": "red"}).status_code == 400
    assert c.get("/api/prefs").json()["prefs"]["mode"] == "plan"
    c.put("/api/prefs", json={"mode": "auto", "notify": True})


def test_chat_rejects_an_unknown_mode(sv):
    sv.S.available = ["linux"]
    c = TestClient(sv.app)
    r = c.post("/api/chat", json={"message": "hi", "session": "aaaaaaaa-0000-0000-0000-000000000004", "mode": "yolo"})
    assert r.status_code == 400 and "unknown mode" in r.json()["error"]


# ── end to end through /api/chat, with a fake model and fake tools ──
import types  # noqa: E402


def _llm(replies):
    it = iter(replies)
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=lambda **k: next(it))))


def _tool(command):
    fn = types.SimpleNamespace(name="execute_command", arguments='{"server_id": 1, "command": "%s", "purpose": "p"}' % command)
    msg = types.SimpleNamespace(content="", tool_calls=[types.SimpleNamespace(id="c1", function=fn)])
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)


def _answer(text):
    msg = types.SimpleNamespace(content=text, tool_calls=None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)


@pytest.fixture()
def chat(sv, agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["linux"])
    ran = []
    monkeypatch.setattr(sv.S.registry, "call", lambda name, args: ran.append(args.get("command")) or "result")

    def start(sid, mode, command):
        sv.S.llm, sv.S.model, sv.S.available = _llm([_tool(command), _answer("finished")]), "m", ["linux"]
        out = {}
        c = TestClient(sv.app)
        t = threading.Thread(target=lambda: out.setdefault("r", c.post("/api/chat", json={"message": "go", "session": sid, "mode": mode})))
        t.start()
        return c, t, out
    return start, ran


def _wait_approval(sv, sid):
    for _ in range(200):
        turn = sv.S.turns.get(sid)
        if turn and turn.approval:
            return turn.approval
        time.sleep(0.02)
    raise AssertionError("no approval requested")


def test_ask_mode_end_to_end(sv, chat):
    start, ran = chat
    sid = "cccccccc-0000-0000-0000-000000000001"
    c, t, out = start(sid, "ask", "uptime")
    a = _wait_approval(sv, sid)
    assert ran == []                                          # nothing runs before the user decides
    assert c.post(f"/api/chats/{sid}/approval", json={"id": a["id"], "decision": "approve"}).status_code == 200
    t.join(10)
    body = out["r"].text
    assert ran == ["uptime"] and "approval_result" in body and "finished" in body


def test_plan_mode_end_to_end(sv, chat):
    start, ran = chat
    c, t, out = start("cccccccc-0000-0000-0000-000000000002", "plan", "dnf install -y maven")
    t.join(10)
    assert ran == [] and "NOT RUN: PLAN mode" in out["r"].text and "finished" in out["r"].text


def test_auto_mode_confirms_destructive_end_to_end(sv, chat):
    start, ran = chat
    sid = "cccccccc-0000-0000-0000-000000000003"
    c, t, out = start(sid, "auto", "rm -rf /srv/old")
    a = _wait_approval(sv, sid)
    c.post(f"/api/chats/{sid}/approval", json={"id": a["id"], "decision": "deny"})
    t.join(10)
    assert ran == [] and "DENIED" in out["r"].text
    c.put("/api/prefs", json={"confirm_destructive": False})   # turned off: runs at once
    c, t, out = start("cccccccc-0000-0000-0000-000000000004", "auto", "rm -rf /srv/old")
    t.join(10)
    assert ran == ["rm -rf /srv/old"]
    c.put("/api/prefs", json={"confirm_destructive": True})

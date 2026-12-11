"""Incident / change report of a chat (1.13)."""
import types

from fastapi.testclient import TestClient

import reports

HISTORY = [{"role": "user", "content": "nginx su web-01 non risponde"},
           {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function", "function": {
               "name": "execute_command", "arguments": '{"server_id": 1, "command": "systemctl restart nginx"}'}}]},
           {"role": "tool", "tool_call_id": "a", "content": "ok"},
           {"role": "assistant", "content": "Riavviato, ora risponde."}]


def test_messages_keep_the_start_and_the_end_of_a_long_chat():
    long = HISTORY[:1] + [{"role": "assistant", "content": f"step {i} " + "z" * 500} for i in range(200)] + HISTORY[-1:]
    m = reports.messages(long, ["10:00 [web-01] CHANGE ok: systemctl restart nginx"], budget=6000)
    body = m[1]["content"]
    assert m[0]["role"] == "system" and "nginx su web-01" in body and "Riavviato" in body and "left out" in body
    assert "TIMELINE" in body and "systemctl restart nginx" in body


def test_timeline_from_the_audit(sv, monkeypatch):
    monkeypatch.setenv("UXMCP_SERVER_1_HOST", "10.0.0.9")
    monkeypatch.setenv("UXMCP_SERVER_1_LABEL", "web-01")
    sv.store.STORE.audit("tool", "execute_command", chat="c9", detail={"purpose": "restart", "args": {
        "server_id": 1, "command": "systemctl restart nginx"}})
    sv.store.STORE.audit("tool", "execute_command", chat="other", detail={"args": {"server_id": 1, "command": "uptime"}})
    lines = reports.timeline(sv.store.STORE, "c9")
    assert len(lines) == 1 and "[web-01] CHANGE ok: systemctl restart nginx" in lines[0] and "restart" in lines[0]


def test_report_endpoint(sv, monkeypatch):
    sid = "11111111-2222-3333-4444-555555555555"
    sv.S.sessions[sid] = HISTORY
    sv.S.events[sid] = [["user", {"text": HISTORY[0]["content"]}]]
    sv.save_chat(sid)
    seen = {}

    def create(**kw):
        seen.update(kw)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(
            content="```markdown\n# Nginx down\n**Summary**: restarted\n```"))])
    monkeypatch.setattr(sv.S, "llm", types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=create))))
    c = TestClient(sv.app)
    r = c.post(f"/api/chats/{sid}/report")
    assert r.status_code == 200 and r.json()["markdown"] == "# Nginx down\n**Summary**: restarted"   # fence removed
    assert "nginx su web-01" in seen["messages"][1]["content"]
    assert c.post("/api/chats/99999999-2222-3333-4444-555555555555/report").status_code == 404
    assert c.post("/api/chats/bad id/report").status_code in (400, 404)

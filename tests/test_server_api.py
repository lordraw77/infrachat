import threading
import time
import types

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(sv):
    return TestClient(sv.app)


# ── origin guard (reverse proxy) ─────────────────────────────────────────────
def post(client, origin, host, **extra):
    return client.post("/api/stop", headers={"origin": origin, "host": host, **extra}).status_code


def test_origin_must_match_host_by_default(client):
    assert post(client, "http://10.0.0.1:8765", "10.0.0.1:8765") == 200
    assert post(client, "https://chat.lan", "10.0.0.1:8765") == 403


def test_allowed_origins_setting(client):
    r = client.put("/api/config/settings", json={"allowed_origins": "https://Chat.LAN/, http://other.lan:8080"})
    assert r.status_code == 200 and r.json()["settings"]["allowed_origins"] == "http://other.lan:8080, https://chat.lan"
    assert post(client, "https://chat.lan", "10.0.0.1:8765") == 200
    assert post(client, "http://other.lan:8080", "x") == 200
    assert post(client, "https://evil.example", "10.0.0.1:8765") == 403


def test_x_forwarded_host_is_not_trusted(client):
    assert post(client, "https://evil.example", "a", **{"x-forwarded-host": "evil.example"}) == 403


@pytest.mark.parametrize("bad", ["https://a.lan/path", "ftp://a.lan", "https://u@a.lan", "javascript:alert(1)"])
def test_invalid_origins_are_rejected(client, bad):
    assert client.put("/api/config/settings", json={"allowed_origins": bad}).status_code == 400


# ── settings ─────────────────────────────────────────────────────────────────
def test_max_tool_rounds_setting(client, agent):
    assert client.put("/api/config/settings", json={"max_tool_rounds": "35"}).json()["settings"]["max_tool_rounds"] == 35
    assert agent.max_tool_rounds() == 35
    for bad in ("0", "abc", "500", ""):
        assert client.put("/api/config/settings", json={"max_tool_rounds": bad}).status_code == 400


def test_streaming_setting(client, sv):
    assert sv.streaming_enabled() is True
    assert client.put("/api/config/settings", json={"streaming": False}).json()["settings"]["streaming"] is False
    assert sv.streaming_enabled() is False


def test_log_level_setting(client, sv):
    assert client.get("/api/config").json()["settings"]["log_level"] == "info"
    assert client.put("/api/config/settings", json={"log_level": "debug"}).json()["settings"]["log_level"] == "debug"
    assert sv.llmlog.debug() is True
    assert client.put("/api/config/settings", json={"log_level": "loud"}).status_code == 400
    assert client.put("/api/config/settings", json={"log_level": "info"}).json()["settings"]["log_level"] == "info"
    assert "INFRACHAT_LOG_LEVEL" not in sv.cfg.ENV_PATH.read_text()   # the default is not written


def test_api_requests_logged_at_debug(client, sv, monkeypatch, capsys):
    client.get("/api/status")
    assert "http: GET /api/status" not in capsys.readouterr().out
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", "debug")
    client.get("/api/status?q=private-search")
    out = capsys.readouterr().out
    assert "http: GET /api/status → 200 in" in out and "private-search" not in out


def test_status_reports_the_version(client, sv):
    assert client.get("/api/status").json()["version"] == sv.VERSION != ""


def test_chat_without_any_mcp_is_a_clear_503(client):
    r = client.post("/api/chat", json={"message": "hello", "session": "x"})
    assert r.status_code == 503 and "No MCP" in r.json()["error"]


# ── agent loop ───────────────────────────────────────────────────────────────
def fake_llm(create):
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def tool_call_response():
    fn = types.SimpleNamespace(name="list_vms", arguments="{}")
    msg = types.SimpleNamespace(content="", tool_calls=[types.SimpleNamespace(id="c1", function=fn)])
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)


@pytest.fixture()
def turn(sv, agent, monkeypatch):
    """Run one agent turn with a fake LLM and fake tools; returns the list of emitted event names."""
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["proxmox"])

    def run(create, tool=lambda name, args: "ok", cancel_after=None):
        sv.S.llm, sv.S.model, sv.S.available = fake_llm(create), "m", ["proxmox"]
        monkeypatch.setattr(sv.S.registry, "call", tool)
        events = []
        if cancel_after is not None:
            threading.Timer(cancel_after, sv.S.cancel.set).start()
        start = time.time()
        sv.run_turn_events("s", "hi", lambda e, d: events.append(e))
        return events, time.time() - start

    return run


def test_tool_call_rounds_are_limited(turn, monkeypatch):
    monkeypatch.setenv("INFRACHAT_MAX_TOOL_ROUNDS", "3")
    events, _ = turn(lambda **k: tool_call_response())
    assert events.count("tool_call") == 3 and events[-1] == "error"


def test_default_limit_is_20(turn):
    events, _ = turn(lambda **k: tool_call_response())
    assert events.count("tool_call") == 20


def test_stop_interrupts_a_slow_llm_call(turn, sv):
    events, took = turn(lambda **k: time.sleep(8), cancel_after=0.5)
    assert took < 3 and events[-1] == "stopped"
    assert sv.S.sessions["s"] == [{"role": "user", "content": "hi"}]


def test_stop_interrupts_a_slow_tool_call(turn):
    events, took = turn(lambda **k: tool_call_response(), tool=lambda n, a: time.sleep(8) or "ok", cancel_after=0.5)
    assert took < 3 and events[-2:] == ["tool_result", "stopped"]


def test_provider_timeout_setting(client, agent, sv):
    assert agent.llm_timeout() == 600
    assert client.get("/api/config").json()["settings"]["llm_timeout"] == 600
    r = client.put("/api/config/settings", json={"llm_timeout": "900"})
    assert r.json()["settings"]["llm_timeout"] == 900 and agent.llm_timeout() == 900
    assert client.put("/api/config/settings", json={"llm_timeout": "5"}).status_code == 400
    assert client.put("/api/config/settings", json={"llm_timeout": "abc"}).status_code == 400
    assert client.put("/api/config/settings", json={"llm_timeout": ""}).json()["settings"]["llm_timeout"] == 600


def test_timeout_reaches_the_model_calls(sv, agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setenv("INFRACHAT_LLM_TIMEOUT", "123")
    seen = []

    def create(**kw):
        seen.append(kw.get("timeout"))
        msg = types.SimpleNamespace(content="hi", tool_calls=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)

    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["proxmox"])
    sv.S.llm, sv.S.model, sv.S.available = fake_llm(create), "m", ["proxmox"]
    sv.run_turn_events("t", "hello", lambda e, d: None)
    assert seen == [123.0]


def test_chat_history_search(client, sv):
    sv.S.events["aaaa1111"] = [("user", {"text": "Which VMs are stopped?"}), ("answer", {"text": "Only vm-104 is stopped on pve2."})]
    sv.S.events["bbbb2222"] = [("user", {"text": "Check disk usage"}), ("answer", {"text": "All fine."})]
    sv.save_chat("aaaa1111")
    sv.save_chat("bbbb2222")
    ids = lambda q: {c["id"] for c in client.get("/api/chats", params={"q": q}).json()}
    assert ids("") >= {"aaaa1111", "bbbb2222"}
    assert ids("DISK") == {"bbbb2222"}                 # title, case-insensitive
    hits = client.get("/api/chats", params={"q": "pve2"}).json()   # only in an answer
    assert [c["id"] for c in hits] == ["aaaa1111"] and "pve2" in hits[0]["snippet"]
    assert ids("nothing like this") == set()

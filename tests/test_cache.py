import json
import types

import pytest
from fastapi.testclient import TestClient

@pytest.fixture()
def client(sv):
    return TestClient(sv.app)


AVAILABLE = ["proxmox", "linux"]


def counting_llm(answer='{"domains": ["linux"]}'):
    calls = []

    def create(**kw):
        calls.append(kw)
        msg = types.SimpleNamespace(content=answer)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
    llm = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    return llm, calls


def test_heuristic_decides_without_a_model_call(agent):
    llm, calls = counting_llm()
    assert agent.route_request(llm, "m", "list all VMs", AVAILABLE) == ["proxmox"]
    assert calls == []


def test_flag_off_always_asks_the_model(agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_ROUTER_HEURISTIC", "0")
    llm, calls = counting_llm('{"domains": ["linux"]}')
    assert agent.route_request(llm, "m", "list all VMs", AVAILABLE) == ["linux"]  # the model wins
    assert len(calls) == 1


def test_model_decision_is_cached(agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_ROUTER_HEURISTIC", "0")
    llm, calls = counting_llm()
    assert agent.route_request(llm, "m", "what is going on", AVAILABLE) == ["linux"]
    assert agent.route_request(llm, "m", "what is going on", AVAILABLE) == ["linux"]
    assert len(calls) == 1
    agent.route_request(llm, "m", "something else entirely", AVAILABLE)
    assert len(calls) == 2


def test_cache_can_be_disabled(agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_ROUTER_HEURISTIC", "0")
    monkeypatch.setenv("INFRACHAT_CACHE", "0")
    llm, calls = counting_llm()
    agent.route_request(llm, "m", "what is going on", AVAILABLE)
    agent.route_request(llm, "m", "what is going on", AVAILABLE)
    assert len(calls) == 2


def test_failed_model_answers_are_not_cached(agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_ROUTER_HEURISTIC", "0")
    llm, calls = counting_llm("not json")
    agent.route_request(llm, "m", "what is going on", AVAILABLE)
    agent.route_request(llm, "m", "what is going on", AVAILABLE)
    assert len(calls) == 2


def test_memory_entries_expire(sv, monkeypatch):
    c = sv.cache.CACHE
    c.set("k", "v", ttl=1)
    assert c.get("k") == "v"
    real = sv.cache.time.monotonic
    monkeypatch.setattr(sv.cache.time, "monotonic", lambda: real() + 5)
    assert c.get("k") is None


def test_unreachable_redis_falls_back_to_memory(sv, monkeypatch):
    monkeypatch.setenv("INFRACHAT_REDIS_URL", "redis://127.0.0.1:1/0")
    c = sv.cache.CACHE
    c.set("k", "v")          # must not raise
    assert c.get("k") == "v"
    assert c.stats()["error"]
    assert c.stats()["backend"] == "memory"


def test_settings_roundtrip(client, sv):
    r = client.put("/api/config/settings", json={"router_heuristic": False, "cache_enabled": False,
                                                 "cache_ttl": "120"})
    s = r.json()["settings"]
    assert s["router_heuristic"] is False and s["cache"]["enabled"] is False and s["cache"]["ttl"] == 120
    assert client.put("/api/config/settings", json={"cache_ttl": "abc"}).status_code == 400
    assert client.put("/api/config/settings", json={"redis_url": "http://x"}).status_code == 400


def test_redis_password_is_masked_and_kept(client, sv):
    url = "redis://:s3cret@cache:6379/0"
    s = client.put("/api/config/settings", json={"redis_url": url}).json()["settings"]
    assert "s3cret" not in json.dumps(s) and s["cache"]["redis_url"].startswith("redis://:")
    client.put("/api/config/settings", json={"redis_url": s["cache"]["redis_url"]})  # masked value sent back
    assert sv.os.environ["INFRACHAT_REDIS_URL"] == url


def test_clear_cache(client, sv):
    sv.cache.CACHE.set("k", "v")
    r = client.post("/api/config/cache/clear")
    assert r.status_code == 200 and sv.cache.CACHE.get("k") is None

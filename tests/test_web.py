"""Internet tools for the model: web_search (SearXNG), web_fetch, software_versions (endoflife.date) (1.14)."""
import json
import types

import httpx
import pytest
from fastapi.testclient import TestClient

import web


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("INFRACHAT_WEB_SEARCH", "1")
    monkeypatch.setenv("INFRACHAT_SOFTWARE_VERSIONS", "1")
    web._CACHE.clear()
    yield
    web._CACHE.clear()


def _client_with(handler, monkeypatch):
    real = httpx.Client
    monkeypatch.setattr(web.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("INFRACHAT_WEB_SEARCH", raising=False)
    monkeypatch.delenv("INFRACHAT_SOFTWARE_VERSIONS", raising=False)
    assert web.tools() == []
    assert "turned off" in json.loads(web.call_tool("web_search", {"query": "x"}))["error"]


def test_search_reads_searxng_json(on, monkeypatch):
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"results": [
            {"title": "Release Notes - PostgreSQL", "url": "https://www.postgresql.org/docs/release/", "content": "All the  notes",
             "engine": "duckduckgo"},
            {"title": "dup", "url": "https://www.postgresql.org/docs/release/"},
            {"title": "bad", "url": "javascript:alert(1)"}]})
    _client_with(handler, monkeypatch)
    res = web.search("postgresql   latest", 5, "month")
    assert [r["url"] for r in res] == ["https://www.postgresql.org/docs/release/"] and res[0]["snippet"] == "All the notes"
    assert "format=json" in seen["url"] and "time_range=month" in seen["url"] and seen["url"].startswith(web.DEFAULT_SEARXNG)


def test_search_errors_are_explained(on, monkeypatch):
    _client_with(lambda req: httpx.Response(403), monkeypatch)
    assert "search.formats" in json.loads(web.call_tool("web_search", {"query": "x"}))["error"]
    assert "empty" in json.loads(web.call_tool("web_search", {"query": "  "}))["error"]


@pytest.mark.parametrize("url", ["http://localhost/", "http://127.0.0.1:8765/", "http://10.0.0.5/", "http://192.168.1.1/",
                                 "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://printer.lan/",
                                 "http://nas.local/", "ftp://example.com/", "file:///etc/passwd"])
def test_fetch_refuses_the_local_network(on, url):
    assert "error" in json.loads(web.call_tool("web_fetch", {"url": url}))


def test_fetch_refuses_a_redirect_to_the_local_network(on, monkeypatch):
    monkeypatch.setattr(web, "_public_host", lambda h: (_ for _ in ()).throw(web.WebError("local")) if h == "10.0.0.1" else None)
    _client_with(lambda req: httpx.Response(302, headers={"location": "http://10.0.0.1/admin"}), monkeypatch)
    assert json.loads(web.call_tool("web_fetch", {"url": "https://example.com/"}))["error"] == "local"


def test_html_to_text():
    title, text = web.html_to_text("<html><head><title>Docs</title><script>evil()</script></head><body><nav>menu</nav>"
                                   "<h2>Upgrade</h2><p>Run   this:</p><pre>pg_upgrade -b old\n  -B new</pre>"
                                   "<ul><li>one</li><li>two</li></ul><footer>(c)</footer></body></html>")
    assert title == "Docs" and "## Upgrade" in text and "pg_upgrade -b old\n  -B new" in text and "- one" in text
    assert "evil" not in text and "menu" not in text and "(c)" not in text


def test_fetch_pages_through_long_text(on, monkeypatch):
    body = ("<html><title>T</title><body><p>" + "x" * 30000 + "</p></body></html>").encode()
    monkeypatch.setattr(web, "_download", lambda url: ("https://e.com/final", "text/html", body))
    a = json.loads(web.call_tool("web_fetch", {"url": "https://e.com/"}))
    assert a["title"] == "T" and len(a["text"]) == web.PAGE_CHARS and a["next_start"] == web.PAGE_CHARS
    b = json.loads(web.call_tool("web_fetch", {"url": "https://e.com/", "start": a["next_start"]}))
    assert b["start"] == web.PAGE_CHARS and b["total_chars"] == a["total_chars"]


def test_versions(on, monkeypatch):
    data = {"https://endoflife.date/api/postgresql.json": [
                {"cycle": "19", "latest": "19.0", "latestReleaseDate": "2026-11-16", "releaseDate": "2026-11-19", "eol": "2031-11-19"},
                {"cycle": "13", "latest": "13.22", "releaseDate": "2020-09-24", "eol": "2025-11-13"}],
            "https://endoflife.date/api/all.json": ["postgresql", "mysql", "proxmox-ve"]}
    monkeypatch.setattr(web, "_get_json", lambda url: data.get(url))
    v = json.loads(web.call_tool("software_versions", {"product": "Postgres"}))
    assert v["product"] == "postgresql" and v["latest"] == "19.0" and v["supported_cycles"] == ["19"]
    assert v["cycles"][1]["eol"] == "ended 2025-11-13" and v["cycles"][0]["eol"] == "until 2031-11-19"
    err = json.loads(web.call_tool("software_versions", {"product": "postgre"}))["error"]
    assert "did you mean: postgresql" in err


def test_server_gives_the_tools_only_when_on(sv, agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: [])
    seen = {}

    def create(**kw):
        seen.setdefault("tools", [t["function"]["name"] for t in kw.get("tools") or []])
        seen.setdefault("prompt", kw["messages"][0]["content"])
        if len(seen.setdefault("n", [])) == 0:
            seen["n"].append(1)
            fn = types.SimpleNamespace(name="software_versions", arguments='{"product": "postgresql", "purpose": "check"}')
            msg = types.SimpleNamespace(content="", tool_calls=[types.SimpleNamespace(id="w1", function=fn)])
        else:
            msg = types.SimpleNamespace(content="PostgreSQL 19.0", tool_calls=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)

    sv.S.llm, sv.S.model, sv.S.available = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))), "m", ["linux"]
    monkeypatch.setenv("INFRACHAT_SOFTWARE_VERSIONS", "1")
    monkeypatch.setenv("INFRACHAT_WEB_SEARCH", "0")   # explicit: the local .env may turn it on
    monkeypatch.setattr(web, "versions", lambda p: {"product": p, "latest": "19.0"})
    events = []
    sv.run_turn_events("s-web", "ultima versione di postgresql?", lambda e, d: events.append((e, d)), mode="plan")
    assert seen["tools"] == ["software_versions"] and "## Internet" in seen["prompt"]
    result = next(d for e, d in events if e == "tool_result")
    assert json.loads(result["result"])["latest"] == "19.0" and not result.get("blocked")   # plan mode: allowed


def test_settings_and_test_endpoint(sv, monkeypatch):
    c = TestClient(sv.app)
    r = c.put("/api/config/settings", json={"web_search": True, "software_versions": True, "searxng_url": "http://search.lan:8080/"})
    w = r.json()["settings"]["web"]
    assert w == {"search": True, "versions": True, "searxng_url": "http://search.lan:8080", "searxng_default": web.DEFAULT_SEARXNG,
                 "proxy": "", "ca_bundle": ""}
    assert c.put("/api/config/settings", json={"searxng_url": "gopher://x"}).status_code == 400
    monkeypatch.setattr(web, "search", lambda *a, **k: [{"url": "https://www.postgresql.org/"}])
    monkeypatch.setattr(web, "versions", lambda p: {"latest": "19.0"})
    t = c.post("/api/web/test").json()
    assert t["search"]["ok"] and t["versions"] == {"ok": True, "latest": "19.0", "via": "direct"}
    c.put("/api/config/settings", json={"web_search": False, "software_versions": False, "searxng_url": ""})


def test_dedicated_proxy_and_ca(on, monkeypatch, tmp_path):
    made = {}
    real = httpx.Client

    def spy(**kw):
        made.update(kw)
        return real(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[{"cycle": "19", "latest": "19.0", "eol": False}])), **{k: v for k, v in kw.items() if k not in ("proxy",)})
    monkeypatch.setattr(web.httpx, "Client", spy)
    monkeypatch.setenv("INFRACHAT_WEB_PROXY", "http://proxy.corp:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://other:3128")
    assert web.versions("postgresql")["latest"] == "19.0"
    assert made["proxy"] == "http://proxy.corp:8080" and made["trust_env"] is False   # the environment proxy is ignored
    monkeypatch.setenv("INFRACHAT_WEB_CA_BUNDLE", str(tmp_path / "missing.pem"))
    web._CACHE.clear()
    assert "cannot load the CA bundle" in json.loads(web.call_tool("software_versions", {"product": "postgresql"}))["error"]
    monkeypatch.delenv("INFRACHAT_WEB_PROXY")
    monkeypatch.delenv("INFRACHAT_WEB_CA_BUNDLE")
    web._CACHE.clear()
    web.versions("postgresql")
    assert made["proxy"] is None and made["trust_env"] is True                         # default: like any program


def test_proxy_settings_are_validated(sv, tmp_path):
    c = TestClient(sv.app)
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    w = c.put("/api/config/settings", json={"web_proxy": "http://proxy.corp:8080", "web_ca_bundle": str(ca)}).json()["settings"]["web"]
    assert w["proxy"] == "http://proxy.corp:8080" and w["ca_bundle"] == str(ca)
    assert c.put("/api/config/settings", json={"web_proxy": "proxy:8080"}).status_code == 400
    assert c.put("/api/config/settings", json={"web_ca_bundle": "/nope/ca.pem"}).status_code == 400
    c.put("/api/config/settings", json={"web_proxy": "", "web_ca_bundle": ""})


def test_no_results_because_the_engines_did_not_answer(sv, on, monkeypatch):
    _client_with(lambda req: httpx.Response(200, json={"results": [], "unresponsive_engines": [
        ["duckduckgo", "timeout"], ["google", "HTTP error"]]}), monkeypatch)
    r = json.loads(web.call_tool("web_search", {"query": "postgresql"}))
    assert "duckduckgo: timeout" in r["note"]
    monkeypatch.setattr(web, "versions", lambda p: {"latest": "19.0"})
    t = TestClient(sv.app).post("/api/web/test").json()["search"]
    assert t["ok"] is False and "outgoing.proxies" in t["error"] and t["unresponsive"][0] == ["duckduckgo", "timeout"]

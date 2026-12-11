import json
import types

import pytest
from fastapi.testclient import TestClient

NS = types.SimpleNamespace
CERT = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQk3x\n-----END CERTIFICATE-----\n"
STEPS = "1. Write `/etc/apt/apt.conf.d/95proxy`:\n```\nAcquire::http::Proxy \"{{proxy_url}}\";\n```\n2. `apt-get update`"


@pytest.fixture()
def mem(sv):
    return sv.memory.MEMORY


def answer(content="", tool_calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls))], usage=None)


def llm(create):
    return NS(chat=NS(completions=NS(create=create)))


# ── recipes ──────────────────────────────────────────────────────────────────
def test_recipe_versions(mem):
    a = mem.save_recipe("Configure apt proxy (Debian)", STEPS, goal="apt through the proxy",
                        params=["proxy_url: http://host:port"], source="chat")
    assert a["action"] == "added"
    assert mem.save_recipe("configure APT proxy (debian)", STEPS, source="chat")["action"] == "unchanged"   # same name
    b = mem.save_recipe("Configure apt proxy (Debian)", STEPS + "\n3. `apt-get install -y curl`", source="chat")
    r = mem.recipe(a["id"], "")
    assert b == {"id": a["id"], "action": "updated"} and r["version"] == 2 and r["previous"] == STEPS
    assert r["params"] == [{"name": "proxy_url", "description": "http://host:port", "example": ""}]
    # the extractor never replaces what a person or the chat wrote
    assert mem.save_recipe("Configure apt proxy (Debian)", "1. other", source="extract")["action"] == "skipped"
    assert mem.save_recipe("x", "1. login with password=hunter22")["action"] == "skipped"   # secrets


def test_recipe_relevance_and_use(mem):
    for i in range(10):
        mem.save_recipe(f"Install agent {i}", "1. step", goal=f"monitoring agent {i}")
    p = mem.save_recipe("Configure system proxy", STEPS, goal="HTTP proxy for apt, docker and the shell", tags="proxy")
    got = mem.relevant_recipes("", "configura il proxy su docker3")
    assert [r["id"] for r in got] == [p["id"]]       # Italian request, English recipe
    assert mem.recipe(p["id"], "", used=True)["uses"] == 1
    # unrelated recipes are not listed even when there are few, and the newest message comes first
    assert mem.relevant_recipes("", "controlli sul server vmpydev05 se c'è installato maven") == []
    mem.save_recipe("Installa e configura chrony", "1. dnf install chrony")
    assert mem.relevant_recipes("", "controlli se c'è installato maven") == []   # "installato" alone is no match
    assert [r["id"] for r in mem.relevant_recipes("", "monitoring agent ... e il proxy?",
                                                  latest="e il proxy?")] == [p["id"]]
    private = mem.save_recipe("Mine", "1. a", private_to="alice")
    assert mem.recipe(private["id"], "bob") is None and mem.recipe(private["id"], "alice")


# ── documents ────────────────────────────────────────────────────────────────
def test_documents(mem):
    a = mem.save_document("corp-proxy-ca.crt", CERT, entity="corp-proxy", description="Root CA of the proxy")
    d = mem.document(a["id"], "")
    assert a["action"] == "added" and d["kind"] == "certificate" and d["entity"] == "corp-proxy" and d["content"] == CERT
    assert mem.save_document("k.pem", "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----")["action"] == "skipped"
    assert mem.save_document("k", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc")["action"] == "skipped"
    assert mem.save_document("app.env", "DB_PASSWORD=supersecret\n")["action"] == "skipped"
    assert mem.save_document("big", "x" * (300 * 1024))["action"] == "skipped"
    eid = mem.document(a["id"], "")["entity_id"]
    assert [x["name"] for x in mem.relevant_documents("", "trust the proxy CA", {eid})] == ["corp-proxy-ca.crt"]
    assert mem.find_document("", "CORP-proxy-ca.crt")["id"] == a["id"]


# ── chat ─────────────────────────────────────────────────────────────────────
def test_chat_lists_recipes_and_fetches_one(sv, agent, mem, monkeypatch):
    monkeypatch.setenv("INFRACHAT_MEMORY", "1")
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["linux"])
    rid = mem.save_recipe("Configure system proxy", STEPS, goal="proxy for apt", params=["proxy_url"])["id"]
    mem.save_document("corp-proxy-ca.crt", CERT, description="CA of the proxy")
    seen = []

    def create(**kw):
        seen.append(kw)
        if len(seen) == 1:
            fn = NS(name="recipe_find", arguments=json.dumps({"purpose": "Use the proxy recipe", "id": rid}))
            return answer("", [NS(id="r1", function=fn)])
        if len(seen) == 2:
            args = {"purpose": "Save the improved recipe", "name": "Configure system proxy", "goal": "proxy for apt",
                    "steps": STEPS + "\n3. restart docker"}
            return answer("", [NS(id="r2", function=NS(name="recipe_save", arguments=json.dumps(args)))])
        return answer("Done.")

    sv.S.llm, sv.S.model, sv.S.available = llm(create), "m", ["linux"]
    events = []
    sv.run_turn_events("s", "configura il proxy su docker3", lambda e, d: events.append((e, d)))
    system = seen[0]["messages"][0]["content"]
    assert f"[R#{rid}] Configure system proxy" in system and "corp-proxy-ca.crt (certificate" in system
    assert {"recipe_find", "recipe_save", "document_get", "document_save"} <= {t["function"]["name"] for t in seen[0]["tools"]}
    shown = next(d for e, d in events if e == "memory")
    assert shown["recipes"][0]["name"] == "Configure system proxy" and shown["documents"][0]["name"] == "corp-proxy-ca.crt"
    got = json.loads([d for e, d in events if e == "tool_result"][0]["result"])
    assert "Acquire::http::Proxy" in got["steps"]
    r = mem.recipe(rid, "")
    assert r["version"] == 2 and "restart docker" in r["steps"] and r["uses"] == 1


def test_learner_extracts_recipes(sv, mem):
    out = {"facts": [{"subject": "docker3", "attribute": "http_proxy", "value": "http://proxy.lan:3128"}],
           "recipes": [{"name": "Configure apt proxy", "goal": "apt via proxy", "steps": ["write the file", "apt update"],
                        "params": [{"name": "proxy_url"}], "tags": "proxy"}]}
    chat = {"history": [{"role": "user", "content": "set the proxy"}], "owner": ""}
    learner = sv.memory.Learner(mem, lambda: (llm(lambda **k: answer(json.dumps(out))), "m"), {"c": chat}.get,
                                log=lambda m: None)
    assert learner.process("c") == 1
    r = mem.recipes("", "apt")[0]
    assert r["source"] == "extract" and r["steps"] == "1. write the file\n2. apt update"


# ── API ──────────────────────────────────────────────────────────────────────
def test_recipe_and_document_api(sv, mem):
    c = TestClient(sv.app)
    r = c.post("/api/memory/recipes", json={"name": "Trust proxy CA", "goal": "trust it", "steps": "1. copy\n2. update",
                                            "params": "ca_doc: document name"})
    assert r.status_code == 200 and r.json()["recipe"]["params"][0]["name"] == "ca_doc"
    rid = r.json()["id"]
    assert c.post("/api/memory/recipes", json={"name": "x"}).status_code == 400
    r = c.put(f"/api/memory/recipes/{rid}", json={"steps": "1. copy\n2. update-ca-certificates", "private": True})
    assert r.json()["recipe"]["private"] is True and r.json()["recipe"]["version"] == 2
    assert c.get("/api/memory/recipes?q=trust").json()["recipes"][0]["id"] == rid

    r = c.post("/api/memory/documents", json={"name": "ca.crt", "content": CERT, "entity": "proxy", "description": "CA"})
    did = r.json()["id"]
    assert r.status_code == 200 and "content" not in r.json()["document"]
    assert c.get(f"/api/memory/documents/{did}").json()["document"]["content"] == CERT
    dl = c.get(f"/api/memory/documents/{did}?download=1")
    assert dl.text == CERT and "attachment" in dl.headers["content-disposition"]
    assert c.post("/api/memory/documents", json={"name": "k", "content": "-----BEGIN RSA PRIVATE KEY-----\nx"}).status_code == 400
    assert c.put(f"/api/memory/documents/{did}", json={"content": CERT + "\n# v2"}).status_code == 200

    data = c.get("/api/memory/export").json()
    assert data["recipes"][0]["name"] == "Trust proxy CA" and data["documents"][0]["content"].endswith("# v2")
    mem.reset()
    r = c.post("/api/memory/import", content=json.dumps(data)).json()
    assert r["recipes"] == 1 and r["documents"] == 1
    assert c.get("/api/memory/status").json()["recipes"] == 1

    rid = c.get("/api/memory/recipes").json()["recipes"][0]["id"]
    did = c.get("/api/memory/documents").json()["documents"][0]["id"]
    assert c.delete(f"/api/memory/recipes/{rid}").status_code == 200
    assert c.delete(f"/api/memory/documents/{did}").status_code == 200
    audit = {a["action"] for a in sv.store.STORE.audit_query({"category": "memory"})["items"]}
    assert {"recipe.add", "recipe.edit", "recipe.delete", "document.add", "document.delete"} <= audit


# ── re-reading the history ───────────────────────────────────────────────────
def test_old_scans_are_read_again(sv, mem, tmp_path):
    import sqlite3
    old = tmp_path / "memory.db"   # a memory.db of 1.10: no version column
    c = sqlite3.connect(old)
    c.executescript("CREATE TABLE scans (chat TEXT PRIMARY KEY, msgs INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL, "
                    "facts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');"
                    "INSERT INTO scans VALUES ('c1', 7, 0, 3, '');")
    c.commit()
    c.close()
    m = sv.memory.Memory(old)
    assert m.scanned("c1") == 0            # read by an older extractor: read again from the start
    m.mark_scanned("c1", 9)
    assert m.scanned("c1") == 9


def test_certificates_are_collected_verbatim(sv):
    pem = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQk3x\nAAAA\n-----END CERTIFICATE-----"
    history = [
        {"role": "user", "content": f'trust this\n\n[Attached file "corp-ca.crt" (text, 90 bytes):]\n```crt\n{pem}\n```'},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {
            "name": "execute_command", "arguments": json.dumps({"command": "cat /etc/ssl/certs/root2.pem"})}}]},
        {"role": "tool", "tool_call_id": "t1", "content": pem.replace("AAAA", "BBBB") + "\n" + pem.replace("AAAA", "CCCC")},
        {"role": "user", "content": "and this one " + pem.replace("AAAA", "DDDD")},
    ]
    got = {name: (content, where) for name, content, where in sv.memory.certificates_in(history)}
    assert got["corp-ca.crt"] == (pem + "\n", "attached to the chat")
    assert got["root2.pem"][0].count("BEGIN CERTIFICATE") == 2 and got["root2.pem"][1] == "read from /etc/ssl/certs/root2.pem"
    assert any(n.startswith("certificate-") and w == "pasted in the chat" for n, (_, w) in got.items())


def test_learner_collects_documents(sv, mem):
    pem = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQk3x\n-----END CERTIFICATE-----"
    conf = 'Acquire::http::Proxy "http://proxy.lan:3128";'
    out = {"facts": [], "documents": [
        {"name": "95proxy", "kind": "config", "description": "apt proxy", "content": conf},
        {"name": "invented.conf", "kind": "config", "description": "x", "content": "something never said in the chat"}]}
    chat = {"history": [{"role": "user", "content": f'[Attached file "ca.crt" (text, 1 bytes):]\n```\n{pem}\n```'},
                        {"role": "assistant", "content": f"I wrote /etc/apt/apt.conf.d/95proxy:\n{conf}"}], "owner": ""}
    learner = sv.memory.Learner(mem, lambda: (llm(lambda **k: answer(json.dumps(out))), "m"), {"c": chat}.get,
                                log=lambda m: None)
    learner.process("c")
    names = sorted(d["name"] for d in mem.documents(""))
    assert names == ["95proxy", "ca.crt"]   # the invented file is refused
    assert mem.find_document("", "ca.crt")["content"] == pem + "\n" and mem.find_document("", "ca.crt")["source"] == "extract"
    # a document edited by a person is not replaced by a later extraction
    did = mem.find_document("", "95proxy")["id"]
    mem.save_document("95proxy", conf + "\n# mine", source="user", did=did, user="")
    mem.forget_scans()
    learner.process("c")
    assert mem.find_document("", "95proxy")["content"].endswith("# mine")


def test_rescan_from_the_chat(sv, mem, monkeypatch):
    calls = []
    monkeypatch.setattr(sv.memory, "RESCAN", lambda everything: calls.append(everything) or 4)
    r = json.loads(sv.memory.call_tool(mem, "memory_rescan", {"all": True}, "u", "c"))
    assert r["queued"] == 4 and calls == [True]

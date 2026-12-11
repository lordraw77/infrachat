import json
import time
import types

import pytest
from fastapi.testclient import TestClient

NS = types.SimpleNamespace


@pytest.fixture()
def mem(sv):
    return sv.memory.MEMORY


def answer(content="", tool_calls=None):
    msg = NS(content=content, tool_calls=tool_calls)
    return NS(choices=[NS(message=msg)], usage=None)


def llm(create):
    return NS(chat=NS(completions=NS(create=create)))


# ── store ────────────────────────────────────────────────────────────────────
def test_save_dedupes_and_replaces_single_valued_attributes(mem):
    a = mem.save("docker-01", "ip", "10.0.0.5", kind="host")
    assert a["action"] == "added"
    assert mem.save("Docker-01", "IP", "10.0.0.5")["action"] == "unchanged"   # same entity, case-insensitive
    r = mem.save("docker-01", "ip", "10.0.0.6")
    assert r == {"id": a["id"], "action": "updated", "previous": "10.0.0.5"}
    mem.save("docker-01", "services", "nginx", single=False)
    mem.save("docker-01", "services", "postgresql", single=False)
    [e] = mem.listing("u")
    assert e["name"] == "docker-01" and e["kind"] == "host"
    assert sorted((f["attribute"], f["value"]) for f in e["facts"]) == [
        ("ip", "10.0.0.6"), ("services", "nginx"), ("services", "postgresql")]


@pytest.mark.parametrize("value", ["password=hunter2hunter2", "ghp_8f3K2lq9ZxY7wP1mN4bV6cR0tA5sD2eF", "••••••••",
                                   "-----BEGIN OPENSSH PRIVATE KEY-----"])
def test_secrets_are_never_stored(mem, value):
    assert mem.save("db-01", "credential", value)["action"] == "skipped"
    assert mem.listing("u") == []


@pytest.mark.parametrize("value", ["/etc/nginx/sites-available/default", "10.0.0.0/24", "http://proxy.lan:3128",
                                   "3c4f9a2e-1b7d-4c1e-9f0a-2d3e4f5a6b7c", "/root/.secrets/postgres.env"])
def test_ordinary_values_are_not_mistaken_for_secrets(mem, value):
    assert mem.save("x", "a", value)["action"] == "added"


def test_private_facts_are_only_visible_to_their_owner(mem):
    shared = mem.save("pve1", "role", "hypervisor")["id"]
    mem.save("pve1", "note", "my maintenance window is friday", private_to="alice")
    assert {f["attribute"] for f in mem.listing("alice")[0]["facts"]} == {"role", "note"}
    assert {f["attribute"] for f in mem.listing("bob")[0]["facts"]} == {"role"}
    assert [f["attribute"] for f in mem.search("bob", "maintenance friday")] == []
    # bob makes the shared fact private: it disappears for alice, and the extractor does not publish it again
    mem.update_fact(shared, "bob", private=True)
    assert {f["attribute"] for f in mem.listing("alice")[0]["facts"]} == {"note"}
    assert mem.save("pve1", "role", "hypervisor")["action"] == "skipped"
    with pytest.raises(KeyError):
        mem.update_fact(shared, "alice", value="x")
    with pytest.raises(KeyError):
        mem.delete_fact(shared, "alice")


def test_user_edits_win_over_the_extractor(mem):
    fid = mem.save("infrastructure", "http_proxy", "http://old:3128")["id"]
    mem.update_fact(fid, "alice", value="http://proxy.lan:3128")
    r = mem.save("infrastructure", "http_proxy", "http://old:3128", source="extract")
    assert r["action"] == "skipped"
    assert mem.fact(fid, "x")["value"] == "http://proxy.lan:3128"
    assert mem.save("infrastructure", "http_proxy", "http://new:3128", source="chat")["action"] == "updated"


def test_relevant_facts_by_name_alias_ip_and_neighbours(mem):
    mem.save("infrastructure", "dns_servers", "10.0.0.53, 10.0.0.54")
    mem.save("docker-01", "ip", "10.0.0.5", kind="host")
    mem.save("docker-01", "dns_server", "dns-01", related="dns-01", related_kind="host")
    mem.save("dns-01", "software", "bind9")
    mem.save("web-02", "ip", "10.0.0.9")
    e = next(x for x in mem.listing("u") if x["name"] == "web-02")
    mem.update_entity(e["id"], aliases=["frontend"])

    def ents(text):
        return {f["entity"] for f in mem.relevant("u", text)}

    assert ents("hello") == {"infrastructure"}
    assert ents("check the disk of docker-01") == {"infrastructure", "docker-01", "dns-01"}
    assert ents("ping 10.0.0.5 please") == {"infrastructure", "docker-01", "dns-01"}
    assert ents("restart nginx on the frontend") == {"infrastructure", "web-02"}
    assert ents("docker-010") == {"infrastructure"}   # no partial-name matches
    from memory import prompt_section
    section = prompt_section(mem.relevant("u", "docker-01"))
    assert section.startswith("## Memory") and "dns_servers = 10.0.0.53, 10.0.0.54" in section


def test_relevant_facts_follow_the_latest_message(mem):
    mem.save("vmpyprod01", "disk", "/dev/sdb to extend", kind="vm")
    mem.save("vmpydev05", "os", "Rocky 9", kind="vm")
    chat = "estendi il disco di vmpyprod01 controlla su vmpydev05 se c'è maven"

    def ents(latest):
        return {f["entity"] for f in mem.relevant("u", chat, latest=latest)}

    assert ents("controlla su vmpydev05 se c'è maven") == {"vmpydev05"}       # the host just named wins
    assert ents("e quanta RAM ha?") == {"vmpyprod01", "vmpydev05"}             # a follow-up keeps the context
    for i in range(30):                                                       # many general facts...
        mem.save("infrastructure", f"setting_{i:02d}", f"value {i}")
    got = mem.relevant("u", "maven su vmpydev05", max_facts=5)
    assert got[0]["entity"] == "vmpydev05"                                    # ...do not push the host out


def test_graph_edges_and_entity_delete(mem):
    mem.save("vm-105", "node", "pve2", related="pve2", kind="vm", related_kind="host")
    g = mem.graph("u")
    names = {n["id"]: n["name"] for n in g["nodes"]}
    assert [(names[e["source"]], e["label"], names[e["target"]]) for e in g["edges"]] == [("vm-105", "node", "pve2")]
    # pve2 has no facts of its own but is listed, because a fact points to it
    assert {e["name"] for e in mem.listing("u")} == {"vm-105", "pve2"}
    vm = next(n for n in g["nodes"] if n["name"] == "vm-105")
    assert mem.delete_entity(vm["id"]) == 1
    assert mem.listing("u") == []


# ── extraction ───────────────────────────────────────────────────────────────
def test_parse_facts_tolerates_fences_and_prose(sv):
    p = sv.memory.parse_facts
    assert p('{"facts": [{"subject": "a"}]}') == [{"subject": "a"}]
    assert p('```json\n{"facts": []}\n```') == []
    assert p('Here you go: [{"subject": "b"}] hope it helps') == [{"subject": "b"}]
    with pytest.raises(ValueError):
        p("I could not find anything")


def chat(history, owner="alice"):
    return {"id": "c1", "owner": owner, "history": history}


def test_learner_reads_each_message_once_and_masks_secrets(sv, mem):
    prompts = []
    facts = [{"subject": "docker-01", "kind": "host", "attribute": "http_proxy", "value": "http://proxy.lan:3128",
              "statement": "docker-01 uses the proxy http://proxy.lan:3128"}]

    def create(**kw):
        prompts.append(kw["messages"][0]["content"])
        return answer(json.dumps({"facts": facts}))

    history = [{"role": "user", "content": "what proxy does docker-01 use? the db password=Sup3rS3cret!"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "1", "function": {"name": "execute_command", "arguments": '{"command": "env"}'}}]},
               {"role": "tool", "tool_call_id": "1", "content": "http_proxy=http://proxy.lan:3128"},
               {"role": "assistant", "content": "It uses http://proxy.lan:3128."}]
    store = {"c1": chat(history)}
    learner = sv.memory.Learner(mem, lambda: (llm(create), "m"), store.get, log=lambda m: None)
    assert learner.process("c1") == 1
    assert "Sup3rS3cret" not in prompts[0] and "http_proxy=http://proxy.lan:3128" in prompts[0]
    f = mem.search("x", "proxy")[0]
    assert (f["entity"], f["value"], f["source"], f["chat"], f["author"]) == (
        "docker-01", "http://proxy.lan:3128", "extract", "c1", "alice")

    assert learner.process("c1") == 0 and len(prompts) == 1   # nothing new: no model call
    history += [{"role": "user", "content": "and its OS?"}, {"role": "assistant", "content": "Debian 12."}]
    facts = [{"subject": "docker-01", "attribute": "os", "value": "Debian 12", "statement": "docker-01 runs Debian 12"}]
    assert learner.process("c1") == 1
    assert "and its OS?" in prompts[1] and "what proxy" not in prompts[1]   # only the new turn


def test_learner_records_errors_and_retries(sv, mem):
    learner = sv.memory.Learner(mem, lambda: (llm(lambda **k: answer("no json here")), "m"),
                                {"c1": chat([{"role": "user", "content": "hi"}])}.get, log=lambda m: None)
    learner.enqueue("c1")
    for _ in range(200):   # wait for the background worker
        if not learner.status()["queued"]:
            break
        time.sleep(0.02)
    st = learner.status()
    assert "JSON" in st["last_error"] and mem.stats()["errors"] == 1
    assert mem.scanned("c1") == 0   # will be read again next time


# ── chat integration ─────────────────────────────────────────────────────────
def test_turn_gets_memory_in_the_prompt_and_can_save_facts(sv, agent, mem, monkeypatch):
    monkeypatch.setenv("INFRACHAT_MEMORY", "1")
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["proxmox"])
    mem.save("pve1", "ip", "10.0.0.2", kind="host")
    seen = []

    def create(**kw):
        seen.append(kw)
        if len(seen) == 1:
            args = {"purpose": "Remember the gateway", "subject": "infrastructure", "attribute": "gateway",
                    "value": "10.0.0.1", "statement": "The default gateway is 10.0.0.1"}
            fn = NS(name="memory_save", arguments=json.dumps(args))
            return answer("", [NS(id="m1", function=fn)])
        return answer("Saved.")

    sv.S.llm, sv.S.model, sv.S.available = llm(create), "m", ["proxmox"]
    events = []
    sv.run_turn_events("s", "is pve1 up? the gateway is 10.0.0.1", lambda e, d: events.append((e, d)))
    system = seen[0]["messages"][0]["content"]
    assert "## Memory" in system and "ip = 10.0.0.2" in system
    assert {"memory_save", "memory_search", "memory_forget"} <= {t["function"]["name"] for t in seen[0]["tools"]}
    shown = next(d for e, d in events if e == "memory")
    assert shown["facts"] == 1 and shown["items"][0]["entity"] == "pve1" and shown["items"][0]["value"] == "10.0.0.2"
    call = next(d for e, d in events if e == "tool_call")
    assert call["purpose"] == "Remember the gateway" and "purpose" not in call["args"]
    assert json.loads(next(d for e, d in events if e == "tool_result")["result"])["action"] == "added"
    assert mem.search("x", "gateway")[0]["source"] == "chat"


def test_memory_off_changes_nothing(sv, agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["proxmox"])
    seen = []
    sv.S.llm, sv.S.model, sv.S.available = llm(lambda **kw: seen.append(kw) or answer("hi")), "m", ["proxmox"]
    sv.run_turn_events("s", "hello", lambda e, d: None)
    assert "## Memory" not in seen[0]["messages"][0]["content"]


# ── API ──────────────────────────────────────────────────────────────────────
def test_memory_api(sv, mem, monkeypatch):
    c = TestClient(sv.app)
    r = c.post("/api/memory/facts", json={"subject": "nas-01", "kind": "storage", "attribute": "nfs_export",
                                          "value": "/srv/backup", "statement": "nas-01 exports /srv/backup"})
    assert r.status_code == 200 and r.json()["action"] == "added"
    fid = r.json()["fact"]["id"]
    assert c.post("/api/memory/facts", json={"subject": "x", "attribute": "pw", "value": "password=abcdefgh"}).status_code == 400
    r = c.put(f"/api/memory/facts/{fid}", json={"value": "/srv/backups", "private": True})
    assert r.json()["fact"]["private"] is True and r.json()["fact"]["previous"] == "/srv/backup"
    ents = c.get("/api/memory?q=backups").json()["entities"]
    assert ents[0]["name"] == "nas-01" and ents[0]["facts"][0]["value"] == "/srv/backups"
    assert c.get("/api/memory?scope=shared").json()["entities"] == []
    assert c.get("/api/memory/graph").json()["nodes"][0]["name"] == "nas-01"
    st = c.get("/api/memory/status").json()
    assert st["facts"] == 1 and st["enabled"] is False
    assert c.post("/api/memory/rescan", json={}).status_code == 409   # memory off
    assert c.delete(f"/api/memory/facts/{fid}").status_code == 200
    assert c.delete(f"/api/memory/facts/{fid}").status_code == 404
    audit = [a["action"] for a in sv.store.STORE.audit_query({"category": "memory"})["items"]]
    assert {"fact.add", "fact.edit", "fact.delete"} <= set(audit)


def test_memory_settings(sv):
    c = TestClient(sv.app)
    r = c.put("/api/config/settings", json={"memory_enabled": False, "memory_model": "small-model"})
    m = r.json()["settings"]["memory"]
    assert m["enabled"] is False and m["model"] == "small-model"
    assert c.put("/api/config/settings", json={"memory_provider": "nope"}).status_code == 400
    assert c.put("/api/config/settings", json={"memory_model": "a b"}).status_code == 400


def test_learner_splits_long_chats_and_passes_extra_arguments(sv, mem):
    calls = []

    def create(**kw):
        calls.append(kw)
        return answer('{"facts": []}')

    history = [{"role": "user", "content": "x" * 1500}, {"role": "assistant", "content": "y" * 1500},
               {"role": "user", "content": "z" * 1500}]
    busy = iter([True, False, False, False])
    learner = sv.memory.Learner(mem, lambda: (llm(create), "m"), {"c1": chat(history)}.get, log=lambda m: None,
                                chunk_chars=lambda: 2000, extra=lambda: {"reasoning_effort": "none"},
                                busy=lambda: next(busy, False))
    learner.process("c1")
    assert len(calls) == 3 and all(c["reasoning_effort"] == "none" for c in calls)
    assert mem.scanned("c1") == 3


def test_memory_chunk_depends_on_the_provider(sv, monkeypatch):
    monkeypatch.setattr(sv.S, "provider", "ollama")
    assert sv.memory_chunk() == 8000
    monkeypatch.setenv("INFRACHAT_MEMORY_PROVIDER", "nvidia")
    assert sv.memory_chunk() == 24000
    monkeypatch.setenv("INFRACHAT_MEMORY_CHUNK", "12000")
    assert sv.memory_chunk() == 12000


def test_generic_subjects_and_transient_state_are_refused(mem):
    assert mem.save("vm", "name", "docker2")["action"] == "skipped"
    assert mem.save("The Server", "ip", "10.0.0.1")["action"] == "skipped"
    assert mem.save("docker2", "state", "stopped")["action"] == "skipped"
    assert mem.save("docker2", "cpu_usage", "12%")["action"] == "skipped"
    assert mem.save("docker2", "state", "decommissioned", source="user")["action"] == "added"   # a person may
    assert mem.save("docker2", "node", "pve02", related="pve02")["action"] == "added"
    assert mem.save("docker2", "free_memory", "2 GB")["action"] == "skipped"
    assert mem.save("docker2", "status_page_url", "https://status.lan")["action"] == "added"   # durable


def test_attribute_spellings_are_unified(mem):
    assert mem.save("docker", "ip", "192.168.0.175")["action"] == "added"
    assert mem.save("docker", "ip_address", "192.168.0.175")["action"] == "unchanged"
    assert mem.save("docker", "IPv4 address", "192.168.0.176")["action"] == "updated"
    assert mem.save("docker", "vm_id", "103")["action"] == "added"
    assert {f["attribute"] for e in mem.listing("u") for f in e["facts"]} == {"ip", "vmid"}


def test_free_space_is_transient(mem):
    assert mem.save("docker", "filesystem_avail", "73G")["action"] == "skipped"
    assert mem.save("docker", "available_disk", "73G")["action"] == "skipped"
    assert mem.save("docker", "filesystem_size", "89G")["action"] == "added"


def test_the_global_entity_keeps_its_kind(mem):
    mem.save("infrastructure", "nodes", "pve,pve02", kind="cluster")
    ent = [e for e in mem.graph("u")["nodes"] if e["name"] == "infrastructure"][0]
    assert ent["kind"] == "infrastructure"


def test_learner_asks_again_when_the_answer_is_not_json(sv, mem):
    calls = []

    def create(**kw):
        calls.append(kw)
        if len(calls) == 1:
            return answer("Here are the facts: docker has ip 10.0.0.9")
        return answer('{"facts": [{"subject": "docker", "attribute": "ip", "value": "10.0.0.9"}]}')

    learner = sv.memory.Learner(mem, lambda: (llm(create), "m"),
                                {"c1": chat([{"role": "user", "content": "docker ip?"}])}.get, log=lambda m: None)
    assert learner.process("c1") == 1
    assert len(calls) == 2 and calls[1]["messages"][-1]["content"] == sv.memory.RETRY_PROMPT


def test_export_and_import_round_trip(sv, mem):
    c = TestClient(sv.app)
    mem.save("docker2", "node", "pve", kind="vm", related="pve", related_kind="host")
    mem.save("docker2", "ip", "192.168.0.250")
    mem.update_entity(mem.graph("")["nodes"][0]["id"], aliases=["d2"])
    mem.save("nas", "share", "/srv/me", private_to="")   # shared
    mem.mark_scanned("chat1", 7, facts=3)
    mem.save_recipe("Configure system proxy", "1. set {{proxy_url}} in /etc/environment", goal="HTTP proxy", tags="proxy")
    mem.save_recipe("My notes", "1. private step", private_to="")
    mem.save_recipe("Alice only", "1. a", private_to="alice")
    mem.save_document("corp-ca.crt", "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n", entity="proxy",
                      description="Root CA of the proxy")
    r = c.get("/api/memory/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["format"] == "infrachat-memory" and len(data["facts"]) == 3 and data["scans"][0]["msgs"] == 7
    assert {x["name"] for x in data["recipes"]} == {"Configure system proxy", "My notes"}   # not alice's private one
    assert [d["name"] for d in data["documents"]] == ["corp-ca.crt"] and data["documents"][0]["entity"] == "proxy"
    mem.reset()
    r = c.post("/api/memory/import", content=json.dumps(data))
    assert r.status_code == 200 and r.json()["facts"] == 3 and r.json()["scans"] == 1
    assert r.json()["recipes"] == 2 and r.json()["documents"] == 1
    p = mem.find_recipe("", "configure system proxy")
    assert p["goal"] == "HTTP proxy" and "{{proxy_url}}" in p["steps"]
    d = mem.find_document("", "corp-ca.crt")
    assert d["entity"] == "proxy" and d["content"].startswith("-----BEGIN CERTIFICATE-----")
    assert mem.scanned("chat1") == 7
    edge = mem.graph("")["edges"]
    assert len(edge) == 1 and edge[0]["label"] == "node"
    again = c.post("/api/memory/import", content=json.dumps(data)).json()
    assert again["facts"] == 0 and again["recipes"] == 0 and again["documents"] == 0   # merging twice adds nothing
    assert c.post("/api/memory/import", content=b"{\"x\": 1}").status_code == 400
    bad = {**data, "facts": [{"entity": "x", "attribute": "pw", "value": "password=abcdefgh"}]}
    assert c.post("/api/memory/import", content=json.dumps(bad)).json()["skipped"] == 1   # secrets stay out


def test_models_of_any_provider(sv, monkeypatch):
    c = TestClient(sv.app)
    monkeypatch.setattr(sv, "provider_models", lambda p: ["a", "b"])
    assert c.get("/api/models?provider=ollama").json() == {"provider": "ollama", "models": ["a", "b"]}
    assert c.get("/api/models?provider=nope").status_code == 400


def test_memory_limits_are_configurable(sv, mem, monkeypatch):
    for i in range(10):
        mem.save("web-01", f"port_{i}", str(8000 + i), single=False)
    info = {}
    assert len(mem.relevant("u", "check web-01", 3, 100000, info=info)) == 3 and info["available"] == 10
    assert len(mem.relevant("u", "check web-01", 100, 200)) < 10     # the character budget also counts
    c = TestClient(sv.app)
    m = c.put("/api/config/settings", json={"memory_facts": "200", "memory_chars": "50000"}).json()["settings"]["memory"]
    assert (m["facts"], m["chars"]) == (200, 50000) and sv.memory_limits() == (200, 50000)
    assert c.put("/api/config/settings", json={"memory_facts": "0"}).status_code == 400
    assert c.put("/api/config/settings", json={"memory_chars": "abc"}).status_code == 400
    m = c.put("/api/config/settings", json={"memory_facts": "", "memory_chars": ""}).json()["settings"]["memory"]
    assert (m["facts"], m["chars"]) == (60, 6000)   # empty = default


# ── 1.12: relevance by topic, reasons, cleanup, disputes, staleness, embeddings ──
def _many_general(mem, n=20):
    mem.save("infrastructure", "http_proxy", "http://proxy.lan:3128")
    mem.save("infrastructure", "dns_servers", "10.0.0.53")
    mem.save("infrastructure", "ca_certificates", "corp-root.crt, corp-issuing.crt")
    mem.save("infrastructure", "convention_patroni_dcs", "Patroni uses etcd as DCS")
    for i in range(n):
        mem.save("infrastructure", f"setting_{i:02d}", f"value {i}")


def test_general_facts_only_core_and_on_topic(mem):
    _many_general(mem)
    mem.save("vmpydev05", "os", "Rocky 9", kind="vm")
    got = mem.relevant("u", "controlla se c'è maven su vmpydev05")
    assert [(f["entity"], f["attribute"], f["why"]) for f in got] == [
        ("vmpydev05", "os", "named"),
        ("infrastructure", "dns_servers", "general"), ("infrastructure", "http_proxy", "general")]
    got = mem.relevant("u", "installa i certificati su vmpydev05")
    topic = [f for f in got if f["why"] == "topic"]
    assert [f["attribute"] for f in topic] == ["ca_certificates"] and topic[0]["match"] == ["certificati"]
    assert "setting_00" not in {f["attribute"] for f in got}


def test_limit_info_tells_whether_the_named_host_was_cut(mem):
    _many_general(mem, 0)
    for i in range(6):
        mem.save("web-01", f"port_{i}", str(8000 + i), single=False)
    info: dict = {}
    mem.relevant("u", "check web-01", 3, 100000, info=info)
    assert info["named_available"] == 6 and info["named_given"] == 3


def test_dispute_hides_a_fact_until_confirmed(mem):
    fid = mem.save("web-01", "ip", "10.0.0.9")["id"]
    mem.dispute_fact(fid, "alice")
    assert mem.fact(fid, "")["disputed"] and mem.fact(fid, "")["disputed_by"] == "alice"
    assert mem.relevant("u", "web-01") == []
    assert mem.save("web-01", "ip", "10.0.0.9", source="extract")["action"] == "unchanged"
    assert mem.fact(fid, "")["disputed"]                       # an old chat read again does not confirm it
    mem.save("web-01", "ip", "10.0.0.9", source="chat")        # checked again in a chat
    assert not mem.fact(fid, "")["disputed"] and mem.relevant("u", "web-01")


def test_stale_facts_are_flagged(mem, monkeypatch):
    fid = mem.save("web-01", "ip", "10.0.0.9")["id"]
    mem._write(lambda c: c.execute("UPDATE facts SET updated=? WHERE id=?", (time.time() - 400 * 86400, fid)))
    f = mem.relevant("u", "web-01")[0]
    assert f["stale"]
    from memory import prompt_section
    assert "not confirmed since" in prompt_section([f])
    monkeypatch.setenv("INFRACHAT_MEMORY_STALE_DAYS", "1000")
    assert not mem.fact(fid, "")["stale"]


def test_cleanup_suggestions_and_apply(sv, mem):
    mem.save("infrastructure", "ca_trust_debian_path", "/usr/local/share/ca-certificates/")
    mem.save("infrastructure", "ca_trust_store_path_debian", "/usr/local/share/ca-certificates/")
    mem.save("infrastructure", "ceph", "enabled")
    mem.save("infrastructure", "ha", "enabled")                # same value, unrelated attributes: not a duplicate
    mem.save("docker-01", "ip", "10.0.0.5")
    mv = mem.save("infrastructure", "docker_01_os", "Debian 12")["id"]
    bad = mem.save("web-01", "ip", "10.0.0.9")["id"]
    mem.dispute_fact(bad, "bob")
    c = TestClient(sv.app)
    sug = c.get("/api/memory/cleanup").json()["suggestions"]
    assert [x["type"] for x in sug] == ["wrong", "duplicate", "move"]
    assert sug[1]["facts"][1]["attribute"] == "ca_trust_debian_path" or sug[1]["facts"][1]["attribute"] == "ca_trust_store_path_debian"
    assert sug[2]["op"] == {"op": "move", "fact": mv, "entity": "docker-01", "attribute": "os"}
    for x in sug:
        assert c.post("/api/memory/cleanup", json=x["op"]).status_code == 200
    assert c.get("/api/memory/cleanup").json()["suggestions"] == []
    assert mem.fact(mv, "")["entity"] == "docker-01" and mem.fact(bad, "") is None
    assert c.post("/api/memory/cleanup", json={"op": "drop"}).status_code == 400


def test_dispute_endpoint(sv, mem):
    fid = mem.save("web-01", "ip", "10.0.0.9")["id"]
    c = TestClient(sv.app)
    assert c.post(f"/api/memory/facts/{fid}/dispute", json={}).json()["fact"]["disputed"]
    assert not c.post(f"/api/memory/facts/{fid}/dispute", json={"wrong": False}).json()["fact"]["disputed"]
    assert c.post("/api/memory/facts/999/dispute", json={}).status_code == 404


def test_embeddings_match_by_meaning_and_are_cached(mem):
    p = mem.save_recipe("Install Apache Maven", "1. dnf install maven", goal="Java build tool")
    mem.save_recipe("Extend a disk", "1. lvextend", goal="grow a logical volume")
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [[1.0, 0.0] if ("maven" in t.lower() or "build" in t.lower()) else [0.0, 1.0] for t in texts]

    got = mem.relevant_recipes("", "come compilo il progetto java? (build)", embedder=("fake", embed))
    assert [r["id"] for r in got] == [p["id"]] and got[0]["why"]["similar"] == 1.0
    mem.relevant_recipes("", "build", embedder=("fake", embed))
    assert calls == [3, 1]                                       # recipe vectors cached, only the request embedded
    boom = ("fake2", lambda texts: (_ for _ in ()).throw(RuntimeError("down")))
    assert mem.relevant_recipes("", "lvextend the disk", embedder=boom)[0]["name"] == "Extend a disk"   # words still match


def test_recipe_and_document_reasons(mem):
    mem.save_recipe("Configure system proxy", "1. x", goal="HTTP proxy", tags="proxy")
    eid_doc = mem.save_document("corp-ca.crt", "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n",
                                entity="proxy-01", description="Root CA")["id"]
    r = mem.relevant_recipes("", "configura il proxy")[0]
    assert r["why"] == {"match": ["configura", "proxy"]}
    ent = mem.document(eid_doc, "")["entity_id"]
    d = mem.relevant_documents("", "riavvia il servizio", {ent})[0]
    assert d["why"] == {"of": "proxy-01"}

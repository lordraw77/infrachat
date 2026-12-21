"""Prompt templates: [variables] parsed, validated and rendered (1.15)."""
import pytest

import prompts
from prompts import PromptError, parse, render


def names(text):
    return [v["name"] for v in parse(text)["variables"]]


def var(text, name):
    return next(v for v in parse(text)["variables"] if v["name"] == name)


# --------------------------------------------------------------------------- syntax

@pytest.mark.parametrize("body,expected", [
    ("[host]", {"required": True, "type": "text", "default": None, "multiple": False}),
    ("[service?]", {"required": False, "type": "text"}),
    ("[port=5432]", {"required": False, "default": "5432"}),
    ("[hours:number]", {"required": True, "type": "number"}),
    ("[hours?:number]", {"required": False, "type": "number"}),
    ("[distro:debian|rhel|ubuntu]", {"required": True, "type": "choice", "choices": ["debian", "rhel", "ubuntu"]}),
    ("[distro:debian|rhel=rhel]", {"required": False, "type": "choice", "default": "rhel"}),
    ("[host:@server]", {"required": True, "type": "server", "multiple": False}),
    ("[hosts+:@server]", {"required": True, "type": "server", "multiple": True}),
    ("[hosts+?:@server]", {"required": False, "multiple": True}),
    ("[vm?:@vm]", {"required": False, "type": "vm"}),
    ("[url=http://proxy:3128]", {"required": False, "default": "http://proxy:3128"}),
    ("[msg=hello world]", {"default": "hello world"}),
    ("[nome_città]", {"required": True}),
    ("[pkg.name-1]", {"required": True}),
])
def test_definitions(body, expected):
    p = parse(f"do {body} now")
    assert p["errors"] == []
    v = p["variables"][0]
    for k, val in expected.items():
        assert v[k] == val, k


@pytest.mark.parametrize("text", [
    "check [ -f /etc/x ] && echo ok",            # bash test: no name right after the bracket
    "[[ -d /opt ]]",
    "echo ${arr[0]} and arr[1]",                 # glued to a word
    "see [the docs](https://x.y) or [a][b]",     # markdown links
    "- [x] done\n- [ ] todo\n* [X] ok",          # checkboxes
    "[see below] and [nota bene]",              # prose with spaces
    "[nota: vedi sotto]",                        # prose with a colon
    "run `ls [host]` or\n```\nfoo [bar]\n```",  # code
    r"literal \[host] here",                     # escaped
    "[1st] [_x]",                                # not starting with a letter
])
def test_not_variables(text):
    p = parse(text)
    assert p["variables"] == [] and p["errors"] == []


def test_checkbox_x_elsewhere_is_a_variable():
    assert names("rename [x] to y") == ["x"]


def test_unclosed_fence_hides_the_rest():
    assert names("[a]\n```\n[b]\n[c]") == ["a"]


def test_same_name_is_one_variable_in_order():
    t = "on [host:@server] check [svc?]; then reboot [host] if [svc] is down"
    assert names(t) == ["host", "svc"]
    assert var(t, "host")["type"] == "server"
    assert [v["order"] for v in parse(t)["variables"]] == [0, 1]


def test_definition_after_bare_reference():
    t = "[host] … later: [host:@server]"
    assert var(t, "host")["type"] == "server"


@pytest.mark.parametrize("text,fragment", [
    ("[x=1] [x=2]", "defined differently on line 1"),
    ("[x?]\n[x:number]", "defined differently on line 1"),
    ("[x:foo]", "unknown type 'foo'"),
    ("[x:]", "nothing after ':'"),
    ("[x=]", "nothing after '='"),
    ("[x:a||b]", "empty choice"),
    ("[x:a|a]", "listed twice"),
    ("[x:number=abc]", "not a number"),
    ("[x:a|b=c]", "not one of the choices"),
    ("[x+]", "only for choices"),
    ("[x??]", "written twice"),
    ("[ore=2:number]", "type before the default: [ore:number=2]"),
    ("[d=rhel:debian|rhel]", "type before the default: [d:debian|rhel=rhel]"),
    ("[" + "a" * 41 + "]", "longer than 40"),
])
def test_errors(text, fragment):
    errs = parse(text)["errors"]
    assert errs and fragment in errs[0]["message"]


def test_error_line_numbers():
    errs = parse("ok [a]\n\nbad [b:zzz]")["errors"]
    assert errs[0]["line"] == 3


def test_warning_for_almost_variables():
    p = parse("set [mode:fast mode] here")      # a type with spaces: prose, kept as text, with a warning
    assert p["variables"] == [] and p["errors"] == []
    assert p["warnings"][0]["line"] == 1 and "kept as text" in p["warnings"][0]["message"]
    assert parse("value [host!x]")["warnings"] == []


def test_limits():
    assert "longer than" in parse("x" * (prompts.MAX_TEXT + 1))["errors"][0]["message"]
    many = " ".join(f"[v{i}]" for i in range(prompts.MAX_VARIABLES + 1))
    assert "more than" in parse(many)["errors"][-1]["message"]


def test_variables_raises_on_errors():
    with pytest.raises(ValueError, match="line 1"):
        prompts.variables("[x:foo]")


# --------------------------------------------------------------------------- metadata

def test_merge_metadata_keeps_label_by_name():
    old = [{"name": "host", "label": "Server  to check", "help": "the one with the alert"},
           {"name": "gone", "label": "removed"}]
    new = prompts.variables("[host:@server] [port=22]")
    merged = prompts.merge_metadata(new, old)
    assert merged[0]["label"] == "Server to check" and merged[0]["help"] == "the one with the alert"
    assert merged[0]["type"] == "server"                    # from the text, not from the old schema
    assert merged[1]["label"] == "" and len(merged) == 2


# --------------------------------------------------------------------------- rendering

def test_render_basic():
    t = "Check [svc] on [host:@server] (port [port=80])"
    assert render(t, {"svc": "nginx", "host": "web1"}) == "Check nginx on web1 (port 80)"


def test_render_required_missing():
    with pytest.raises(PromptError) as e:
        render("[a] [b?] [c]", {"a": "1", "c": "  "})
    assert e.value.fields == {"c": "required"}


def test_render_validates_types():
    t = "[n:number] [d:debian|rhel] [h:@server] [v?:@vm]"
    with pytest.raises(PromptError) as e:
        render(t, {"n": "abc", "d": "arch", "h": "nope", "v": "x"}, servers=["web1"], vms=["vm100"])
    assert set(e.value.fields) == {"n", "d", "h", "v"}
    assert "not a number" in e.value.fields["n"] and "debian" in e.value.fields["d"]
    assert render(t, {"n": "-1.5", "d": "rhel", "h": "web1"}, servers=["web1"], vms=[]) == "-1.5 rhel web1"


def test_render_without_known_lists_does_not_check_servers():
    assert render("[h:@server]", {"h": "anything"}) == "anything"


def test_render_multiple():
    t = "Update [hosts+:@server]"
    assert render(t, {"hosts": ["web1", "db1"]}, servers=["web1", "db1"]) == "Update web1, db1"
    assert render(t, {"hosts": "web1 , db1,"}) == "Update web1, db1"
    with pytest.raises(PromptError, match="only one value"):
        render("[h:@server]", {"h": ["a", "b"]})


def test_render_optional_empty_line_removed():
    t = "Check the logs of [host]\nOnly the service: [svc?]\nLast [hours=2] hours"
    assert render(t, {"host": "web1"}) == "Check the logs of web1\nLast 2 hours"
    assert render(t, {"host": "web1", "svc": "nginx"}) == \
        "Check the logs of web1\nOnly the service: nginx\nLast 2 hours"


def test_render_optional_empty_inline_tidies_spaces():
    assert render("restart [svc] [extra?] now", {"svc": "nginx"}) == "restart nginx now"


def test_render_no_blank_line_pileup():
    t = "a [x]\n\n[o1?]\n\n[o2?]\n\nb"
    assert render(t, {"x": "1"}) == "a 1\n\nb"


def test_render_repeated_variable_and_escape():
    t = r"[h] and [h] \[not] `keep \[this]`"
    assert render(t, {"h": "w"}) == r"w and w [not] `keep \[this]`"


def test_render_values_are_not_parsed_again():
    assert render("say [a] then [b?]", {"a": "[b] \\[c]"}) == "say [b] \\[c] then"


def test_render_value_control_chars_and_limits():
    assert render("[a]", {"a": "x\x00y\x01"}) == "xy"
    with pytest.raises(PromptError, match="longer"):
        render("[a]", {"a": "x" * (prompts.MAX_VALUE + 1)})
    with pytest.raises(PromptError, match="one line"):
        render("[a:number]", {"a": "1\n2"})
    assert render("[a]", {"a": "line1\nline2"}) == "line1\nline2"


def test_render_invalid_prompt():
    with pytest.raises(ValueError):
        render("[x:foo]", {})


def test_render_leaves_non_variables_alone():
    t = "[ -f /x ] && echo ${a[0]} [docs](http://d) [host]"
    assert render(t, {"host": "h"}) == "[ -f /x ] && echo ${a[0]} [docs](http://d) h"


def test_render_multiline_value_keeps_line_rules():
    t = "Context:\n[ctx]\nOnly [svc?]\nEnd"
    assert render(t, {"ctx": "line1\nline2"}) == "Context:\nline1\nline2\nEnd"


# --------------------------------------------------------------------------- library API

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def api(sv, monkeypatch):
    sv.store.STORE.execute("DELETE FROM prompts")
    for i, (label, host) in enumerate([("web1", "10.0.0.1"), ("db1", "10.0.0.2")], 1):
        monkeypatch.setenv(f"UXMCP_SERVER_{i}_HOST", host)
        monkeypatch.setenv(f"UXMCP_SERVER_{i}_LABEL", label)
    monkeypatch.setenv("UXMCP_SERVER_2_VMID", "102")
    monkeypatch.delenv("UXMCP_SERVER_3_HOST", raising=False)
    who = {"user": "alice"}
    monkeypatch.setattr(sv, "current_user", lambda: who["user"])
    c = TestClient(sv.app)
    c.who = who
    yield c
    sv.store.STORE.execute("DELETE FROM prompts")


DISK = {"name": "Disk check", "text": "Check the disks of [host+:@server]\nOnly [mount?]\nThreshold [pct:number=80]%",
        "tags": "disk, health", "mode": "plan", "variables": [{"name": "host", "label": "Servers"}]}


def test_api_create_get_list(api, sv):
    r = api.post("/api/prompts", json=DISK)
    assert r.status_code == 200, r.text
    p = r.json()["prompt"]
    assert p["private"] is True and p["author"] == "alice" and p["mode"] == "plan"
    assert [(v["name"], v["required"], v["label"]) for v in p["variables"]] == \
        [("host", True, "Servers"), ("mount", False, ""), ("pct", False, "")]
    assert api.get(f"/api/prompts/{p['id']}").json()["prompt"]["variables"][0]["type"] == "server"
    assert [x["name"] for x in api.get("/api/prompts", params={"q": "DISK health"}).json()["prompts"]] == ["Disk check"]
    assert api.get("/api/prompts", params={"q": "nothing"}).json()["prompts"] == []
    rows = sv.store.STORE.execute("SELECT action, target FROM audit WHERE category='prompt' ORDER BY id DESC LIMIT 1")
    assert (rows[0]["action"], rows[0]["target"]) == ("add", "Disk check")


def test_api_rejects_bad_prompts(api):
    r = api.post("/api/prompts", json={"name": "x", "text": "on [h:foo]"})
    assert r.status_code == 400 and "unknown type" in r.json()["error"]
    assert api.post("/api/prompts", json={"name": "", "text": "a"}).status_code == 400
    assert api.post("/api/prompts", json={"name": "a", "text": " "}).status_code == 400
    assert "mode" in api.post("/api/prompts", json={"name": "a", "text": "b", "mode": "yolo"}).json()["error"]
    r = api.post("/api/prompts", json={"name": "a", "text": "login with password=hunter22"})
    assert r.status_code == 400 and "secret" in r.json()["error"]
    assert api.post("/api/prompts", json={"name": "ok", "text": "set password=[pwd] on [host]"}).status_code == 200
    assert api.post("/api/prompts", content=b"not json").status_code == 400
    assert api.post("/api/prompts", json=[1, 2]).status_code == 400


def test_api_unique_names_per_scope(api):
    assert api.post("/api/prompts", json=DISK).status_code == 200
    r = api.post("/api/prompts", json={**DISK, "name": "disk  CHECK"})
    assert r.status_code == 400 and "already exists" in r.json()["error"]
    assert api.post("/api/prompts", json={**DISK, "private": False}).status_code == 200   # shared: another place
    api.who["user"] = "bob"
    assert api.post("/api/prompts", json=DISK).status_code == 200                         # bob's private one


def test_api_visibility(api):
    mine = api.post("/api/prompts", json=DISK).json()["prompt"]
    shared = api.post("/api/prompts", json={**DISK, "name": "Shared", "private": False}).json()["prompt"]
    api.who["user"] = "bob"
    assert [p["name"] for p in api.get("/api/prompts").json()["prompts"]] == ["Shared"]
    assert api.get(f"/api/prompts/{mine['id']}").status_code == 404
    assert api.put(f"/api/prompts/{mine['id']}", json={"name": "x"}).status_code == 404
    assert api.delete(f"/api/prompts/{mine['id']}").status_code == 404
    assert api.post("/api/prompts/render", json={"id": mine["id"], "values": {}}).status_code == 404
    assert api.put(f"/api/prompts/{shared['id']}", json={"description": "by bob"}).status_code == 200


def test_api_without_sign_in_prompts_are_shared(api):
    api.who["user"] = ""
    p = api.post("/api/prompts", json=DISK).json()["prompt"]
    assert p["private"] is False
    assert [x["id"] for x in api.get("/api/prompts").json()["prompts"]] == [p["id"]]


def test_api_edit_reextracts_and_keeps_labels(api):
    p = api.post("/api/prompts", json=DISK).json()["prompt"]
    r = api.put(f"/api/prompts/{p['id']}", json={"text": "Check [host:@server] and [extra?]"})
    q = r.json()["prompt"]
    assert [(v["name"], v["multiple"], v["label"]) for v in q["variables"]] == [("host", False, "Servers"), ("extra", False, "")]
    assert q["mode"] == "plan" and q["tags"] == "disk, health"           # untouched fields kept
    r = api.put(f"/api/prompts/{p['id']}", json={"variables": [{"name": "extra", "label": "Also"}]})
    assert [v["label"] for v in r.json()["prompt"]["variables"]] == ["", "Also"]
    assert api.put(f"/api/prompts/{p['id']}", json={"text": "[x:zzz]"}).status_code == 400
    assert api.put("/api/prompts/9999", json={"name": "x"}).status_code == 404


def test_api_render_saved_prompt(api, sv):
    p = api.post("/api/prompts", json=DISK).json()["prompt"]
    r = api.post("/api/prompts/render", json={"id": p["id"], "values": {"host": ["web1", "10.0.0.2"]}})
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Check the disks of web1, 10.0.0.2\nThreshold 80%", "mode": "plan",
                        "prompt": {"id": p["id"], "name": "Disk check"}}
    assert api.get(f"/api/prompts/{p['id']}").json()["prompt"]["uses"] == 1
    r = api.post("/api/prompts/render", json={"id": p["id"], "values": {"host": ["nope"], "pct": "lots"}})
    assert r.status_code == 422
    assert set(r.json()["fields"]) == {"host", "pct"}
    assert api.post("/api/prompts/render", json={"id": p["id"], "values": {}}).json()["fields"] == {"host": "required"}
    assert api.get(f"/api/prompts/{p['id']}").json()["prompt"]["uses"] == 1     # failed renders are not uses
    assert api.post("/api/prompts/render", json={"id": p["id"], "values": "x"}).status_code == 400


def test_api_parse_and_render_text(api):
    r = api.post("/api/prompts/parse", json={"text": "restart [svc] on [h:@server]\nnote [a=1] [a=2]"}).json()
    assert [v["name"] for v in r["variables"]] == ["svc", "h", "a"] and r["errors"][0]["line"] == 2
    r = api.post("/api/prompts/render", json={"text": "restart [svc] on [h:@server]", "values": {"svc": "nginx", "h": "db1"}})
    assert r.json() == {"text": "restart nginx on db1", "mode": ""}
    assert api.post("/api/prompts/render", json={"text": "plain text", "values": {}}).json()["text"] == "plain text"


def test_api_choices(api, sv):
    sv.memory.MEMORY._write(lambda c: c.execute(
        "INSERT INTO entities(key, name, kind, created, updated) VALUES ('vm100', 'vm100', 'vm', 0, 0)"))
    assert api.get("/api/prompts/choices").json() == {"servers": ["db1", "web1"], "vms": ["db1", "vm100"]}


def test_api_delete(api, sv):
    p = api.post("/api/prompts", json=DISK).json()["prompt"]
    assert api.delete(f"/api/prompts/{p['id']}").json() == {"ok": True}
    assert api.get(f"/api/prompts/{p['id']}").status_code == 404
    assert api.delete(f"/api/prompts/{p['id']}").status_code == 404


def test_api_export_import(api):
    api.post("/api/prompts", json=DISK)
    api.post("/api/prompts", json={"name": "Logs", "text": "logs of [svc]", "private": False})
    r = api.get("/api/prompts/export")
    assert r.headers["content-disposition"].startswith("attachment; filename=\"infrachat-prompts-")
    data = r.json()
    assert data["format"] == "infrachat-prompts" and {p["name"] for p in data["prompts"]} == {"Disk check", "Logs"}
    api.who["user"] = "bob"
    data["prompts"].append({"name": "Bad", "text": "[x:zzz]"})
    data["prompts"][0]["variables"] = [{"name": "host", "required": False, "type": "text", "label": "Hosts"}]
    r = api.post("/api/prompts/import", json=data).json()
    assert r["added"] == 1                                    # Disk check (bob's private copy); Logs exists, Bad is bad
    assert {s["name"] for s in r["skipped"]} == {"Logs", "Bad"}
    disk = next(p for p in api.get("/api/prompts").json()["prompts"] if p["name"] == "Disk check")
    assert disk["variables"][0]["required"] is True and disk["variables"][0]["label"] == "Hosts"   # schema from text
    assert api.post("/api/prompts/import", json={"format": "other"}).status_code == 400


# --------------------------------------------------------------------------- generator and examples

import json as _json  # noqa: E402
import types as _types  # noqa: E402

_NS = _types.SimpleNamespace


def fake_llm(replies, seen):
    def create(model, messages, timeout=None):
        seen.append(messages)
        return _NS(choices=[_NS(message=_NS(content=replies.pop(0), tool_calls=None))], usage=None)
    return _NS(chat=_NS(completions=_NS(create=create)))


GOOD = {"name": "Nginx errors", "description": "Recent nginx errors", "tags": ["nginx", "logs"], "mode": "plan",
        "text": "Show the nginx errors of the last [hours:number=2] hours on [host:@server]"}


def test_parse_generated():
    raw = "<think>hmm</think>\n```json\n" + _json.dumps({**GOOD, "mode": "YOLO"}) + "\n```"
    g = prompts.parse_generated(raw)
    assert g["tags"] == "nginx, logs" and g["mode"] == "" and g["text"].startswith("Show the nginx")
    for bad in ("no json here", "{not json}", '{"name": "x", "text": " "}'):
        with pytest.raises(ValueError):
            prompts.parse_generated(bad)


def test_generator_messages():
    m = prompts.generator_messages(goal="check disks", servers=["web1", "db1"])
    assert "web1, db1" in m[1]["content"] and "check disks" in m[1]["content"] and "[hosts+:@server]" in m[0]["content"]
    m = prompts.generator_messages(message="restart nginx on web1")
    assert "Turn this request" in m[1]["content"] and "(none configured)" in m[1]["content"]


@pytest.fixture()
def model(sv, monkeypatch):
    seen = []
    monkeypatch.setattr(sv.S, "model", "fake-model", raising=False)

    def use(*replies):
        monkeypatch.setattr(sv.S, "llm", fake_llm(list(replies), seen), raising=False)
        return seen
    return use


def test_api_generate_from_goal(api, model, sv):
    seen = model(_json.dumps(GOOD))
    r = api.post("/api/prompts/generate", json={"goal": "nginx errors of a server"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["prompt"]["name"] == "Nginx errors" and d["model"] == "fake-model" and d["errors"] == []
    assert [v["name"] for v in d["variables"]] == ["hours", "host"]
    assert "web1, db1" in seen[0][1]["content"]
    assert api.get("/api/prompts").json()["prompts"] == []          # not saved
    row = sv.store.STORE.execute("SELECT action, detail FROM audit WHERE category='prompt' ORDER BY id DESC LIMIT 1")[0]
    assert row["action"] == "generate" and _json.loads(row["detail"])["tries"] == 1


def test_api_generate_fixes_syntax_once(api, model):
    bad = {**GOOD, "text": "logs of [host:server] since [h:numbr]"}
    seen = model(_json.dumps(bad), _json.dumps(GOOD))
    d = api.post("/api/prompts/generate", json={"message": "show nginx errors on web1"}).json()
    assert d["errors"] == [] and len(seen) == 2
    assert "unknown type 'server'" in seen[1][-1]["content"] and seen[1][-2]["role"] == "assistant"


def test_api_generate_returns_remaining_errors(api, model):
    bad = _json.dumps({**GOOD, "text": "logs of [host:server]"})
    model(bad, bad)
    d = api.post("/api/prompts/generate", json={"goal": "x"})
    assert d.status_code == 200 and d.json()["errors"] and d.json()["prompt"]["text"] == "logs of [host:server]"


def test_api_generate_failures(api, model, sv, monkeypatch):
    assert api.post("/api/prompts/generate", json={}).status_code == 400
    model("sorry, I cannot", "still no")
    r = api.post("/api/prompts/generate", json={"goal": "x"})
    assert r.status_code == 502 and "did not answer with a template" in r.json()["error"]

    def boom(**kw):
        raise RuntimeError("connection refused")
    monkeypatch.setattr(sv.S, "llm", _NS(chat=_NS(completions=_NS(create=boom))), raising=False)
    assert "connection refused" in api.post("/api/prompts/generate", json={"goal": "x"}).json()["error"]
    monkeypatch.setattr(sv.S, "llm", None, raising=False)
    assert api.post("/api/prompts/generate", json={"goal": "x"}).status_code == 503


def _events(r):
    return [_json.loads(line) for line in r.text.splitlines() if line.strip()]


def test_api_generate_streamed(api, model, sv, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")   # the fake model answers in one piece
    bad = _json.dumps({**GOOD, "text": "logs of [host:server]"})
    seen = model(bad, _json.dumps(GOOD))
    r = api.post("/api/prompts/generate", json={"goal": "nginx errors", "stream": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    ev = _events(r)
    assert ev[0] == {"ev": "start", "provider": sv.S.provider, "model": "fake-model"}
    steps = [e["text"] for e in ev if e["ev"] == "step"]
    assert steps[0] == "asking fake-model to write the template"
    assert any("1 syntax errors" in t for t in steps) and "asking to fix the syntax of the variables" in steps
    assert ev[-1]["ev"] == "done" and ev[-1]["data"]["errors"] == [] and ev[-1]["data"]["prompt"]["name"] == "Nginx errors"
    assert len(seen) == 2
    row = sv.store.STORE.execute("SELECT detail FROM audit WHERE category='prompt' ORDER BY id DESC LIMIT 1")[0]
    assert _json.loads(row["detail"])["tries"] == 2


def test_api_generate_streams_the_tokens(api, sv, monkeypatch):
    import types
    ns = types.SimpleNamespace
    text = _json.dumps(GOOD)

    def create(**kw):
        assert kw.get("stream")
        return iter([ns(choices=[ns(delta=ns(content=text[i:i + 20], tool_calls=None))], usage=None)
                     for i in range(0, len(text), 20)])
    monkeypatch.setattr(sv.S, "llm", ns(chat=ns(completions=ns(create=create))), raising=False)
    monkeypatch.setattr(sv.S, "model", "fake-model", raising=False)
    ev = _events(api.post("/api/prompts/generate", json={"goal": "x", "stream": True}))
    assert "".join(e["text"] for e in ev if e["ev"] == "token") == text
    assert ev[-1]["ev"] == "done"


def test_api_generate_streamed_error(api, model, sv, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    model("sorry, I cannot", "still no")
    ev = _events(api.post("/api/prompts/generate", json={"goal": "x", "stream": True}))
    assert ev[-1]["ev"] == "error" and "did not answer with a template" in ev[-1]["error"]
    assert any("asking to answer with the JSON object only" in e.get("text", "") for e in ev)


def test_brackets_of_a_pasted_log_are_not_variables():
    log = ("perché non entro?\n"
           "Dec 21 09:54:46 vmCentos9Docker.lab.local sshd[1058810]: Failed password for adminlab from 10.70.0.102\n"
           "Dec 21 09:54:48 vmCentos9Docker.lab.local sshd[1058810]: Connection closed by user adminlab port 42558 [preauth]\n"
           "Dec  1 09:54:48 web1 kernel: [UFW BLOCK] IN=eth0\n"
           "2026-12-21 09:54:48,123 [WARNING] app: slow\n"
           "[2026-12-21T09:54:48] [error] boom\n"
           "09:54:48 [infrachat] llm: x\n"
           "web1 nginx[812]: [alert] worker\n")
    p = parse(log + "controlla [host:@server] da [ore:number=2] ore")
    assert [v["name"] for v in p["variables"]] == ["host", "ore"] and not p["errors"]
    assert parse(log)["variables"] == []
    # the log is sent as it is
    assert render(log) == log.rstrip("\n")
    # prose that only mentions a time is not a log line
    assert [v["name"] for v in parse("alle 09:54 riavvia [service]")["variables"]] == ["service"]


def test_a_variable_marked_as_text_is_sent_unchanged():
    # what "✕ not a variable" does in the page: [preauth] becomes \[preauth], the rest stays a variable
    text = "port 42558 \\[preauth] on [host]"
    p = parse(text)
    assert [v["name"] for v in p["variables"]] == ["host"]
    assert render(text, {"host": "web1"}) == "port 42558 [preauth] on web1"


def test_examples_are_valid():
    names = set()
    for ex in prompts.EXAMPLES:
        p = prompts.prepare(ex, looks_secret=lambda *t: False)
        assert p["variables"] and p["mode"] in prompts.MODES
        names.add(p["key"])
    assert len(names) == len(prompts.EXAMPLES)


def test_api_examples_once(api):
    first = api.post("/api/prompts/examples").json()["added"]
    assert len(first) == len(prompts.EXAMPLES)
    assert api.post("/api/prompts/examples").json()["added"] == []
    items = api.get("/api/prompts").json()["prompts"]
    assert all(not p["private"] for p in items) and len(items) == len(prompts.EXAMPLES)


# --------------------------------------------------------------------------- make generic (🪄)

VM_SPEC = """SPECS
- Node: pve-07
- Hostname: web-test-3
- Tags: webfarm
- RAM: 32 GB (32768 MB)
- Disk: 40 GB on storage ceph-ssd, imported from
  debian-13-genericcloud-amd64.qcow2, then resized to 40G.
- Extra disk: 200gb on storage ceph-ssd
- Network: the bridge used by the VMs of 192.168.40.0/24
- Cloud-init:
  - IP: 192.168.40.17/24
  - Gateway: 192.168.40.1
  - Users:
    - root / Fake.Pass-1
    - ops / Fake.Pass-1, in the sudo group
      ops ALL=(ALL) NOPASSWD:ALL
- Second NIC on vmbr2v30.
- Start at boot: yes

AFTER
Check that 192.168.40.17 answers, log in as root and as ops, hostname web-test-3, disk of 40G, RAM 32G.
Use `qm set 9000 --memory 32768` as an example."""


def gen(text=VM_SPEC, **kw):
    r = prompts.generalize(text, **kw)
    return r, {c["name"]: c for c in r["candidates"]}


def test_generic_finds_the_host_values():
    r, c = gen()
    assert r["errors"] == [] and r["warnings"] == []
    expected = {"node": "pve-07", "hostname": "web-test-3", "tags": "webfarm", "ram_gb": "32", "disk_gb": "40",
                "storage": "ceph-ssd", "image": "debian-13-genericcloud-amd64.qcow2", "extra_disk_gb": "200",
                "network": "192.168.40.0/24", "ip": "192.168.40.17", "prefix": "24", "gateway": "192.168.40.1",
                "user": "ops", "extra_bridge": "vmbr2v30"}
    for name, value in expected.items():
        assert c[name]["value"] == value, name
    assert c["ram_gb"]["type"] == c["disk_gb"]["type"] == c["prefix"]["type"] == "number"


def test_generic_template_renders_for_another_host():
    r, _ = gen()
    t = r["text"]
    assert "pve-07" not in t.replace("[node=pve-07]", "") and "web-test-3" not in t and "192.168.40.17" not in t
    assert "[hostname]" in t and "[disk_gb]G" in t and "[ram_gb]G" in t and "[user=ops] / [user_password]" in t
    out = render(t, {"hostname": "db-9", "ip": "10.1.1.9", "root_password": "x1", "user_password": "x2",
                     "disk_gb": "80"})
    assert "db-9" in out and "10.1.1.9/24" in out and "resized to 80G" in out and "disk of 80G" in out
    assert "storage ceph-ssd" in out and "vmbr2v30" in out          # defaults kept


def test_generic_identity_and_passwords_are_required_and_never_defaults():
    r, c = gen()
    required = {v["name"] for v in r["variables"] if v["required"]}
    assert required == {"hostname", "ip", "root_password", "user_password"}
    for name in ("root_password", "user_password"):
        assert c[name]["secret"] and c[name]["value"] == "••••••••" and not c[name]["can_default"]
    assert "Fake.Pass-1" not in r["text"] and "Fake.Pass-1" not in repr(r["candidates"])
    assert prompts.prepare({"name": "VM", "text": r["text"]},
                           looks_secret=lambda *t: any("Fake.Pass" in x for x in t))["variables"]


def test_generic_leaves_code_brackets_and_derived_sizes_alone():
    r, c = gen()
    assert "`qm set 9000 --memory 32768`" in r["text"]             # inline code is not touched
    assert c["ram_mb"]["use"] is False and "ram_gb" in c["ram_mb"]["note"]
    assert "(32768 MB)" in r["text"]
    assert "Start at boot: yes" in r["text"]                         # yes/no are not values


def test_generic_choices_of_the_user():
    _, c = gen()
    ov = {c["node"]["id"]: {"use": False}, c["hostname"]["id"]: {"name": "vm_name"},
          c["tags"]["id"]: {"default": False}, c["gateway"]["id"]: {"name": "bad name!"},
          c["ip"]["id"]: {"name": "storage"}}
    r, c2 = gen(overrides=ov)
    assert "Node: pve-07" in r["text"] and c2["node"]["use"] is False
    assert "[vm_name]" in r["text"] and "hostname" not in c2 and c2["vm_name"]["required"] is True
    assert "[tags]" in r["text"] and c2["tags"]["required"] is True
    assert "not a valid name" in c2["gateway"]["note"]
    assert "already used" in next(x for x in r["candidates"] if x["value"] == "192.168.40.17")["note"]
    assert r["errors"] == []
    # a password cannot be kept as a default even when asked
    r, c3 = gen(overrides={c["root_password"]["id"]: {"default": True}})
    assert c3["root_password"]["default"] is False and "Fake.Pass-1" not in r["text"]


def test_generic_ids_are_stable_and_extra_values():
    _, a = gen()
    r, b = gen(extra=["AFTER", "", "x" * 300])
    assert {k: v["id"] for k, v in a.items()} == {k: v["id"] for k, v in b.items() if k in a}
    assert "[after=AFTER]" in r["text"] and b["after"]["kind"] == "picked by you"
    r, c = gen("restart nginx on web1 and on 10.0.0.2", servers={"web1", "10.0.0.2"})
    assert c["host"]["type"] == "server" and "[host:@server=web1]" in r["text"]


def test_generic_unticked_password_warns_and_keeps_existing_variables():
    _, c = gen()
    r, _ = gen(overrides={c["root_password"]["id"]: {"use": False}, c["user_password"]["id"]: {"use": False}})
    assert any("password" in w["message"] for w in r["warnings"])
    r, c = gen("check [svc] on host web-77\n- Node: pve-1\n- Node 2: pve-1b")
    assert "[svc]" in r["text"] and "[node=pve-1]" in r["text"] and c["node2"]["value"] == "pve-1b"
    r, c = gen("nothing concrete here")
    assert r["candidates"] == [] and r["text"] == "nothing concrete here"
    with pytest.raises(ValueError):
        prompts.generalize("x" * (prompts.MAX_TEXT + 1))


def test_generic_users_in_a_short_text():
    r, c = gen("- Users:\n  - admin / Demo.Only-1, with sudo\nlog in as admin")
    assert c["user"]["value"] == "admin" and c["user_password"]["secret"]
    assert r["text"] == "- Users:\n  - [user=admin] / [user_password], with sudo\nlog in as [user]"
    r, c = gen("copy a / b")                                          # no users around: not a password
    assert r["candidates"] == []


def test_api_generalize(api):
    r = api.post("/api/prompts/generalize", json={"text": "restart nginx on web1\n- Hostname: app-4"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert "[host:@server=web1]" in b["text"] and "[hostname]" in b["text"]
    assert {v["name"] for v in b["variables"]} == {"host", "hostname"}
    cid = next(c["id"] for c in b["candidates"] if c["name"] == "host")
    b = api.post("/api/prompts/generalize", json={"text": "restart nginx on web1", "overrides": {cid: {"use": False}}}).json()
    assert b["text"] == "restart nginx on web1"
    assert api.post("/api/prompts/generalize", json={"text": "x", "extra": "nope"}).status_code == 400
    b = api.post("/api/prompts/generalize", json={"text": "token=ghp_a1b2c3d4e5f6g7h8i9j0k1l2"}).json()
    assert "ghp_" not in b["text"]
    saved = api.post("/api/prompts", json={"name": "Restart", "text": api.post(
        "/api/prompts/generalize", json={"text": "- Hostname: app-4\n- Password: Sec.ret-99"}).json()["text"]})
    assert saved.status_code == 200 and [v["name"] for v in saved.json()["prompt"]["variables"]] == ["hostname", "password"]


def test_generic_blank_lines_do_not_backtrack():
    import time
    t = time.monotonic()
    prompts.generalize("\n" * (prompts.MAX_TEXT - 1))
    prompts.generalize(("- a: b\n" + "\n" * 50) * 300)
    assert time.monotonic() - t < 2                                   # was cubic: minutes for ~2000 blank lines


def test_generic_secret_looking_value_is_never_a_default():
    import memory
    token = "AB12CD34EF56GH78IJKL90MN12OP34QR56ST"
    r, c = gen(f"Deploy key: {token}\n", looks_secret=memory.looks_secret)
    assert token not in r["text"] and token not in repr(r["candidates"])
    assert c["deploy_key"]["secret"] and not c["deploy_key"]["can_default"]
    r, c = gen("Passphrase: Not.Random-1\n")
    assert c["password"]["secret"] and "Not.Random-1" not in r["text"]
    # a default or a choice is checked on save, even if written by hand
    for text in (f"key [k={token}]", f"key [k:a|{token}]"):
        with pytest.raises(ValueError, match="secret"):
            prompts.prepare({"name": "K", "mode": "ask", "text": text}, looks_secret=memory.looks_secret)


def test_image_files_and_ssh_public_keys_are_not_secrets():
    import memory
    for text in ("- Immagine: CentOS-Stream-GenericCloud-10-20251020.0.x86_64.qcow2 su rbd-pool",
                 "scarica Rocky-10-GenericCloud-Base-10.0-20250609.0.x86_64.qcow2",
                 "- Chiave: ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGq3m0x8Zr2c9W4b7Yd1e5f6g7h8i9j0k1l2 admin@pc",
                 "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQC7x9K2mQ4vT8nP3wL6zR1yH5jF0bN2cV8 me"):
        assert memory.secret_hint(text) == "", text
        prompts.prepare({"name": "VM", "mode": "ask", "text": text}, looks_secret=memory.secret_hint)
    # still secrets: a random token, also when a dot follows it, and a private key
    token = "AB12CD34EF56GH78IJKL90MN12OP34QR56ST"
    assert memory.looks_secret(f"key {token}") and memory.looks_secret(f"jwt {token}.{token}")
    assert memory.looks_secret("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_sudoers_nopasswd_is_not_a_password():
    import memory
    import store
    line = "- supporto / [user_password], con sudo `supporto ALL=(ALL) NOPASSWD:ALL` (file in /etc/sudoers.d/)"
    assert memory.secret_hint(line) == "" and store.mask(line) == line
    assert memory.secret_hint("nopasswd: ALL") == "" and store.mask("NOPASSWD = ALL") == "NOPASSWD = ALL"
    prompts.prepare({"name": "VM", "mode": "ask", "text": line}, looks_secret=memory.secret_hint)
    # the real ones are still caught, with or without a prefix
    for text in ("PASSWD=hunter22", "db_password=abcd1234", "root_pass: Fake.Pass-1"):
        assert memory.secret_hint(text), text
        assert "••••••••" in store.mask(text), text


def test_the_secret_message_says_what_looks_like_one():
    import memory
    token = "AB12CD34EF56GH78IJKL90MN12OP34QR56ST"
    with pytest.raises(ValueError, match="“AB12CD34…”") as e:
        prompts.prepare({"name": "K", "mode": "ask", "text": f"use {token}"}, looks_secret=memory.secret_hint)
    assert token not in str(e.value)
    with pytest.raises(ValueError, match="“password: …”") as e:
        prompts.prepare({"name": "K", "mode": "ask", "text": "password: Fake.Pass-1"}, looks_secret=memory.secret_hint)
    assert "Fake.Pass-1" not in str(e.value)
    with pytest.raises(ValueError, match=r"secret \(password, token, private key\)\. Use"):   # a plain bool check
        prompts.prepare({"name": "K", "mode": "ask", "text": "x"}, looks_secret=lambda *t: True)


def test_generic_different_passwords_of_the_same_user_are_different_variables():
    r, c = gen("Utenti:\n- root / Fake.One-1\n- root / Fake.Two-2\n- root / Fake.One-1")
    assert r["text"] == "Utenti:\n- root / [root_password]\n- root / [root_password2]\n- root / [root_password]"
    assert c["root_password"]["id"] != c["root_password2"]["id"] and r["warnings"] == []


def test_generic_host_prefixes_are_addresses():
    for p in ("32", "31"):
        r, c = gen(f"IP 10.0.0.4/{p} host")
        assert r["text"] == f"IP [ip]/[prefix:number={p}] host" and c["ip"]["required"]
    r, c = gen("net 10.0.0.0/30")
    assert c["network"]["value"] == "10.0.0.0/30"


def test_generic_server_address_becomes_a_server_variable():
    r, c = gen("ssh 10.0.0.9 now", servers=["pve1", "10.0.0.9"])
    assert c["host"]["type"] == "server" and "[host:@server=10.0.0.9]" in r["text"]


def test_generic_picked_value_never_swallows_code_or_variables():
    r, _ = gen("run `ls` on web1 now", extra=["run `ls` on web1"])
    assert r["text"] == "run `ls` on web1 now"
    r, _ = gen("check [srv:@server] daily", extra=["check [srv:@server] daily"])
    assert r["text"] == "check [srv:@server] daily"


def test_generic_overrides_need_real_booleans():
    _, c = gen("Storage: local-lvm")
    cid = c["storage"]["id"]
    r, c = gen("Storage: local-lvm", overrides={cid: {"use": "false", "default": "0"}})
    assert c["storage"]["use"] is True and c["storage"]["default"] is True and "[storage=local-lvm]" in r["text"]
    r, c = gen("Storage: local-lvm", overrides={cid: {"use": False}})
    assert r["text"] == "Storage: local-lvm"

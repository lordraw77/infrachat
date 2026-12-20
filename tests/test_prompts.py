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

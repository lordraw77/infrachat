"""The log lines of the calls to the model (llmlog): what is written at the info and at the debug level."""
import types

import pytest

import llmlog
import store

NS = types.SimpleNamespace


def reply(content="hello there", calls=None, usage=NS(prompt_tokens=120, completion_tokens=7), finish="stop"):
    msg = NS(content=content, tool_calls=calls)
    return NS(choices=[NS(message=msg, finish_reason=finish)], usage=usage)


def client(create, embed=None):
    inner = NS(chat=NS(completions=NS(create=create)), models=NS(list=lambda **kw: ["m1"]))
    if embed:
        inner.embeddings = NS(create=embed)
    return llmlog.wrap(inner, "ollama")


@pytest.fixture(autouse=True)
def masker(monkeypatch):
    monkeypatch.setattr(llmlog, "_masker", store.mask)
    monkeypatch.delenv("INFRACHAT_LOG_LEVEL", raising=False)


def ask_disks(llm):
    return llm.chat.completions.create(model="qwen3", messages=[
        {"role": "system", "content": "you are a helper"},
        {"role": "user", "content": "check the disks, password: hunter2"}], tools=[{}, {}])


def test_level(monkeypatch):
    assert llmlog.level() == "info" and not llmlog.debug()
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", " DEBUG ")
    assert llmlog.debug()
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", "chatty")
    assert llmlog.level() == "info"


def test_info_lines_without_content(capsys):
    calls = [NS(function=NS(name="disk_usage", arguments='{"host": "web1"}'))]
    resp = ask_disks(client(lambda **kw: reply(calls=calls)))
    assert resp.choices[0].message.content == "hello there"
    out = capsys.readouterr().out
    assert "llm → ask_disks · ollama/qwen3 · 2 messages, 50 chars, 2 tools" in out
    assert "finish stop · 120 in / 7 out tokens · 11 chars of text · tool calls: disk_usage" in out
    assert "hunter2" not in out and "check the disks" not in out and "hello there" not in out


def test_debug_previews_are_masked(capsys, monkeypatch):
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", "debug")
    calls = [NS(function=NS(name="disk_usage", arguments='{"host": "web1", "token": "abc"}'))]
    ask_disks(client(lambda **kw: reply(content="done, password=s3cret", calls=calls)))
    out = capsys.readouterr().out
    assert "system 16 chars · last user: 'check the disks, password: " + store.MASK in out
    assert "reply: 'done, password=" + store.MASK in out and "tool call disk_usage(" in out
    assert "hunter2" not in out and "s3cret" not in out


def test_no_masker_no_preview(capsys, monkeypatch):
    monkeypatch.setattr(llmlog, "_masker", None)
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", "debug")
    ask_disks(client(lambda **kw: reply()))
    out = capsys.readouterr().out
    assert "hunter2" not in out and "(preview not available)" in out


def test_errors_are_logged_and_raised(capsys):
    def boom(**kw):
        raise TimeoutError("read timed out")
    with pytest.raises(TimeoutError):
        ask_disks(client(boom))
    out = capsys.readouterr().out
    assert "llm ✗ ask_disks · after" in out and "TimeoutError: read timed out" in out


def test_stream_logged_when_it_ends(capsys):
    def chunk(text=None, finish=None, usage=None):
        return NS(choices=[NS(delta=NS(content=text, tool_calls=None), finish_reason=finish)], usage=usage)

    def create(**kw):
        return iter([chunk("hel"), chunk("lo"), chunk(finish="stop"), NS(choices=[], usage=NS(prompt_tokens=3, completion_tokens=2))])
    llm = client(create)
    stream = llm.chat.completions.create(model="m", messages=[], stream=True)
    assert "streamed" in capsys.readouterr().out
    assert "".join(c.choices[0].delta.content or "" for c in stream if c.choices) == "hello"
    out = capsys.readouterr().out
    assert "first text after" in out and "finish stop · 3 in / 2 out tokens · 5 chars of text" in out


def test_other_attributes_pass_through_and_wrap_once(capsys, monkeypatch):
    llm = client(lambda **kw: reply(), embed=lambda **kw: NS(data=[1, 2]))
    assert llm.models.list() == ["m1"] and llmlog.wrap(llm, "x") is llm
    assert llm.embeddings.create(model="e", input=["a", "b"]).data == [1, 2]
    assert "embeddings" not in capsys.readouterr().out      # info: embeddings are not logged
    monkeypatch.setenv("INFRACHAT_LOG_LEVEL", "debug")
    llm.embeddings.create(model="e", input=["a", "b"])
    out = capsys.readouterr().out
    assert "embeddings of 2 texts" in out and "2 vectors" in out


def test_build_client_is_logged(monkeypatch):
    import mcp_agent
    monkeypatch.setenv("OLLAMA_MODEL", "tiny")
    llm, model = mcp_agent.build_client("ollama")
    assert isinstance(llm, llmlog.LoggedClient) and model == "tiny"

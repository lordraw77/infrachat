import threading
import time
import types

import pytest
from openai import BadRequestError

NS = types.SimpleNamespace


def chunk(content=None, tool_calls=None, usage=None, choices=True):
    delta = NS(content=content, tool_calls=tool_calls)
    return NS(choices=[NS(delta=delta)] if choices else [], usage=usage)


def tc(index, id=None, name=None, arguments=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=arguments))


def llm_returning(stream_factory, full=None, calls=None):
    def create(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        if kwargs.get("stream"):
            return stream_factory(kwargs)
        return full
    return NS(chat=NS(completions=NS(create=create)))


def bad_request():
    import httpx
    req = httpx.Request("POST", "http://x")
    return BadRequestError("nope", response=httpx.Response(400, request=req), body=None)


def run(sv, llm, on_token=lambda t: None, cancel=None):
    return sv.chat_completion(llm, {"model": "m", "messages": []}, cancel or threading.Event(), on_token)


def test_text_is_streamed_and_assembled(sv):
    usage = NS(prompt_tokens=7, completion_tokens=3)
    llm = llm_returning(lambda k: iter([chunk("Hel"), chunk("lo"), chunk(None, choices=False, usage=usage)]))
    seen = []
    resp = run(sv, llm, seen.append)
    assert seen == ["Hel", "lo"]
    assert resp.choices[0].message.content == "Hello" and resp.choices[0].message.tool_calls is None
    assert resp.usage.prompt_tokens == 7


def test_tool_call_fragments_are_assembled(sv):
    llm = llm_returning(lambda k: iter([
        chunk(tool_calls=[tc(0, "c1", "list_", '{"a"')]),
        chunk(tool_calls=[tc(0, None, "vms", ': 1}')]),
    ]))
    calls = run(sv, llm).choices[0].message.tool_calls
    assert len(calls) == 1 and calls[0].id == "c1"
    assert calls[0].function.name == "list_vms" and calls[0].function.arguments == '{"a": 1}'


def test_parallel_tool_calls_even_when_the_server_reuses_index_0(sv):
    llm = llm_returning(lambda k: iter([
        chunk(tool_calls=[tc(0, "c1", "a", "{}")]),
        chunk(tool_calls=[tc(0, "c2", "b", "{}")]),
    ]))
    calls = run(sv, llm).choices[0].message.tool_calls
    assert [(c.id, c.function.name) for c in calls] == [("c1", "a"), ("c2", "b")]


def test_falls_back_to_a_plain_request_when_streaming_is_rejected(sv):
    full = NS(choices=[NS(message=NS(content="plain", tool_calls=None))], usage=None)

    def refuse(kwargs):
        raise bad_request()

    seen = []
    resp = run(sv, llm_returning(refuse, full=full, calls=seen))
    assert resp.choices[0].message.content == "plain"
    assert [bool(c.get("stream")) for c in seen] == [True, True, False]  # with usage, without, plain


def test_other_errors_are_not_swallowed(sv):
    def boom(kwargs):
        raise RuntimeError("401")

    with pytest.raises(RuntimeError, match="401"):
        run(sv, llm_returning(boom))


def test_streaming_can_be_disabled(sv, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    full = NS(choices=[NS(message=NS(content="plain", tool_calls=None))], usage=None)
    seen = []
    resp = run(sv, llm_returning(lambda k: iter([]), full=full, calls=seen))
    assert resp.choices[0].message.content == "plain" and not seen[0].get("stream")


def test_cancel_stops_a_slow_stream(sv):
    def slow(kwargs):
        yield chunk("a")
        time.sleep(8)
        yield chunk("b")

    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    start = time.time()
    with pytest.raises(sv.Cancelled):
        run(sv, llm_returning(slow), cancel=cancel)
    assert time.time() - start < 3


def test_events_stream_tokens_then_answer(sv, agent, monkeypatch):
    monkeypatch.setattr(agent, "route_request", lambda *a, **k: ["proxmox"])
    sv.S.llm = llm_returning(lambda k: iter([chunk("Hi "), chunk("there")]))
    sv.S.model, sv.S.available = "m", ["proxmox"]
    events = []
    sv.run_turn_events("s", "hello", lambda e, d: events.append((e, d)))
    assert [e for e, _ in events] == ["route", "token", "token", "llm", "answer", "done"]
    assert dict(events)["answer"] == {"text": "Hi there"}

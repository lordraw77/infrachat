"""Log lines for every call to a model provider, and the log level.

Every client made by `mcp_agent.build_client` is wrapped by `wrap`: each `chat.completions.create` writes one line
when it is sent (who asked, provider and model, messages, characters, tools, streamed or not) and one when the reply
arrives (seconds, finish reason, tokens, characters of text, tool calls) or fails. With INFRACHAT_LOG_LEVEL=debug the
lines also carry a short preview of the last message and of the reply, the arguments of the tool calls and the
embedding calls; the previews go through the masker set with `set_masker` (no masker: no previews).
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable, Optional

LEVELS = ("info", "debug")
PREVIEW = 300

_masker: Optional[Callable[[str], str]] = None
# frames of these modules are never "who asked": the wrapper itself, the OpenAI SDK, its HTTP stack, threads
_SKIP = ("llmlog", "openai", "httpx", "httpcore", "anyio", "threading", "concurrent", "asyncio", "nvidia_ratelimit")
# inner helpers named after what they do, not after who asked: the enclosing function is shown instead
_GENERIC = ("worker", "target", "fn", "call", "run", "work")


def level() -> str:
    """INFRACHAT_LOG_LEVEL: `info` (default) or `debug`. Read on every call, so the settings page applies it at once."""
    v = os.getenv("INFRACHAT_LOG_LEVEL", "").strip().lower()
    return v if v in LEVELS else "info"


def debug() -> bool:
    return level() == "debug"


def log(msg: str) -> None:
    """Timestamped line on stdout (docker logs), flushed immediately."""
    print(f"{time.strftime('%H:%M:%S')} [infrachat] {msg}", flush=True)


def set_masker(fn: Callable[[str], str]) -> None:
    """The function that hides passwords, tokens and keys in the previews of the debug level."""
    global _masker
    _masker = fn


def size(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def preview(text: Any, limit: int = PREVIEW) -> str:
    """One line, masked and cut: for the debug level only. Without a masker nothing is shown."""
    if _masker is None:
        return "(preview not available)"
    s = " ".join(str(text or "").split())
    s = _masker(s)
    return repr(s if len(s) <= limit else s[:limit] + f"… (+{len(s) - limit} chars)")


def caller() -> str:
    """The function of InfraChat that made the call (`prompts_generate`, `chat_completion`, `route`…)."""
    f = sys._getframe(1)
    while f is not None:
        mod = f.f_globals.get("__name__", "")
        if not mod.split(".")[0] in _SKIP:
            name = getattr(f.f_code, "co_qualname", f.f_code.co_name)
            parts = [p for p in name.split(".") if p not in ("<locals>", "<lambda>")]
            while len(parts) > 1 and parts[-1] in _GENERIC:
                parts.pop()
            if parts:
                return ".".join(parts)
        f = f.f_back
    return "?"


def _text(content: Any) -> str:
    if isinstance(content, list):   # multimodal parts
        return " ".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
    return str(content or "")


def _describe_request(kw: dict) -> str:
    msgs = kw.get("messages") or []
    chars = sum(len(_text(m.get("content"))) for m in msgs if isinstance(m, dict))
    tools = len(kw.get("tools") or [])
    return (f"{len(msgs)} messages, {size(chars)} chars" + (f", {tools} tools" if tools else "")
            + (", streamed" if kw.get("stream") else ""))


def _debug_request(who: str, kw: dict) -> None:
    msgs = [m for m in kw.get("messages") or [] if isinstance(m, dict)]
    system = sum(len(_text(m.get("content"))) for m in msgs if m.get("role") == "system")
    last = msgs[-1] if msgs else {}
    log(f"llm   {who} · system {size(system)} chars · last {last.get('role', '-')}: {preview(_text(last.get('content')))}")


def _usage(u: Any) -> str:
    if u is None:
        return "tokens not reported"
    return f"{getattr(u, 'prompt_tokens', '?')} in / {getattr(u, 'completion_tokens', '?')} out tokens"


def _log_reply(who: str, t0: float, text: str, calls: list[tuple[str, str]], finish: Any, usage: Any) -> None:
    names = ", ".join(n for n, _ in calls)
    log(f"llm ← {who} · {time.monotonic() - t0:.1f}s · finish {finish or '-'} · {_usage(usage)} · "
        f"{size(len(text))} chars of text" + (f" · tool calls: {names}" if names else ""))
    if debug():
        if text:
            log(f"llm   {who} · reply: {preview(text)}")
        for name, args in calls:
            log(f"llm   {who} · tool call {name}({preview(args, 200)})")


def _log_error(who: str, t0: float, exc: BaseException) -> None:
    log(f"llm ✗ {who} · after {time.monotonic() - t0:.1f}s · {type(exc).__name__}: {str(exc)[:300]}")


class _Stream:
    """The provider's stream, passed through chunk by chunk; the reply line is written when it ends."""

    def __init__(self, stream: Any, who: str, t0: float) -> None:
        self._stream, self._it, self._who, self._t0 = stream, iter(stream), who, t0
        self._parts: list[str] = []
        self._calls: dict[int, list[str]] = {}
        self._finish: Any = None
        self._usage: Any = None
        self._first: Optional[float] = None
        self._done = False

    def __iter__(self) -> "_Stream":
        return self

    def __next__(self) -> Any:
        try:
            chunk = next(self._it)
        except StopIteration:
            self._end()
            raise
        except Exception as exc:
            if not self._done:
                self._done = True
                _log_error(self._who, self._t0, exc)
            raise
        self._see(chunk)
        return chunk

    def _see(self, chunk: Any) -> None:
        if getattr(chunk, "usage", None):
            self._usage = chunk.usage
        for ch in getattr(chunk, "choices", None) or []:
            if getattr(ch, "finish_reason", None):
                self._finish = ch.finish_reason
            delta = getattr(ch, "delta", None)
            if delta is None:
                continue
            if getattr(delta, "content", None):
                if self._first is None:
                    self._first = time.monotonic() - self._t0
                self._parts.append(delta.content)
            for i, tc in enumerate(getattr(delta, "tool_calls", None) or []):
                idx = tc.index if getattr(tc, "index", None) is not None else i
                slot = self._calls.setdefault(idx, ["", ""])
                fn = getattr(tc, "function", None)
                if fn is not None:
                    slot[0] += getattr(fn, "name", None) or ""
                    slot[1] += getattr(fn, "arguments", None) or ""

    def _end(self) -> None:
        if self._done:
            return
        self._done = True
        if self._first is not None:
            log(f"llm   {self._who} · first text after {self._first:.1f}s")
        _log_reply(self._who, self._t0, "".join(self._parts), [(n, a) for n, a in self._calls.values()],
                   self._finish, self._usage)

    def close(self) -> None:
        if not self._done:
            self._done = True
            log(f"llm ← {self._who} · stream closed by InfraChat after {time.monotonic() - self._t0:.1f}s")
        close = getattr(self._stream, "close", None)
        if close:
            close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _Completions:
    def __init__(self, inner: Any, label: str) -> None:
        self._inner, self._label = inner, label

    def create(self, **kw: Any) -> Any:
        who = caller()
        model = kw.get("model", "?")
        log(f"llm → {who} · {self._label}/{model} · {_describe_request(kw)}")
        if debug():
            _debug_request(who, kw)
        t0 = time.monotonic()
        try:
            resp = self._inner.create(**kw)
        except Exception as exc:
            _log_error(who, t0, exc)
            raise
        if kw.get("stream"):
            return _Stream(resp, who, t0)
        choice = (getattr(resp, "choices", None) or [None])[0]
        msg = getattr(choice, "message", None)
        calls = [(getattr(c.function, "name", "?"), getattr(c.function, "arguments", "") or "")
                 for c in (getattr(msg, "tool_calls", None) or [])]
        _log_reply(who, t0, _text(getattr(msg, "content", "")), calls, getattr(choice, "finish_reason", None),
                   getattr(resp, "usage", None))
        return resp

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _Chat:
    def __init__(self, inner: Any, label: str) -> None:
        self._inner = inner
        self.completions = _Completions(inner.completions, label)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _Embeddings:
    def __init__(self, inner: Any, label: str) -> None:
        self._inner, self._label = inner, label

    def create(self, **kw: Any) -> Any:
        if not debug():
            return self._inner.create(**kw)
        who, t0 = caller(), time.monotonic()
        texts = kw.get("input")
        n = len(texts) if isinstance(texts, list) else 1
        log(f"llm → {who} · {self._label}/{kw.get('model', '?')} · embeddings of {n} texts")
        try:
            resp = self._inner.create(**kw)
        except Exception as exc:
            _log_error(who, t0, exc)
            raise
        log(f"llm ← {who} · {time.monotonic() - t0:.1f}s · {len(getattr(resp, 'data', None) or [])} vectors")
        return resp

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class LoggedClient:
    """An OpenAI-compatible client whose chat completions (and, at the debug level, embeddings) are logged."""

    def __init__(self, inner: Any, label: str) -> None:
        self._inner = inner
        self.chat = _Chat(inner.chat, label)
        if hasattr(inner, "embeddings"):
            self.embeddings = _Embeddings(inner.embeddings, label)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def wrap(client: Any, label: str) -> Any:
    """`client` with its calls logged; `label` names the provider in the lines."""
    if isinstance(client, LoggedClient):
        return client
    return LoggedClient(client, label)

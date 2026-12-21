#!/usr/bin/env python3
"""InfraChat web GUI (Angular + FastAPI) for mcp_agent.py.

LLM provider: Ollama (loopback / private LAN hosts only) or NVIDIA (cloud API,
NVIDIA_API_KEY in .env). There is no access token: on a LAN, protect the port at the
network / reverse-proxy level.

Usage:
    python3 server.py [--host 127.0.0.1] [--port 8765] [--provider ollama|nvidia] [--model MODEL] [--debug]
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import secrets
import shutil
import hashlib
import importlib.util
import ipaddress
import json
import os
import queue
import re
import socket
import sys
import threading
import time
import types
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
import uvicorn
from openai import BadRequestError, UnprocessableEntityError

import cache
import config_store as cfg
import directory
import attachments
import memory
import hosts
import reports
import web
import prompts
import store
import llmlog

HERE = Path(__file__).resolve().parent
AGENT_PATH = HERE / "mcp_agent.py"
# Angular build: in ./static inside the Docker image, in frontend/dist during development.
STATIC_DIR = Path(os.getenv("INFRACHAT_STATIC") or next(
    (p for p in (HERE / "static", HERE / "frontend/dist/frontend/browser") if (p / "index.html").is_file()),
    HERE / "static"))
def _read_version() -> str:
    """Release version, single source of truth: the VERSION file (copied into the Docker image)."""
    try:
        return (HERE / "VERSION").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


VERSION = _read_version()
DATA_DIR = Path(os.getenv("INFRACHAT_DATA") or HERE / "data")
CHATS_DIR = DATA_DIR / "chats"
UPLOADS_DIR = DATA_DIR / "uploads"
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Load the agent by path (avoids shadowing on the import path).
_spec = importlib.util.spec_from_file_location("mcp_agent_core", AGENT_PATH)
agent = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["mcp_agent_core"] = agent
_spec.loader.exec_module(agent)  # type: ignore[union-attr]


# ── "Local only" constraint ─────────────────────────────────────────────────────
def _is_local_addr(host: str) -> bool:
    """True if host is loopback or a private network (RFC1918/link-local/ULA)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not (ip.is_loopback or ip.is_private or ip.is_link_local):
            return False
    return bool(infos)


def ollama_base() -> str:
    base = agent._first(f"{agent.P}_OLLAMA_HOST", "UXMCP_OLLAMA_BASE_URL", default="http://localhost:11434")
    return base.rstrip("/").removesuffix("/v1")


def assert_local_ollama() -> str:
    base = ollama_base()
    u = urlparse(base)
    if u.scheme not in ("http", "https") or not u.hostname or not _is_local_addr(u.hostname):
        raise SystemExit(f"[error] Ollama host '{base}' is not local/private: refusing (strict local mode).")
    return base


# ── Application state ─────────────────────────────────────────────────────────
class Gate:
    """Chat turns of different users run concurrently; a configuration change needs the agent idle.

    `enter()`/`leave()` bracket a turn, `acquire()`/`release()` an exclusive section (same call
    shape as a Lock, so the configuration code stays unchanged)."""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self.active = 0
        self.exclusive = False

    def enter(self) -> bool:
        with self._mu:
            if self.exclusive:
                return False
            self.active += 1
            return True

    def leave(self) -> None:
        with self._mu:
            self.active = max(0, self.active - 1)

    def acquire(self, blocking: bool = False) -> bool:
        with self._mu:
            if self.exclusive or self.active:
                return False
            self.exclusive = True
            return True

    def release(self) -> None:
        with self._mu:
            self.exclusive = False


class Turn:
    """A chat request in progress. The worker thread publishes its events here; the browser that sent
    it and any browser that re-attaches later (after a page change or reload) read them from a queue."""

    def __init__(self, user: str, cancel: threading.Event) -> None:
        self.user, self.cancel = user, cancel
        self.mu = threading.Lock()
        self.subs: list[queue.Queue] = []
        self.live = ""            # answer text streamed so far (not yet a saved event)
        self.started = time.time()
        self.approval: Optional[dict] = None   # the tool call waiting for the user: {id, ev, decision, by}
        self.approve_all = False               # ASK mode: "approve all" for the rest of this request

    def publish(self, ev: str, data: dict) -> None:
        """Call with `mu` held."""
        if ev == "token":
            self.live += data["text"]
        elif ev in ("answer", "tool_call", "stopped", "error"):
            self.live = ""
        for q in self.subs:
            q.put((ev, data))

    def finish(self) -> None:
        with self.mu:
            for q in self.subs:
                q.put(None)

    def subscribe(self, snapshot=None):
        """Register a reader; `snapshot()` runs under the lock so that nothing is missed or repeated."""
        q: queue.Queue = queue.Queue()
        with self.mu:
            snap = snapshot() if snapshot else None
            self.subs.append(q)
        return q, snap

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.mu:
            if q in self.subs:
                self.subs.remove(q)


class State:
    def __init__(self) -> None:
        self.llm: Any = None
        self.model = ""
        self.registry = agent.ToolRegistry()
        self.available: list[str] = []
        self.sessions: dict[str, list[dict]] = {}
        self.turn_lock = Gate()             # many chat turns at once, or one configuration change alone
        self.cancel = threading.Event()     # legacy global stop (single-user / tests)
        self.turns: dict[str, Turn] = {}    # chat id -> request in progress
        self.owners: dict[str, str] = {}    # chat id -> user
        self.mcp_errors: dict[str, str] = {}
        self.events: dict[str, list] = {}   # session -> UI events (to rebuild the history)
        self.provider = "ollama"
        self.base = ""


S = State()

# ── Request context, authentication helpers and audit ─────────────────────────────
COOKIE = "infrachat_session"
LOCAL_USER = "local"          # the single implicit user when authentication is off
PUBLIC_PATHS = {"/api/auth/config", "/api/auth/login", "/api/auth/register"}
CTX: contextvars.ContextVar[dict] = contextvars.ContextVar("infrachat_ctx", default={})


def auth_enabled() -> bool:
    return directory.enabled()


def session_ttl() -> float:
    raw = os.getenv("INFRACHAT_SESSION_MINUTES", "")
    if raw.isdigit() and int(raw) > 0:
        return int(raw) * 60.0
    legacy = os.getenv("INFRACHAT_SESSION_HOURS", "")      # pre-1.6.1 name, kept so existing .env files still work
    return (int(legacy) if legacy.isdigit() and int(legacy) > 0 else 12) * 3600.0


def registration_allowed() -> bool:
    return os.getenv("INFRACHAT_ALLOW_REGISTRATION", "1").strip().lower() not in ("0", "false", "no", "off")


def current_user() -> str:
    return CTX.get().get("user", "")


def audit(category: str, action: str, **kw: Any) -> None:
    """Append an audit event attributed to the current request (user, address, browser, session)."""
    c = CTX.get()
    for ctx_key, field in (("user", "user"), ("ip", "ip"), ("ua", "ua"), ("sid", "session")):
        kw.setdefault(field, c.get(ctx_key, ""))
    store.STORE.audit(category, action, **kw)


def _config_changed(changes: list) -> None:
    """Every change that reaches .env is audited with old and new values (secrets are not shown)."""
    for name, old, new in changes:
        secret = bool(store._SECRET_KEY.search(name))
        if secret:
            detail = {"secret": True, "action": "removed" if new is None else ("set" if old is None else "changed")}
        else:
            show = lambda v: _mask_url(v) if v and "://" in v else v  # noqa: E731
            detail = {"old": show(old), "new": show(new)}
        audit("config", "change", target=name, detail=detail)


cfg.CHANGE_HOOK = _config_changed


class Limiter:
    """Sliding-window counter, in memory (login throttling)."""

    def __init__(self) -> None:
        self.hits: dict[str, list[float]] = {}
        self.mu = threading.Lock()

    def count(self, key: str, window: float) -> int:
        now = time.time()
        with self.mu:
            xs = [t for t in self.hits.get(key, []) if now - t < window]
            self.hits[key] = xs
            return len(xs)

    def add(self, key: str) -> None:
        with self.mu:
            self.hits.setdefault(key, []).append(time.time())

    def clear(self, key: str) -> None:
        with self.mu:
            self.hits.pop(key, None)


LOGIN_FAILS = Limiter()
REGISTRATIONS = Limiter()


def client_ip(request: Request) -> str:
    if os.getenv("INFRACHAT_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"):
        fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if fwd:
            return fwd
    return request.client.host if request.client else ""


def ollama_models() -> list[str]:
    try:
        # Ollama is always local (verified): never go through a proxy, regardless of NO_PROXY.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{S.base}/api/tags", timeout=3) as r:
            return sorted(m["name"] for m in json.load(r).get("models", []))
    except Exception:  # noqa: BLE001
        return []


MODELS_TTL = 60  # seconds: /api/status is polled often and listing models can be slow


def list_models() -> list[str]:
    return provider_models(S.provider)


def provider_models(provider: str) -> list[str]:
    """Models a provider offers (cached for MODELS_TTL; [] when it cannot be listed)."""
    active = provider == S.provider and S.llm is not None
    key = cache.make_key("models", provider, S.base if provider == "ollama" else "", os.getenv("OPENAI_BASE_URL", ""),
                         id(S.llm) if active else 0)
    cached = cache.CACHE.get(key)
    if cached:
        return json.loads(cached)
    if provider == "ollama":
        models = ollama_models()
    else:
        try:
            llm = S.llm if active else agent.build_client(provider)[0]
            models = sorted(m.id for m in llm.models.list(timeout=30))
        except Exception:  # noqa: BLE001
            models = []
    if models:  # never cache a failure
        cache.CACHE.set(key, json.dumps(models), ttl=MODELS_TTL)
    return models


_CUSTOM_RE = re.compile(r"^INFRACHAT_PROVIDER_([A-Z0-9]+)_BASE_URL$")
_NAME_RE = re.compile(r"^[a-z][a-z0-9]{1,19}$")
BUILTIN = {k: dict(v) for k, v in agent.PROVIDERS.items()}


def key_vars(name: str) -> tuple[str, ...]:
    n = name.upper()
    return (f"{agent.P}_{n}_API_KEY", f"UXMCP_{n}_API_KEY", f"{n}_API_KEY")


def key_set(name: str) -> bool:
    return bool(agent._first(*key_vars(name)))


def load_custom_providers() -> None:
    """Register the OpenAI-compatible providers defined in .env into agent.PROVIDERS."""
    for k in [k for k in agent.PROVIDERS if k not in BUILTIN]:
        del agent.PROVIDERS[k]
    for var, url in os.environ.items():
        m = _CUSTOM_RE.match(var)
        if m and url:
            agent.PROVIDERS[m.group(1).lower()] = {"base_url": url, "model": os.getenv(f"INFRACHAT_PROVIDER_{m.group(1)}_DEFAULT_MODEL", "")}


def provider_names() -> list[str]:
    """Selectable providers: ollama plus those with a configured API key."""
    return ["ollama"] + [p for p in agent.PROVIDERS if p not in ("ollama", "cloudflare") and key_set(p)]


def use_provider(provider: str) -> None:
    """Build the LLM client for the chosen provider and set the default model."""
    if provider == "ollama":
        S.base = assert_local_ollama()
        os.environ[f"{agent.P}_OLLAMA_HOST"] = S.base
    S.llm, S.model = agent.build_client(provider)
    if not S.model:
        raise ValueError(f"no model configured for {provider}")
    S.provider = provider


# ── Long-term memory ───────────────────────────────────────────────────────────
def memory_enabled() -> bool:
    return os.getenv("INFRACHAT_MEMORY", "1").strip().lower() not in ("0", "false", "no", "off")


def memory_provider() -> str:
    return os.getenv("INFRACHAT_MEMORY_PROVIDER", "").strip() or S.provider


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(name, "").strip()
    return min(max(int(raw), lo), hi) if raw.isdigit() else default


MEMORY_FACTS_RANGE, MEMORY_CHARS_RANGE = (1, 1000), (500, 200000)


def memory_limits() -> tuple[int, int]:
    """Facts and characters of memory given to the model per request: INFRACHAT_MEMORY_FACTS / _CHARS."""
    return (_env_int("INFRACHAT_MEMORY_FACTS", memory.MAX_INJECT_FACTS, *MEMORY_FACTS_RANGE),
            _env_int("INFRACHAT_MEMORY_CHARS", memory.MAX_INJECT_CHARS, *MEMORY_CHARS_RANGE))


def memory_embedder() -> Optional[memory.Embedder]:
    """Embedding model that matches recipes and documents by meaning (INFRACHAT_MEMORY_EMBED_MODEL, on the memory
    provider). None when not configured: words alone are matched."""
    model = os.getenv("INFRACHAT_MEMORY_EMBED_MODEL", "").strip()
    if not model:
        return None
    try:
        llm, _ = memory_client()
    except Exception as exc:  # noqa: BLE001
        log(f"memory: no client for embeddings: {type(exc).__name__}: {exc}")
        return None

    def embed(texts: list[str]) -> list[list[float]]:
        resp = llm.embeddings.create(model=model, input=texts, timeout=15)
        return [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
    return model, embed


# Per-user preferences (Configuration › My preferences): chat mode, confirmation of destructive actions,
# browser notification when a request ends.
PREF_DEFAULTS: dict[str, Any] = {"mode": "auto", "confirm_destructive": True, "notify": True}
APPROVAL_TIMEOUT = 3600   # seconds an action waits for the user's decision before it is denied


def user_prefs(user: str) -> dict:
    saved = store.STORE.get_prefs(user or "")
    out = dict(PREF_DEFAULTS)
    for k, v in saved.items():
        if k in out and type(v) is type(out[k]):
            out[k] = v
    if out["mode"] not in agent.MODES:
        out["mode"] = PREF_DEFAULTS["mode"]
    return out


HISTORY_RANGE = (4000, 2000000)


def history_chars() -> int:
    """Characters of conversation sent to the chat model per call (INFRACHAT_HISTORY_CHARS). Default: 40 000 with
    Ollama (local models have a small context), 300 000 otherwise."""
    raw = os.getenv("INFRACHAT_HISTORY_CHARS", "").strip()
    if raw.isdigit():
        return min(max(int(raw), HISTORY_RANGE[0]), HISTORY_RANGE[1])
    return 40000 if S.provider == "ollama" else 300000


def memory_chunk() -> int:
    """Transcript characters per extraction call. Local models usually have a small context (Ollama: 4096
    tokens by default), so they get smaller pieces. INFRACHAT_MEMORY_CHUNK overrides it."""
    raw = os.getenv("INFRACHAT_MEMORY_CHUNK", "").strip()
    if raw.isdigit() and int(raw) >= 2000:
        return int(raw)
    return 8000 if memory_provider() == "ollama" else 24000


def memory_client() -> tuple[Any, str]:
    """Client and model that extract facts: INFRACHAT_MEMORY_PROVIDER / _MODEL, default the chat ones."""
    provider = memory_provider()
    model = os.getenv("INFRACHAT_MEMORY_MODEL", "").strip()
    if provider == S.provider and S.llm is not None:
        return S.llm, model or S.model
    if provider == "ollama":
        assert_local_ollama()
    llm, default = agent.build_client(provider)
    return llm, model or default


# ── Attachments ──────────────────────────────────────────────────────────────
def attach_chars() -> int:
    """Characters of attached files given to the chat model per message. Local models usually have a small
    context (Ollama: 4096 tokens by default). INFRACHAT_ATTACH_CHARS overrides it."""
    raw = os.getenv("INFRACHAT_ATTACH_CHARS", "").strip()
    if raw.isdigit() and int(raw) >= 1000:
        return int(raw)
    return 8000 if S.provider == "ollama" else 60000


def vision_choice() -> tuple[str, str]:
    """(provider, model) that reads images: INFRACHAT_VISION_PROVIDER / _MODEL. Unset: the chat model when its
    name says it sees images, else a vision model installed in Ollama (qwen3-vl, llava, gemma3...), else the chat model."""
    provider = os.getenv("INFRACHAT_VISION_PROVIDER", "").strip()
    model = os.getenv("INFRACHAT_VISION_MODEL", "").strip()
    if provider or model:
        return provider or S.provider, model
    if attachments.VISION_HINT.search(S.model or ""):
        return S.provider, S.model
    if S.provider == "ollama":
        seen = next((m for m in provider_models("ollama") if attachments.VISION_HINT.search(m)), "")
        if seen:
            return "ollama", seen
    return S.provider, S.model


def _safe_vision_choice() -> tuple[str, str]:
    try:
        return vision_choice()
    except Exception:  # noqa: BLE001
        return S.provider, S.model


def vision_client() -> tuple[Any, str]:
    provider, model = vision_choice()
    if provider == S.provider and S.llm is not None:
        return S.llm, model or S.model
    if provider == "ollama":
        assert_local_ollama()
    llm, default = agent.build_client(provider)
    return llm, model or default


MEMORY_TOOLS = [{"type": "function", "function": {**t["function"], "parameters": agent.with_purpose(t["function"]["parameters"])[0]}}
                for t in memory.TOOLS]
HOST_TOOL = {"type": "function", "function": {**hosts.TOOL["function"],
                                              "parameters": agent.with_purpose(hosts.TOOL["function"]["parameters"])[0]}}
LEARNER = memory.Learner(
    memory.MEMORY, memory_client, lambda sid: load_chat(sid), timeout=lambda: agent.llm_timeout(), log=lambda m: log(m),
    chunk_chars=memory_chunk,
    # thinking models (qwen3...) would spend minutes reasoning: Ollama accepts turning it off
    extra=lambda: {"reasoning_effort": "none"} if memory_provider() == "ollama" else {},
    # a local Ollama serves one request at a time on modest hardware: let the chats go first
    busy=lambda: bool(S.turns) and memory_provider() == "ollama" and S.provider == "ollama")


def memory_backfill() -> int:
    """Queue every saved chat with messages the memory has not read yet (oldest first). Returns how many."""
    if not memory_enabled() or not CHATS_DIR.is_dir():
        return 0
    n = 0
    for f in sorted(CHATS_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            sid = d["id"]
            if sid not in S.turns and len(d.get("history") or []) > memory.MEMORY.scanned(sid):
                LEARNER.enqueue(sid)
                n += 1
        except (OSError, ValueError, KeyError):
            continue
    if n:
        log(f"memory: {n} chats queued for extraction (facts, recipes, documents)")
    return n


# ── Chat history (on disk) ───────────────────────────────────────────────────
def _chat_file(sid: str) -> Path:
    if not _SID_RE.match(sid):
        raise ValueError("invalid chat id")
    return CHATS_DIR / f"{sid}.json"


def load_chat(sid: str) -> dict | None:
    try:
        return json.loads(_chat_file(sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_chat(sid: str) -> None:
    events = S.events.get(sid)
    if not events:
        return
    first = next((d["text"] for ev, d in events if ev == "user"), "New chat")
    CHATS_DIR.mkdir(parents=True, exist_ok=True)
    f = _chat_file(sid)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "id": sid, "title": first.strip().replace("\n", " ")[:80], "updated": time.time(),
        "owner": S.owners.get(sid, ""), "history": S.sessions.get(sid, []), "events": events,
    }, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


class ChatForbidden(Exception):
    """The chat belongs to another user."""


def claim_chat(sid: str, user: str) -> None:
    """Make `user` the owner of a new chat, or check that they own an existing one.
    With authentication off there is one implicit user and nothing to check."""
    if not auth_enabled():
        return
    owner = S.owners.get(sid)
    if owner is None:
        saved = load_chat(sid)
        owner = (saved or {}).get("owner") or ""
        if saved is not None and not owner:
            raise ChatForbidden  # a chat without an owner is never handed out after the migration
        if owner:
            S.owners[sid] = owner
    if owner and owner != user:
        raise ChatForbidden
    S.owners[sid] = user


def ensure_loaded(sid: str) -> list[dict]:
    """LLM history of the chat: from memory or, after a restart, from disk."""
    if sid not in S.sessions:
        saved = load_chat(sid) or {}
        S.sessions[sid] = saved.get("history", [])
        S.events[sid] = saved.get("events", [])
    return S.sessions[sid]


# ── Agent turn with events ───────────────────────────────────────────────────
class Cancelled(Exception):
    """Raised when the user pressed Stop while a slow call was in flight."""


def run_cancellable(fn, cancel: threading.Event, poll: float = 0.25):
    """Run fn() in a helper thread and return its result, but give up as soon as `cancel` is set.

    A blocking LLM request or MCP call cannot be killed, so on cancel the helper thread is simply
    abandoned: it finishes in the background and its result is discarded."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    while t.is_alive():
        t.join(poll)
        if cancel.is_set():
            raise Cancelled
    if "error" in box:
        raise box["error"]
    return box["result"]


def log(msg: str) -> None:
    """Timestamped line on stdout (docker logs), flushed immediately."""
    llmlog.log(msg)


llmlog.set_masker(store.mask)   # the previews of the debug level never show passwords, tokens or keys


def streaming_enabled() -> bool:
    """Token streaming is on by default; INFRACHAT_STREAMING=0 turns it off (Configuration → General)."""
    return os.getenv("INFRACHAT_STREAMING", "1").strip().lower() not in ("0", "false", "no", "off")


def chat_completion(llm: Any, kwargs: dict, cancel: threading.Event, on_token) -> Any:
    """Run one chat completion, streaming the text deltas to `on_token` as they arrive.

    Returns an object shaped like a non-streaming response (`.choices[0].message` with `content`
    and `tool_calls`, plus `.usage`), so the agent loop does not care how it was produced. Raises
    Cancelled as soon as `cancel` is set. If the server rejects streaming (some do, especially
    together with tools) it transparently falls back to a plain request."""
    if not streaming_enabled():
        log("llm: streaming disabled (INFRACHAT_STREAMING=0), plain request")
        return run_cancellable(lambda: llm.chat.completions.create(**kwargs), cancel)

    t0 = time.monotonic()
    log(f"llm: streaming request to {kwargs.get('model')} ({len(kwargs.get('messages', []))} messages)")
    q: queue.Queue = queue.Queue()
    stop = threading.Event()

    def worker() -> None:
        try:
            try:
                stream = llm.chat.completions.create(stream=True, stream_options={"include_usage": True}, **kwargs)
            except (BadRequestError, UnprocessableEntityError) as exc:
                log(f"llm: stream_options rejected ({type(exc).__name__}: {str(exc)[:200]}), retrying without")
                try:  # some servers reject stream_options
                    stream = llm.chat.completions.create(stream=True, **kwargs)
                except (BadRequestError, UnprocessableEntityError) as exc2:  # streaming not supported at all
                    log(f"llm: streaming rejected ({type(exc2).__name__}: {str(exc2)[:200]}), falling back to plain request")
                    q.put(("full", llm.chat.completions.create(**kwargs)))
                    return
            for chunk in stream:
                if stop.is_set():
                    close = getattr(stream, "close", None)
                    if close:
                        close()
                    return
                q.put(("chunk", chunk))
            q.put(("end", None))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            q.put(("error", exc))

    threading.Thread(target=worker, daemon=True).start()

    parts: list[str] = []
    calls: list[dict] = []          # assembled tool calls, in order
    slots: dict[int, int] = {}      # delta index -> position in `calls`
    usage = None
    n_chunks = n_tokens = 0
    t_first: float | None = None
    while True:
        try:
            kind, val = q.get(timeout=0.25)
        except queue.Empty:
            kind, val = "idle", None
        if cancel.is_set():
            stop.set()
            raise Cancelled
        if kind == "idle":
            continue
        if kind == "error":
            log(f"llm: stream error after {time.monotonic() - t0:.1f}s: {type(val).__name__}: {val}")
            raise val
        if kind == "full":
            log(f"llm: plain response received after {time.monotonic() - t0:.1f}s (no streaming)")
            return val
        if kind == "end":
            break
        n_chunks += 1
        if getattr(val, "usage", None):
            usage = val.usage
        if not val.choices:
            continue
        delta = val.choices[0].delta
        if getattr(delta, "content", None):
            if t_first is None:
                t_first = time.monotonic() - t0
                log(f"llm: first token after {t_first:.1f}s")
            n_tokens += 1
            parts.append(delta.content)
            on_token(delta.content)
        for tc in getattr(delta, "tool_calls", None) or []:
            idx = tc.index if tc.index is not None else len(calls)
            fn = tc.function
            pos = slots.get(idx)
            # Some servers send every call with index 0: a new id means a new call.
            if pos is not None and tc.id and calls[pos]["id"] and tc.id != calls[pos]["id"]:
                pos = None
            if pos is None:
                slots[idx] = pos = len(calls)
                calls.append({"id": "", "name": "", "arguments": ""})
            if tc.id:
                calls[pos]["id"] = tc.id
            if fn is not None:
                calls[pos]["name"] += fn.name or ""
                calls[pos]["arguments"] += fn.arguments or ""

    log(f"llm: stream done in {time.monotonic() - t0:.1f}s — {n_chunks} chunks, {n_tokens} text deltas, "
        f"{len(calls)} tool calls" + ("" if n_tokens else " (no text deltas: the answer was not streamed)"))
    tool_calls = [types.SimpleNamespace(id=c["id"], type="function",
                                        function=types.SimpleNamespace(name=c["name"], arguments=c["arguments"]))
                  for c in calls] or None
    message = types.SimpleNamespace(content="".join(parts), tool_calls=tool_calls)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)], usage=usage)


def gate_tool(session: str, mode: str | None, confirm_destructive: bool, call_id: str, fn: str, shown: dict,
              why: str, emit, cancel: threading.Event) -> str:
    """Decide whether an infrastructure tool call may run: "" = run it, "cancel" = the user stopped the request,
    any other text = not run (the reason, given to the model as the tool result).

    PLAN: calls that change something are not run. ASK: every call waits for the user's approval (until "approve
    all"). Any mode: destructive calls wait for approval when the user asked for it (`confirm_destructive`)."""
    if mode == "plan":
        if hosts.is_change(fn, shown):
            where = ", ".join(hosts.hosts_of(shown)) or "the target"
            return (f"NOT RUN: PLAN mode is read-only and this call would change {where}. Do not try it in another "
                    "form: put it in the plan (exact command, host, risks, rollback) and go on with the analysis.")
        return ""
    destructive = hosts.is_destructive(fn, shown)
    turn = S.turns.get(session)
    ask = (mode == "ask" and not (turn and turn.approve_all)) or (destructive and confirm_destructive)
    if not ask:
        return ""
    if turn is None:   # nobody can answer (not a chat request)
        return "NOT RUN: this action needs the user's approval and nobody can give it here."
    ev = threading.Event()
    turn.approval = {"id": call_id, "ev": ev, "decision": None, "by": ""}
    emit("approval", {"id": call_id, "name": fn, "args": shown, "purpose": why, "destructive": destructive,
                      "mode": mode or "auto", "hosts": hosts.hosts_of(shown)})
    t0 = time.monotonic()
    while not ev.wait(0.5):
        if cancel.is_set():
            turn.approval = None
            return "cancel"
        if time.monotonic() - t0 > APPROVAL_TIMEOUT:
            turn.approval["decision"] = "timeout"
            break
    decision, by = turn.approval["decision"], turn.approval["by"]
    turn.approval = None
    emit("approval_result", {"id": call_id, "decision": decision, "by": by})
    if decision == "approve":
        return ""
    if decision == "timeout":
        return "NOT RUN: nobody approved this action within an hour. Stop here and say what is still to do."
    return ("NOT RUN: the user DENIED this action. Do not try it again in another form: propose an alternative, "
            "or stop and say what remains to do.")


def run_turn_events(session: str, user_input: str, emit, cancel: threading.Event | None = None,
                    route_text: str | None = None, mode: str | None = None, confirm_destructive: bool = True) -> None:
    """Equivalent of agent.run_turn, but emits events instead of printing.
    `cancel` is this turn's own stop event (the global one when not given)."""
    cancel = cancel or S.cancel
    history = ensure_loaded(session)
    start_len = len(history)
    t_start = time.perf_counter()
    in_tok = out_tok = 0

    def stopped() -> bool:
        if not cancel.is_set():
            return False
        del history[start_len + 1:]  # keep the question, discard partial messages (tool_calls without a response)
        emit("stopped", {"sec": round(time.perf_counter() - t_start, 2)})
        return True

    ctx, recent = agent.recent_context(history, S.registry)  # before adding the new question
    history.append({"role": "user", "content": user_input})
    llm, model, available = S.llm, S.model, S.available
    route_info: dict = {}
    try:
        domains = run_cancellable(
            lambda: agent.route_request(llm, model, route_text or user_input, available, ctx, recent, info=route_info), cancel)
    except Cancelled:
        stopped()
        return
    log(f"turn: routed to {domains}")
    emit("route", {"domains": domains, "via": route_info.get("via", "")})
    tools = S.registry.tools_for(domains)
    if "linux" in domains or "proxmox" in domains:
        tools = tools + [HOST_TOOL]
    prompt = agent.build_system_prompt(domains, mode, gate=confirm_destructive)
    internet = web.tools()   # web search, page reading, software versions: given whatever the routing, when turned on
    if internet:
        tools = tools + [{"type": "function", "function": {**t["function"], "parameters": agent.with_purpose(t["function"]["parameters"])[0]}}
                         for t in internet]
        prompt += "\n\n" + web.PROMPT
    turn = S.turns.get(session)
    user = turn.user if turn else current_user()
    if memory_enabled():
        said = [str(m.get("content") or "") for m in history[-7:] if m.get("role") == "user"]
        asked, latest = " ".join(said), (said[-1] if said else "")
        try:
            max_facts, max_chars = memory_limits()
            found: dict = {}
            facts = memory.MEMORY.relevant(user, asked, max_facts, max_chars, info=found, latest=latest)
            embedder = memory_embedder()
            recipes = memory.MEMORY.relevant_recipes(user, asked, latest=latest, embedder=embedder)
            docs = memory.MEMORY.relevant_documents(user, asked, {f["entity_id"] for f in facts}, latest=latest,
                                                    embedder=embedder)
            prompt += "\n\n" + memory.prompt_section(facts, recipes, docs)
            tools = tools + MEMORY_TOOLS
            if facts or recipes or docs:   # the list is shown (collapsed) in the chat: what the model was told
                emit("memory", {"facts": len(facts), "available": found.get("available", len(facts)),
                                "named_available": found.get("named_available", 0), "named_given": found.get("named_given", 0),
                                "items": [{"id": f["id"], "entity": f["entity"], "attribute": f["attribute"],
                                           "value": f["value"], "private": f["private"], "source": f["source"],
                                           "why": f.get("why", ""), "match": f.get("match", []), "stale": f["stale"],
                                           "updated": f["updated"]} for f in facts],
                                "recipes": [{"id": r["id"], "name": r["name"], "goal": r["goal"], "why": r.get("why", {})}
                                            for r in recipes],
                                "documents": [{"id": d["id"], "name": d["name"], "kind": d["kind"], "why": d.get("why", {})}
                                              for d in docs]})
        except Exception as exc:  # noqa: BLE001 - the memory must never break a chat
            log(f"memory: lookup failed: {type(exc).__name__}: {exc}")
    system = {"role": "system", "content": prompt}
    limit = agent.max_tool_rounds()
    rounds = 0

    while True:
        if stopped():
            return
        if rounds >= limit:
            emit("error", {"message": agent.tool_rounds_message(limit)})
            return
        t0 = time.perf_counter()
        # a lighter copy (old tool output cut, oldest requests dropped): `history` itself is saved whole
        sent, trimmed = agent.compact_history(history, max(history_chars() - len(prompt), 2000))
        if trimmed["shortened"] or trimmed["dropped"]:
            log(f"turn: history compacted: {trimmed['shortened']} tool results shortened, "
                f"{trimmed['dropped']} old messages left out")
        messages = [system] + sent
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "timeout": agent.llm_timeout()}
        if tools:
            kwargs.update(tools=tools, tool_choice="auto")
        try:
            resp = chat_completion(llm, kwargs, cancel, lambda text: emit("token", {"text": text}))
        except Cancelled:
            stopped()
            return
        if not resp.choices:
            raise RuntimeError(f"The model returned no choices: {getattr(resp, 'error', '')}")
        usage = resp.usage
        if usage:
            in_tok += usage.prompt_tokens
            out_tok += usage.completion_tokens
        emit("llm", {"sec": round(time.perf_counter() - t0, 2), "model": model, "provider": S.provider, "history": trimmed,
                     "round": rounds + 1, "prompt": usage.prompt_tokens if usage else None,
                     "completion": usage.completion_tokens if usage else None,
                     "tool_calls": len(getattr(resp.choices[0].message, "tool_calls", None) or [])})
        if stopped():
            return

        msg = resp.choices[0].message
        out = agent.assistant_msg(msg)
        history.append(out)
        if "tool_calls" not in out:
            emit("answer", {"text": msg.content or ""})
            emit("done", {"sec": round(time.perf_counter() - t_start, 2), "in": in_tok, "out": out_tok})
            return

        for tc in out["tool_calls"]:
            if stopped():
                return
            fn = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            if fn in web.TOOL_NAMES:
                args = args if isinstance(args, dict) else {}
                why = str(args.get(agent.PURPOSE) or "").strip()
                shown = {k: v for k, v in args.items() if k != agent.PURPOSE}
                call = lambda: web.call_tool(fn, shown)  # noqa: E731
            elif fn == "host_history":
                args = args if isinstance(args, dict) else {}
                why = str(args.get(agent.PURPOSE) or "").strip()
                shown = {k: v for k, v in args.items() if k != agent.PURPOSE}
                call = lambda: hosts.call_tool(store.STORE, shown)  # noqa: E731
            elif fn in memory.TOOL_NAMES:
                args = args if isinstance(args, dict) else {}
                why = str(args.get(agent.PURPOSE) or "").strip()
                shown = {k: v for k, v in args.items() if k != agent.PURPOSE}
                call = lambda: memory.call_tool(memory.MEMORY, fn, shown, user, session)  # noqa: E731
            else:
                why, shown = S.registry.split_purpose(fn, args)
                call = lambda: S.registry.call(fn, args)  # noqa: E731
                refusal = gate_tool(session, mode, confirm_destructive, tc["id"], fn, shown, why, emit, cancel)
                if refusal == "cancel":
                    stopped()
                    return
                if refusal:
                    emit("tool_call", {"id": tc["id"], "name": fn, "args": shown, "purpose": why})
                    emit("tool_result", {"id": tc["id"], "name": fn, "sec": 0, "result": refusal, "error": True,
                                         "blocked": True})
                    history.append({"role": "tool", "tool_call_id": tc["id"], "content": refusal})
                    continue
            log(f"tool: {fn} called" + (f" — {why}" if why else ""))
            if llmlog.debug():
                log(f"tool: {fn} arguments {llmlog.preview(json.dumps(shown, ensure_ascii=False, default=str), 500)}")
            emit("tool_call", {"id": tc["id"], "name": fn, "args": shown, "purpose": why})
            t1 = time.perf_counter()
            try:
                result = run_cancellable(call, cancel)
            except Cancelled:
                emit("tool_result", {"id": tc["id"], "name": fn, "sec": round(time.perf_counter() - t1, 2), "error": True,
                                     "result": "Cancelled by the user (the operation may still be running on the target)."})
                stopped()
                return
            log(f"tool: {fn} finished in {time.perf_counter() - t1:.1f}s, {llmlog.size(len(result))} chars"
                + (" (error)" if result.startswith('{"error"') else ""))
            if llmlog.debug():
                log(f"tool: {fn} result {llmlog.preview(result, 500)}")
            emit("tool_result", {"id": tc["id"], "name": fn, "sec": round(time.perf_counter() - t1, 2),
                                 "result": result, "error": result.startswith('{"error"')})
            history.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
        rounds += 1


# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="InfraChat", docs_url=None, redoc_url=None, openapi_url=None)

CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def normalize_origin(value: str) -> str:
    """'HTTPS://Chat.LAN/' -> 'https://chat.lan'. Raises ValueError if it is not a bare origin."""
    u = urlparse(value.strip())
    if u.scheme.lower() not in ("http", "https") or not u.netloc or u.path not in ("", "/") \
            or u.params or u.query or u.fragment or "@" in u.netloc:
        raise ValueError(f"invalid origin {value!r} (expected e.g. https://chat.example.com)")
    return f"{u.scheme.lower()}://{u.netloc.lower()}"


def allowed_origins() -> set[str]:
    """Extra origins accepted by the guard (INFRACHAT_ALLOWED_ORIGINS, comma/space separated)."""
    out = set()
    for part in re.split(r"[,\s]+", os.getenv("INFRACHAT_ALLOWED_ORIGINS", "")):
        if part:
            try:
                out.add(normalize_origin(part))
            except ValueError:
                continue
    return out


@app.middleware("http")
async def guard(request: Request, call_next):
    # Anti-CSRF / DNS-rebinding: the Origin, if present, must match the Host, or be explicitly
    # allowed (needed behind a reverse proxy that rewrites the Host header).
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.headers.get("host", ""):
        try:
            ok = normalize_origin(origin) in allowed_origins()
        except ValueError:
            ok = False
        if not ok:
            return JSONResponse({"error": "origin not allowed"}, status_code=403)
    # Authentication: every /api route except the public ones needs a valid session when it is enabled.
    ip, ua = client_ip(request), request.headers.get("user-agent", "")
    token = request.cookies.get(COOKIE, "")
    user, sid, slid = LOCAL_USER, "", False
    if auth_enabled():
        user = ""
        if token and request.url.path.startswith("/api/"):
            sess = await asyncio.to_thread(store.STORE.get_session, token, session_ttl())
            if sess:
                user, sid, slid = sess["username"], store.hash_token(token)[:12], sess["slid"]
        if request.url.path.startswith("/api/") and request.url.path not in PUBLIC_PATHS and not user:
            return JSONResponse({"error": "authentication required"}, status_code=401)
    CTX.set({"user": user, "ip": ip, "ua": ua, "sid": sid, "token": token})
    t0 = time.perf_counter()
    resp = await call_next(request)
    if request.url.path.startswith("/api/") and (resp.status_code >= 500 or llmlog.debug()):
        # the path only: the query string may hold what the user searched
        log(f"http: {request.method} {request.url.path} → {resp.status_code} in {time.perf_counter() - t0:.2f}s")
    if slid and COOKIE not in resp.headers.get("set-cookie", ""):
        # the session slides with use, so the browser's copy of the cookie has to slide too
        resp.set_cookie(COOKIE, token, max_age=int(session_ttl()), httponly=True, samesite="lax",
                        secure=_secure_cookie(request), path="/")
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ── Authentication ─────────────────────────────────────────────────────────────
def _err(message: str, status: int = 400, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


def _secure_cookie(request: Request) -> bool:
    proto = request.url.scheme
    if os.getenv("INFRACHAT_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"):
        proto = request.headers.get("x-forwarded-proto", proto)
    return proto == "https" or os.getenv("INFRACHAT_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")


def _public_user(u: dict) -> dict:
    return {"username": u["username"], "display_name": u.get("display_name") or u["username"],
            "email": u.get("email", ""), "service": u["username"] == directory.service_username()}


def _start_session(request: Request, user: dict) -> JSONResponse:
    token = secrets.token_urlsafe(32)
    store.STORE.create_session(token, user["username"], session_ttl(), client_ip(request), request.headers.get("user-agent", ""))
    resp = JSONResponse({"user": _public_user(user)})
    resp.set_cookie(COOKIE, token, max_age=int(session_ttl()), httponly=True, samesite="lax",
                    secure=_secure_cookie(request), path="/")
    CTX.set({**CTX.get(), "user": user["username"], "sid": store.hash_token(token)[:12], "token": token})
    return resp


def adopt_legacy_chats(user: str) -> int:
    """Chats saved before authentication existed have no owner: the first person to sign in gets them."""
    marker = DATA_DIR / ".legacy_chats_adopted"
    if marker.exists() or not CHATS_DIR.is_dir():
        return 0
    n = 0
    for f in CHATS_DIR.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if not d.get("owner"):
                d["owner"] = user
                f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                n += 1
        except (OSError, ValueError):
            continue
    try:
        marker.write_text(f"{user}\n", encoding="utf-8")
    except OSError:
        pass
    return n


@app.get("/api/auth/config")
async def auth_config() -> dict:
    return {"auth": auth_enabled(), "registration": auth_enabled() and registration_allowed(), "version": VERSION}


@app.get("/api/auth/me")
async def auth_me():
    name = current_user()
    if not auth_enabled():
        return {"user": {"username": LOCAL_USER, "display_name": "Local user", "email": "", "service": False}, "auth": False}
    cached = cache.CACHE.get(cache.make_key("user", name))
    if cached:
        return {"user": json.loads(cached), "auth": True}
    try:
        u = await asyncio.to_thread(directory.get_user, name)
    except directory.DirectoryError:
        u = None
    if u is None:  # directory down, or the account was deleted meanwhile
        u = {"username": name, "display_name": name, "email": ""}
    pub = _public_user(u)
    cache.CACHE.set(cache.make_key("user", name), json.dumps(pub), ttl=30)
    return {"user": pub, "auth": True}


@app.post("/api/auth/login")
async def auth_login(request: Request):
    if not auth_enabled():
        return _err("authentication is not enabled", 400)
    b = await request.json()
    username, password = str(b.get("username", "")).strip().lower(), str(b.get("password", ""))
    ip = client_ip(request)
    keys = (f"{ip}|{username}", f"{ip}|*")
    if LOGIN_FAILS.count(keys[0], 300) >= 5 or LOGIN_FAILS.count(keys[1], 300) >= 30:
        audit("auth", "login", target=username, status="blocked", detail={"reason": "too many failed attempts"})
        return _err("too many failed attempts: wait a few minutes and try again", 429)
    try:
        user = await asyncio.to_thread(directory.authenticate, username, password)
    except directory.DirectoryError as exc:
        audit("auth", "login", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    if user is None:
        for k in keys:
            LOGIN_FAILS.add(k)
        audit("auth", "login", target=username, status="failed", detail={"reason": "wrong username or password"})
        return _err("wrong username or password", 401)
    LOGIN_FAILS.clear(keys[0])
    resp = _start_session(request, user)
    adopted = await asyncio.to_thread(adopt_legacy_chats, user["username"])
    audit("auth", "login", target=user["username"], detail={"adopted_chats": adopted} if adopted else None)
    if adopted:
        audit("chat", "adopt-legacy", target=user["username"], detail={"chats": adopted})
    return resp


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    token = request.cookies.get(COOKIE, "")
    if token:
        await asyncio.to_thread(store.STORE.delete_session, token)
    audit("auth", "logout", target=current_user())
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.post("/api/auth/register")
async def auth_register(request: Request):
    if not auth_enabled() or not registration_allowed():
        return _err("self-registration is disabled", 403)
    b = await request.json()
    ip = client_ip(request)
    if REGISTRATIONS.count(ip, 3600) >= 10:
        return _err("too many registrations from this address: try again later", 429)
    username = str(b.get("username", "")).strip().lower()
    try:
        await asyncio.to_thread(directory.create_user, username, str(b.get("password", "")),
                                str(b.get("display_name", "")), str(b.get("email", "")))
    except directory.DirectoryError as exc:
        audit("auth", "register", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    REGISTRATIONS.add(ip)
    user = await asyncio.to_thread(directory.get_user, username) or {"username": username}
    resp = _start_session(request, user)
    adopted = await asyncio.to_thread(adopt_legacy_chats, username)
    audit("auth", "register", target=username, detail={"display_name": b.get("display_name", ""), "email": b.get("email", "")})
    audit("auth", "login", target=username, detail={"via": "registration"})
    if adopted:
        audit("chat", "adopt-legacy", target=username, detail={"chats": adopted})
    return resp


@app.put("/api/auth/profile")
async def auth_profile(request: Request):
    if not auth_enabled():
        return _err("authentication is not enabled", 400)
    b = await request.json()
    name = current_user()
    try:
        u = await asyncio.to_thread(directory.update_user, name, b.get("display_name"), b.get("email"))
    except directory.DirectoryError as exc:
        audit("user", "profile", target=name, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    cache.CACHE.set(cache.make_key("user", name), json.dumps(_public_user(u)), ttl=1)
    audit("user", "profile", target=name, detail={"display_name": u["display_name"], "email": u["email"]})
    return {"user": _public_user(u)}


@app.post("/api/auth/password")
async def auth_password(request: Request):
    if not auth_enabled():
        return _err("authentication is not enabled", 400)
    b = await request.json()
    name = current_user()
    try:
        await asyncio.to_thread(directory.change_password, name, str(b.get("current", "")), str(b.get("new", "")))
    except directory.DirectoryError as exc:
        audit("user", "password-change", target=name, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    closed = await asyncio.to_thread(store.STORE.delete_user_sessions, name, CTX.get().get("token"))
    audit("user", "password-change", target=name, detail={"other_sessions_closed": closed})
    return {"ok": True, "other_sessions_closed": closed}


# ── Users (any signed-in user can manage every account) ─────────────────────────
@app.get("/api/users")
async def users_list():
    try:
        users = await asyncio.to_thread(directory.list_users)
    except directory.DirectoryError as exc:
        return _err(str(exc), exc.status)
    seen = await asyncio.to_thread(store.STORE.last_seen)
    now = time.time()
    me = current_user()
    return {"users": [{**_public_user(u), "created": u.get("created", ""), "you": u["username"] == me,
                       "online": now - seen.get(u["username"], 0) < 300,
                       "last_seen": seen.get(u["username"])} for u in users],
            "registration": registration_allowed()}


@app.post("/api/users")
async def users_create(request: Request):
    b = await request.json()
    username = str(b.get("username", "")).strip().lower()
    try:
        u = await asyncio.to_thread(directory.create_user, username, str(b.get("password", "")),
                                    str(b.get("display_name", "")), str(b.get("email", "")))
    except directory.DirectoryError as exc:
        audit("user", "create", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    audit("user", "create", target=username, detail={"display_name": u["display_name"], "email": u["email"]})
    return {"user": u}


@app.put("/api/users/{username}")
async def users_update(username: str, request: Request):
    b = await request.json()
    try:
        u = await asyncio.to_thread(directory.update_user, username, b.get("display_name"), b.get("email"))
    except directory.DirectoryError as exc:
        audit("user", "update", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    cache.CACHE.set(cache.make_key("user", u["username"]), json.dumps(_public_user(u)), ttl=1)
    audit("user", "update", target=u["username"], detail={"display_name": u["display_name"], "email": u["email"]})
    return {"user": u}


@app.post("/api/users/{username}/password")
async def users_reset_password(username: str, request: Request):
    b = await request.json()
    try:
        name = directory.normalize_username(username)
        if name == directory.service_username():
            return _err("this is the account InfraChat uses to reach the directory: change its password in the "
                        "directory and in INFRACHAT_LDAP_BIND_PASSWORD", 400)
        await asyncio.to_thread(directory.set_password, name, str(b.get("password", "")))
    except directory.DirectoryError as exc:
        audit("user", "password-reset", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    closed = await asyncio.to_thread(store.STORE.delete_user_sessions, name,
                                     CTX.get().get("token") if name == current_user() else None)
    audit("user", "password-reset", target=name, detail={"sessions_closed": closed})
    return {"ok": True}


@app.delete("/api/users/{username}")
async def users_delete(username: str):
    try:
        name = directory.normalize_username(username)
        if name == current_user():
            return _err("you cannot delete your own account", 400)
        if name == directory.service_username():
            return _err("this is the account InfraChat uses to reach the directory: it cannot be deleted here", 400)
        await asyncio.to_thread(directory.delete_user, name)
    except directory.DirectoryError as exc:
        audit("user", "delete", target=username, status="error", detail={"reason": str(exc)})
        return _err(str(exc), exc.status)
    closed = await asyncio.to_thread(store.STORE.delete_user_sessions, name)
    audit("user", "delete", target=name, detail={"sessions_closed": closed})
    return {"ok": True}


# ── Audit trail ─────────────────────────────────────────────────────────────────
def _audit_filters(request: Request) -> dict:
    p = request.query_params
    out = {k: p.get(k, "") for k in ("user", "category", "action", "status", "chat", "ip", "q")}
    for k in ("since", "until"):
        try:
            out[k] = float(p[k]) if p.get(k) else ""
        except ValueError:
            out[k] = ""
    return out


@app.get("/api/audit")
async def audit_list(request: Request):
    p = request.query_params
    before = int(p["before"]) if p.get("before", "").isdigit() else None
    limit = int(p["limit"]) if p.get("limit", "").isdigit() else 100
    return await asyncio.to_thread(store.STORE.audit_query, _audit_filters(request), limit, before)


@app.post("/api/web/test")
async def web_test():
    """Try the internet tools as they are configured: a search through SearXNG and a lookup on endoflife.date."""
    def run() -> dict:
        out: dict = {}
        try:
            info: dict = {}
            res = web.search("postgresql release notes", 3, info=info)
            out["search"] = {"ok": bool(res), "results": len(res), "first": res[0]["url"] if res else "", "url": web.searxng_url(),
                             "unresponsive": info.get("unresponsive", [])}
            if not res:
                out["search"]["error"] = (
                    "SearXNG answered but found nothing: its search engines did not respond ("
                    + ("; ".join(f"{e}: {r}" for e, r in info["unresponsive"]) if info.get("unresponsive") else "no reason given")
                    + "). SearXNG cannot reach the internet: set outgoing.proxies in its settings.yml, and check its CA bundle.")
        except web.WebError as exc:
            out["search"] = {"ok": False, "error": str(exc), "url": web.searxng_url()}
        try:
            web._CACHE.pop("eol:postgresql", None)   # really go out: the test checks the proxy and the CA
            v = web.versions("postgresql")
            out["versions"] = {"ok": True, "latest": v["latest"], "via": web.web_proxy() or "direct"}
        except web.WebError as exc:
            out["versions"] = {"ok": False, "error": str(exc)}
        return out
    return await asyncio.to_thread(run)


@app.get("/api/hosts")
async def hosts_list():
    """Hosts with tool calls in the audit trail, and the configured SSH servers, most recently used first."""
    return {"hosts": await asyncio.to_thread(hosts.known, store.STORE)}


@app.get("/api/hosts/history")
async def hosts_history(request: Request):
    """Tool calls on one host, newest first: ?host=&changes=1&days=&limit=&before=."""
    p = request.query_params
    host = p.get("host", "").strip()
    if not host:
        return JSONResponse({"error": "host is required"}, status_code=400)
    try:
        days = float(p["days"]) if p.get("days") else None
    except ValueError:
        days = None
    return await asyncio.to_thread(lambda: hosts.history(
        store.STORE, host, limit=min(int(p["limit"]) if p.get("limit", "").isdigit() else 100, 500),
        before=int(p["before"]) if p.get("before", "").isdigit() else None,
        changes_only=p.get("changes") in ("1", "true"), days=days))


@app.get("/api/audit/facets")
async def audit_facets():
    return await asyncio.to_thread(store.STORE.audit_facets)


@app.get("/api/audit/export")
async def audit_export(request: Request):
    fmt = "json" if request.query_params.get("format") == "json" else "csv"
    f = _audit_filters(request)
    body, mime = await asyncio.to_thread(store.STORE.audit_export, f, fmt)
    audit("audit", "export", target=fmt, detail={"filters": {k: v for k, v in f.items() if v}})
    return Response(body, media_type=mime + "; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="infrachat-audit.{fmt}"'})


# ── Authentication settings ─────────────────────────────────────────────────────
AUTH_ENV = {"url": "INFRACHAT_LDAP_URL", "base_dn": "INFRACHAT_LDAP_BASE_DN", "users_dn": "INFRACHAT_LDAP_USERS_DN",
            "bind_dn": "INFRACHAT_LDAP_BIND_DN", "flavor": "INFRACHAT_LDAP_FLAVOR", "lldap_url": "INFRACHAT_LLDAP_URL"}


def auth_snapshot() -> dict:
    return {"enabled": auth_enabled(), "url": os.getenv("INFRACHAT_LDAP_URL", ""),
            "base_dn": directory.base_dn(), "users_dn": directory.users_dn(), "bind_dn": directory.bind_dn(),
            "bind_password_set": bool(os.getenv("INFRACHAT_LDAP_BIND_PASSWORD")), "flavor": directory.flavor(),
            "lldap_url": os.getenv("INFRACHAT_LLDAP_URL", "http://lldap:17170"),
            "registration": registration_allowed(),
            "session_minutes": int(session_ttl() // 60)}


@app.put("/api/config/auth")
async def put_auth(request: Request):
    """Save the directory settings, but only keep them if the directory can be reached with them:
    a wrong value here would lock everybody (including the person editing) out."""
    b = await request.json()

    def fn():
        names = [*AUTH_ENV.values(), "INFRACHAT_LDAP_BIND_PASSWORD", "INFRACHAT_ALLOW_REGISTRATION",
                 "INFRACHAT_SESSION_MINUTES", "INFRACHAT_SESSION_HOURS", "INFRACHAT_AUTH"]
        previous = {k: (os.getenv(k) or None) for k in names}
        upd: dict[str, str | None] = {}
        for key, env in AUTH_ENV.items():
            if key in b:
                val = str(b[key] or "").strip()
                if key == "url" and val and urlparse(val).scheme not in ("ldap", "ldaps"):
                    raise cfg.ConfigError("LDAP URL must start with ldap:// or ldaps://")
                if key == "flavor" and val not in ("", "lldap", "generic"):
                    raise cfg.ConfigError("flavor must be lldap or generic")
                upd[env] = val or None
        if b.get("bind_password"):
            upd["INFRACHAT_LDAP_BIND_PASSWORD"] = str(b["bind_password"])
        if "registration" in b:
            upd["INFRACHAT_ALLOW_REGISTRATION"] = "1" if b["registration"] else "0"
        if "session_minutes" in b:
            raw = str(b["session_minutes"]).strip()
            if raw and (not raw.isdigit() or not 1 <= int(raw) <= 60 * 24 * 90):
                raise cfg.ConfigError("session length must be a number of minutes between 1 and 129600")
            upd["INFRACHAT_SESSION_MINUTES"] = str(int(raw)) if raw else None
            upd["INFRACHAT_SESSION_HOURS"] = None
        if "enabled" in b:
            upd["INFRACHAT_AUTH"] = None if b["enabled"] else "off"
        if upd.get("INFRACHAT_AUTH") == "off" and auth_enabled() and not b.get("confirm_disable"):
            raise cfg.ConfigError("turning authentication off lets anyone who can reach this page run commands "
                                  "on your servers: confirm to proceed")
        cfg.set_env(upd)
        if directory.enabled():
            try:
                directory.test_connection()
            except directory.DirectoryError as exc:
                cfg.set_env({k: v for k, v in previous.items() if k in upd})  # roll back
                raise cfg.ConfigError(f"settings not saved, the directory test failed: {exc}") from exc

    return await asyncio.to_thread(apply_config, fn)


@app.post("/api/config/auth/test")
async def test_auth():
    try:
        out = await asyncio.to_thread(directory.test_connection)
    except directory.DirectoryError as exc:
        return _err(str(exc), exc.status)
    return out


@app.get("/api/status")
async def status() -> dict:
    by_domain = S.registry.by_domain  # snapshot: the registry is copy-on-write
    available = [d for d in S.available if d in by_domain]
    return {
        "provider": S.provider,
        "providers": provider_names(),
        "local": S.provider == "ollama",
        "endpoint": S.base if S.provider == "ollama" else agent.PROVIDERS[S.provider]["base_url"],
        "model": S.model,
        "models": await asyncio.to_thread(list_models),
        "mcp": {d: len(by_domain[d]) for d in available},
        "tools": {d: [{"name": t["function"]["name"], "description": t["function"]["description"]}
                      for t in by_domain[d]] for d in available},
        "servers": agent.linux_servers(),
        "version": VERSION,
    }


@app.post("/api/provider")
async def set_provider(request: Request):
    name = (await request.json()).get("provider", "")
    if name not in provider_names():
        return JSONResponse({"error": "provider not available"}, status_code=400)
    if not S.turn_lock.acquire(blocking=False):
        return JSONResponse({"error": "another request is in progress"}, status_code=409)
    before = (S.provider, S.model)
    try:
        await asyncio.to_thread(use_provider, name)
    except (ValueError, SystemExit) as exc:
        audit("config", "provider", target=name, status="error", detail={"error": str(exc)})
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        S.turn_lock.release()
    audit("config", "provider", target=name, detail={"from": before[0], "model_from": before[1], "model": S.model})
    return {"provider": S.provider, "model": S.model}


@app.get("/api/models")
async def models_of(provider: str = ""):
    """Models of any selectable provider (for the model pickers of the configuration)."""
    provider = provider or S.provider
    if provider not in provider_names():
        return JSONResponse({"error": "provider not available"}, status_code=400)
    return {"provider": provider, "models": await asyncio.to_thread(provider_models, provider)}


@app.post("/api/model")
async def set_model(request: Request):
    name = (await request.json()).get("model", "")
    if name not in await asyncio.to_thread(list_models):
        return JSONResponse({"error": "model not available for the current provider"}, status_code=400)
    if not S.turn_lock.acquire(blocking=False):  # never change the model in the middle of a turn
        return JSONResponse({"error": "another request is in progress"}, status_code=409)
    before = S.model
    try:
        S.model = name
    finally:
        S.turn_lock.release()
    audit("config", "model", target=name, detail={"from": before, "provider": S.provider})
    return {"model": S.model}


def _owned(d: dict, user: str) -> bool:
    return (not auth_enabled()) or d.get("owner") == user


@app.get("/api/chats")
async def list_chats(q: str = "") -> list[dict]:
    """The caller's chats, newest first. With `q`, only the ones whose title, questions or answers contain it
    (case-insensitive); each hit carries a short `snippet` around the first match in the conversation text."""
    user = current_user()
    needle = q.strip().lower()[:200]

    def find(title: str, events) -> str | None:
        if not needle:
            return ""
        if needle in title.lower():
            return ""
        for ev, d in events:
            if ev in ("user", "answer") and isinstance(d, dict):
                text = str(d.get("text", ""))
                at = text.lower().find(needle)
                if at >= 0:
                    a = max(0, at - 30)
                    return ("…" if a else "") + text[a:at + len(needle) + 60].replace("\n", " ")
        return None

    def scan() -> list[dict]:
        out = []
        for f in CHATS_DIR.glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                if _owned(d, user):
                    hit = find(d["title"], d.get("events", []))
                    if hit is not None:
                        out.append({"id": d["id"], "title": d["title"], "updated": d["updated"],
                                    "running": d["id"] in S.turns, **({"snippet": hit} if hit else {})})
            except (OSError, ValueError, KeyError):
                continue
        listed = {c["id"] for c in out}
        for sid, t in list(S.turns.items()):   # a first request is not on disk until it ends
            if sid not in listed and (not auth_enabled() or t.user == user):
                evs = list(S.events.get(sid, []))
                first = next((d["text"] for ev, d in evs if ev == "user"), "New chat")
                if find(first, evs) is None:
                    continue
                out.append({"id": sid, "title": first.strip().replace("\n", " ")[:80], "updated": t.started, "running": True})
        return sorted(out, key=lambda c: c["updated"], reverse=True)
    return await asyncio.to_thread(scan)


@app.get("/api/chats/{sid}")
async def get_chat(sid: str):
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    turn = S.turns.get(sid)
    if turn is not None:  # still running: what happened so far is in memory, not on disk yet
        if auth_enabled() and turn.user != current_user():
            return JSONResponse({"error": "chat not found"}, status_code=404)
        events = [list(e) for e in S.events.get(sid, [])]
        title = next((d["text"] for ev, d in events if ev == "user"), "New chat")
        audit("chat", "open", chat=sid, target=title[:80], detail={"running": True})
        return {"id": sid, "title": title[:80], "events": events, "running": True, "live": turn.live}
    d = await asyncio.to_thread(load_chat, sid)
    if d is None or not _owned(d, current_user()):
        return JSONResponse({"error": "chat not found"}, status_code=404)
    audit("chat", "open", chat=sid, target=d["title"])
    return {"id": sid, "title": d["title"], "events": d["events"], "running": False, "live": ""}


@app.post("/api/chats/{sid}/approval")
async def chat_approval(sid: str, request: Request):
    """The user's decision on the action a running request is waiting for: {"id", "decision": approve | deny |
    approve_all} (approve_all: also every later call of this request, except destructive ones when confirmed)."""
    b = await request.json()
    decision = str(b.get("decision") or "")
    if decision not in ("approve", "deny", "approve_all"):
        return JSONResponse({"error": "decision must be approve, deny or approve_all"}, status_code=400)
    turn = S.turns.get(sid)
    if turn is None or (auth_enabled() and turn.user != current_user()):
        return JSONResponse({"error": "no running request in this chat"}, status_code=404)
    a = turn.approval
    if not a or a["id"] != b.get("id") or a["decision"] is not None:
        return JSONResponse({"error": "this action is not waiting for a decision any more"}, status_code=409)
    if decision == "approve_all":
        turn.approve_all = True
    a["decision"], a["by"] = ("deny" if decision == "deny" else "approve"), current_user()
    a["ev"].set()
    audit("chat", "approval", chat=sid, target=decision, status="ok" if decision != "deny" else "denied",
          detail={"call": a["id"], "decision": decision})
    return {"ok": True}


@app.get("/api/prefs")
async def prefs_get():
    """The caller's preferences (defaults for what was never saved)."""
    return {"prefs": await asyncio.to_thread(user_prefs, current_user()), "defaults": PREF_DEFAULTS}


@app.put("/api/prefs")
async def prefs_put(request: Request):
    b = await request.json()
    if not isinstance(b, dict):
        return JSONResponse({"error": "expected an object"}, status_code=400)
    upd = {}
    for k, v in b.items():
        if k not in PREF_DEFAULTS:
            return JSONResponse({"error": f"unknown preference {k!r}"}, status_code=400)
        if type(v) is not type(PREF_DEFAULTS[k]) or (k == "mode" and v not in agent.MODES):
            return JSONResponse({"error": f"invalid value for {k}"}, status_code=400)
        upd[k] = v
    user = current_user()
    before = await asyncio.to_thread(user_prefs, user)
    await asyncio.to_thread(store.STORE.set_prefs, user or "", upd)
    changed = {k: {"old": before[k], "new": v} for k, v in upd.items() if before[k] != v}
    if changed and set(changed) != {"mode"}:   # switching the chat mode is not worth an audit entry
        audit("prefs", "change", target=",".join(sorted(changed)), detail=changed)
    return {"prefs": await asyncio.to_thread(user_prefs, user)}


@app.post("/api/chats/{sid}/report")
async def chat_report(sid: str):
    """An incident / change report of the chat, written by the chat model: {"markdown"}."""
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    if sid in S.turns:
        return JSONResponse({"error": "the request is still running: wait for it to finish"}, status_code=409)
    d = await asyncio.to_thread(load_chat, sid)
    if d is None or not _owned(d, current_user()):
        return JSONResponse({"error": "chat not found"}, status_code=404)
    if S.llm is None:
        return JSONResponse({"error": "no chat model configured"}, status_code=503)
    lines = await asyncio.to_thread(reports.timeline, store.STORE, sid)
    msgs = reports.messages(d.get("history") or [], lines, budget=max(history_chars() - 4000, 8000))
    t0 = time.perf_counter()
    try:
        resp = await asyncio.to_thread(lambda: S.llm.chat.completions.create(
            model=S.model, messages=msgs, timeout=agent.llm_timeout()))
        text = (resp.choices[0].message.content or "").strip() if resp.choices else ""
    except Exception as exc:  # noqa: BLE001 - shown to the user
        audit("chat", "report", chat=sid, status="error", target=d["title"][:80], detail={"error": str(exc)[:300]})
        return JSONResponse({"error": f"the model could not write the report: {type(exc).__name__}: {exc}"}, status_code=502)
    text = re.sub(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", r"\1", text, flags=re.S)   # some models fence it
    text = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.S)
    audit("chat", "report", chat=sid, target=d["title"][:80], duration_ms=int((time.perf_counter() - t0) * 1000),
          detail={"model": S.model, "tool_calls": len(lines), "chars": len(text)})
    return {"markdown": text, "title": d["title"], "model": S.model}


@app.delete("/api/chats/{sid}")
async def delete_chat(sid: str):
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    d = load_chat(sid)
    if d is not None and not _owned(d, current_user()):
        return JSONResponse({"error": "chat not found"}, status_code=404)
    if sid in S.turns:
        return JSONResponse({"error": "this chat has a request in progress: stop it first"}, status_code=409)
    S.sessions.pop(sid, None)
    S.events.pop(sid, None)
    S.owners.pop(sid, None)
    _chat_file(sid).unlink(missing_ok=True)
    shutil.rmtree(UPLOADS_DIR / sid, ignore_errors=True)
    audit("chat", "delete", chat=sid, target=(d or {}).get("title", ""),
          detail={"messages": len((d or {}).get("history", []))})
    return {"ok": True}


@app.get("/api/chats/{sid}/files/{fid}")
async def chat_file(sid: str, fid: str):
    """A file attached to a message of the chat (images are shown in the conversation)."""
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    d = load_chat(sid)
    owner = S.owners.get(sid) if d is None else d.get("owner", "")
    if auth_enabled() and owner != current_user():
        return JSONResponse({"error": "file not found"}, status_code=404)
    f = attachments.find(UPLOADS_DIR, sid, fid)
    if f is None:
        return JSONResponse({"error": "file not found"}, status_code=404)
    name = f.name.split("_", 1)[1]
    ext = name.rsplit(".", 1)[-1].lower()
    image = {v: k for k, v in attachments.IMAGE_TYPES.items()}.get("jpg" if ext == "jpeg" else ext)
    # images inline (shown in the chat), everything else as a download: never rendered by the browser
    return FileResponse(f, media_type=image or "application/octet-stream", filename=name,
                        content_disposition_type="inline" if image else "attachment",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})


@app.post("/api/stop")
async def stop(request: Request) -> dict:
    """Stop the caller's running request (the one of the given chat, or all of theirs)."""
    try:
        sid = (await request.json()).get("session")
    except ValueError:
        sid = None
    user, stopped = current_user(), []
    for chat_id, turn in list(S.turns.items()):
        if turn.user == user and (not sid or sid == chat_id):
            turn.cancel.set()
            stopped.append(chat_id)
    if not auth_enabled() and not S.turns:
        S.cancel.set()
    audit("chat", "stop", chat=sid or "", detail={"chats": stopped})
    return {"ok": True}


def _audit_turn_event(meta: dict, sid: str, ev: str, data: dict, pending: dict) -> None:
    """Record one chat event in the audit trail (the emit() of a turn calls this for every event)."""
    def rec(category: str, action: str, **kw: Any) -> None:
        store.STORE.audit(category, action, user=meta["user"], ip=meta["ip"], ua=meta["ua"], session=meta["sid"],
                          chat=sid, **kw)

    if ev == "user":
        text, cut = store.clip(data["text"])
        rec("chat", "message", target=text[:100], detail={"text": text, "chars": len(data["text"]), "truncated": cut,
                                                          "mode": data.get("mode", "")})
    elif ev == "attachment":
        rec("chat", "attachment", target=data.get("name", ""), status="error" if data.get("error") else "ok",
            duration_ms=int(data.get("sec", 0) * 1000), detail=data)
    elif ev == "route":
        rec("chat", "route", target=",".join(data["domains"]), detail=data)
    elif ev == "llm":
        rec("llm", "completion", target=data.get("model", ""), duration_ms=int(data["sec"] * 1000), detail=data)
    elif ev == "approval":
        rec("chat", "approval.request", target=data.get("name", ""), status="waiting",
            detail={"call": data["id"], "args": data.get("args", {}), "purpose": data.get("purpose", ""),
                    "destructive": data.get("destructive", False), "mode": data.get("mode", ""), "hosts": data.get("hosts", [])})
    elif ev == "tool_call":
        pending[data["id"]] = data
    elif ev == "tool_result":
        call = pending.pop(data["id"], {})
        res, cut = store.clip(str(data.get("result", "")))
        rec("tool", data.get("name", ""), target=data.get("name", ""),
            status="blocked" if data.get("blocked") else "error" if data.get("error") else "ok",
            duration_ms=int(data.get("sec", 0) * 1000),
            detail={"purpose": call.get("purpose", ""), "args": call.get("args", {}), "result": res, "result_chars": len(str(data.get("result", ""))),
                    "truncated": cut, "hosts": hosts.hosts_of(call.get("args", {}))})
    elif ev == "answer":
        text, cut = store.clip(data["text"])
        rec("chat", "answer", target=text[:100], detail={"text": text, "chars": len(data["text"]), "truncated": cut})
    elif ev == "done":
        rec("chat", "turn", duration_ms=int(data["sec"] * 1000), detail=data)
    elif ev == "stopped":
        rec("chat", "stopped", status="stopped", duration_ms=int(data["sec"] * 1000), detail=data)
    elif ev == "error":
        rec("chat", "error", status="error", target=data["message"][:100], detail=data)


@app.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    text = (body.get("message") or "").strip()
    session = body.get("session") or "default"
    if not _SID_RE.match(session):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    try:
        atts = attachments.parse(body.get("attachments"))
    except attachments.AttachmentError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if not text and not atts:
        return JSONResponse({"error": "empty message"}, status_code=400)
    prefs = user_prefs(current_user())
    mode = str(body.get("mode") or prefs["mode"])
    if mode not in agent.MODES:
        return JSONResponse({"error": f"unknown mode {mode!r}: plan, auto or ask"}, status_code=400)
    if not S.available:
        return JSONResponse({"error": "No MCP server is running. Check the Configuration page "
                                      "(MCP servers tab) and restart the MCP."}, status_code=503)
    user = current_user()
    try:
        claim_chat(session, user)
    except ChatForbidden:
        return JSONResponse({"error": "this chat belongs to another user"}, status_code=403)
    if session in S.turns:
        return JSONResponse({"error": "this chat already has a request in progress"}, status_code=409)
    if not S.turn_lock.enter():
        return JSONResponse({"error": "the configuration is being changed, try again in a moment"}, status_code=409)
    cancel = threading.Event()
    turn = Turn(user, cancel)
    S.turns[session] = turn
    meta = dict(CTX.get())
    pending: dict[str, dict] = {}
    q, _ = turn.subscribe()

    def worker() -> None:
        def emit(ev: str, data: dict) -> None:
            with turn.mu:
                if ev not in ("llm", "token"):  # transient events: not part of the saved history
                    S.events.setdefault(session, []).append((ev, data))
                turn.publish(ev, data)
            if ev != "token":
                _audit_turn_event(meta, session, ev, data, pending)

        try:
            ensure_loaded(session)
            shown = text or "📎 " + ", ".join(a.name for a in atts)
            emit("user", {"text": shown, "mode": mode, **({"files": [a.meta() for a in atts]} if atts else {})})
            full = text
            if atts:
                attachments.store(UPLOADS_DIR, session, atts)
                ollama_vision = lambda: {"reasoning_effort": "none"} if vision_choice()[0] == "ollama" else {}  # noqa: E731
                t0 = time.perf_counter()
                try:
                    full = run_cancellable(lambda: attachments.process(
                        atts, text, char_limit=attach_chars(), vision=vision_client, timeout=agent.llm_timeout(),
                        extra=ollama_vision, emit=emit, cancelled=cancel.is_set), cancel)
                except Cancelled:
                    emit("stopped", {"sec": round(time.perf_counter() - t0, 2)})
                    return
            run_turn_events(session, full, emit, cancel, route_text=text or None, mode=mode,
                            confirm_destructive=prefs["confirm_destructive"])
        except Exception as exc:  # noqa: BLE001
            emit("error", {"message": f"{type(exc).__name__}: {exc}"})
        finally:
            try:
                save_chat(session)
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] failed to save chat: {exc}", file=sys.stderr)
            S.turns.pop(session, None)
            if memory_enabled():
                LEARNER.enqueue(session)   # learn the facts of this turn in the background
            S.turn_lock.leave()
            turn.finish()

    log(f"chat: request received (user {user or '-'}, chat {session}, streaming={'on' if streaming_enabled() else 'off'})")
    threading.Thread(target=worker, daemon=True).start()
    return _sse(turn, q)


def _sse(turn: Turn, q: "queue.Queue", head: list | None = None) -> StreamingResponse:
    """Server-sent events from a turn's queue. If the browser goes away the turn simply carries on."""
    async def stream():
        sent_tokens = 0
        try:
            for ev, data in head or []:
                yield f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            while True:
                item = await asyncio.to_thread(q.get)
                if item is None:
                    log(f"chat: stream closed ({sent_tokens} token events sent to the client)")
                    break
                ev, data = item
                if ev == "token":
                    sent_tokens += 1
                    if sent_tokens == 1:
                        log("chat: first token event written to the client")
                yield f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            turn.unsubscribe(q)   # also runs when the client disconnects

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@app.get("/api/chats/{sid}/attach")
async def attach_chat(sid: str):
    """Re-join a request that is still running (after a page change or a reload): first what already
    happened (`snapshot`), then the live events until it ends."""
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    turn = S.turns.get(sid)
    if turn is None or (auth_enabled() and turn.user != current_user()):
        return JSONResponse({"error": "no request in progress for this chat"}, status_code=404)
    q, snap = turn.subscribe(lambda: ([list(e) for e in S.events.get(sid, [])], turn.live))
    events, live = snap
    head = [("snapshot", {"events": events, "live": live})]
    audit("chat", "attach", chat=sid)
    return _sse(turn, q, head)


# ── Configuration ────────────────────────────────────────────────────────────
STARTERS = {"proxmox": agent.start_proxmox, "linux": agent.start_linux}
MAX_ROUNDS_CAP = 200
PVE_FIELDS = ("HOST", "PORT", "USER", "PASSWORD", "VERIFY_SSL", "TOKEN_ID", "TOKEN_SECRET")


def _secret(v: str) -> str:
    return cfg.MASK if v else ""


def mcp_info() -> list[dict]:
    pve = {k: os.getenv(f"{agent.P}_{k}", "") for k in PVE_FIELDS}
    pve_image = os.getenv(f"{agent.P}_DOCKER_IMAGE", "lordraw/proxmox-mcp:latest")
    lin_image = os.getenv("UXMCP_MCP_DOCKER_IMAGE", "lordraw/linux-mcp:latest")
    ssh_dir = os.path.expanduser(os.getenv("UXMCP_MCP_SSH_KEY_DIR", "~/.ssh"))
    servers = cfg.read_servers()
    by_domain = S.registry.by_domain  # snapshot: the registry is copy-on-write
    secret_keys = {"PASSWORD", "TOKEN_SECRET"}
    out = []
    for domain, image, rows, cmd in (
        ("proxmox", pve_image,
         [{"key": f"{agent.P}_{k}", "value": _secret(v) if k in secret_keys else v} for k, v in pve.items() if v],
         f"docker run --rm -i -e PROXMOX_* -e PROXMOX_MCP_* {pve_image}"),
        ("linux", lin_image,
         [{"key": "UXMCP_MCP_SSH_KEY_DIR", "value": ssh_dir}, {"key": "--env-file", "value": str(cfg.ENV_PATH)}]
         + [{"key": f"SERVER_{i}", "value": f"{s['label']} → {s['user']}@{s['host']}:{s['port'] or 22}"
                                + (f" · VMID {s['vmid']}" if s["vmid"] else "") + (f" · tags: {s['tags']}" if s["tags"] else "")}
            for i, s in enumerate(servers, 1)],
         f"docker run --rm -i --env-file .env -v {ssh_dir}:/root/.ssh:ro -e SERVER_N_* {lin_image}"),
    ):
        client = S.registry.clients.get(domain)
        dead = bool(client and client.dead)
        running = domain in by_domain and not dead
        out.append({"name": domain, "image": image, "status": "active" if running else ("stopped" if dead else "unavailable"),
                    "running": running, "tools": len(by_domain.get(domain, [])),
                    "error": S.mcp_errors.get(domain, ""), "command": cmd, "config": rows})
    return out


def _mask_url(url: str) -> str:
    """Hide the password of a redis://user:password@host URL."""
    return re.sub(r"(://[^:/@]*:)[^@]*@", r"\1" + cfg.MASK + "@", url)


def config_snapshot() -> dict:
    providers = []
    for name, p in agent.PROVIDERS.items():
        if name in ("ollama", "cloudflare"):
            continue
        n = name.upper()
        providers.append({
            "name": name, "custom": name not in BUILTIN, "base_url": p["base_url"], "key_set": key_set(name),
            "model": agent._first(f"{n}_MODEL", f"{agent.P}_{n}_MODEL"), "default_model": p["model"],
            "active": S.provider == name,
        })
    pve = {k: os.getenv(f"{agent.P}_{k}", "") for k in PVE_FIELDS}
    return {
        "writable": cfg.env_writable(), "env_file": str(cfg.ENV_PATH),
        "providers": providers,
        "ollama": {"host": S.base or ollama_base(), "model": os.getenv("OLLAMA_MODEL", ""), "active": S.provider == "ollama"},
        "proxmox": {"image": os.getenv(f"{agent.P}_DOCKER_IMAGE", "lordraw/proxmox-mcp:latest"),
                    "host": pve["HOST"], "port": pve["PORT"] or "8006", "user": pve["USER"],
                    "verify_ssl": pve["VERIFY_SSL"], "token_id": pve["TOKEN_ID"],
                    "password_set": bool(pve["PASSWORD"]), "token_secret_set": bool(pve["TOKEN_SECRET"])},
        "linux": {"image": os.getenv("UXMCP_MCP_DOCKER_IMAGE", "lordraw/linux-mcp:latest")},
        "auth": auth_snapshot(),
        "settings": {"max_tool_rounds": agent.max_tool_rounds(),
                     "llm_timeout": int(agent.llm_timeout()), "default_llm_timeout": int(agent.DEFAULT_LLM_TIMEOUT),
                     "default_max_tool_rounds": agent.DEFAULT_MAX_TOOL_ROUNDS,
                     "allowed_origins": ", ".join(sorted(allowed_origins())),
                     "streaming": streaming_enabled(),
                     "log_level": llmlog.level(),
                     "router_heuristic": agent.router_heuristic_enabled(),
                     "memory": {"enabled": memory_enabled(), "provider": os.getenv("INFRACHAT_MEMORY_PROVIDER", ""),
                                "model": os.getenv("INFRACHAT_MEMORY_MODEL", ""), "providers": provider_names(),
                                "embed_model": os.getenv("INFRACHAT_MEMORY_EMBED_MODEL", ""),
                                "facts": memory_limits()[0], "chars": memory_limits()[1],
                                "default_facts": memory.MAX_INJECT_FACTS, "default_chars": memory.MAX_INJECT_CHARS,
                                "chunk": os.getenv("INFRACHAT_MEMORY_CHUNK", "").strip(), "chunk_now": memory_chunk()},
                     "attach": {"chars": os.getenv("INFRACHAT_ATTACH_CHARS", "").strip(), "chars_now": attach_chars()},
                     "history": {"chars": os.getenv("INFRACHAT_HISTORY_CHARS", "").strip(), "chars_now": history_chars()},
                     "web": {"search": web.search_enabled(), "versions": web.versions_enabled(),
                             "searxng_url": os.getenv("INFRACHAT_SEARXNG_URL", "").strip(), "searxng_default": web.DEFAULT_SEARXNG,
                             "proxy": web.web_proxy(), "ca_bundle": os.getenv("INFRACHAT_WEB_CA_BUNDLE", "").strip()},
                     "vision": {"provider": os.getenv("INFRACHAT_VISION_PROVIDER", ""),
                                "model": os.getenv("INFRACHAT_VISION_MODEL", ""),
                                "auto": "/".join(_safe_vision_choice())},
                     "cache": {**cache.CACHE.stats(), "redis_url": _mask_url(os.getenv("INFRACHAT_REDIS_URL", ""))}},
        "servers": [cfg.public_server(i, s) for i, s in enumerate(cfg.read_servers(), 1)],
        "mcps": mcp_info(),
    }


def refresh_active_llm() -> None:
    """Rebuild the active provider client (new key/host) keeping the chosen model."""
    model = S.model
    use_provider(S.provider)
    S.model = model or S.model


def restart_mcp(domain: str) -> None:
    """Restart one MCP. The new client is started first and swapped in atomically, so readers
    never see a half-updated registry; the old one is stopped by the swap."""
    S.mcp_errors.pop(domain, None)
    try:
        S.registry.add(domain, STARTERS[domain](), STARTERS[domain])
    except Exception as exc:  # noqa: BLE001
        S.registry.remove(domain)  # the configuration changed: the old instance is stale
        S.mcp_errors[domain] = str(exc)
    S.available = _available()


def _available() -> list[str]:
    by_domain = S.registry.by_domain
    return [d for d in STARTERS if d in by_domain]


def apply_config(fn, restart: str | None = None, refresh_llm: bool = False):
    """Apply a configuration change while the agent is paused; return the new config."""
    if not S.turn_lock.acquire(blocking=False):
        return JSONResponse({"error": "another request is in progress"}, status_code=409)
    try:
        fn()
        load_custom_providers()
        if refresh_llm:
            refresh_active_llm()
        if restart:
            restart_mcp(restart)
            audit("config", "mcp.restart", target=restart, status="error" if S.mcp_errors.get(restart) else "ok",
                  detail={"error": S.mcp_errors.get(restart, ""), "tools": len(S.registry.by_domain.get(restart, []))})
    except (cfg.ConfigError, ValueError, SystemExit) as exc:
        audit("config", "rejected", status="error", target=restart or "", detail={"error": str(exc)})
        return JSONResponse({"error": str(exc)}, status_code=400)
    except OSError as exc:
        audit("config", "write-failed", status="error", detail={"error": str(exc)})
        return JSONResponse({"error": f"failed to write .env: {exc}"}, status_code=500)
    finally:
        S.turn_lock.release()
    return config_snapshot()


@app.get("/api/config")
async def get_config() -> dict:
    return await asyncio.to_thread(config_snapshot)


@app.put("/api/config/ollama")
async def put_ollama(request: Request):
    b = await request.json()

    def fn() -> None:
        host = str(b.get("host", "")).strip().rstrip("/").removesuffix("/v1")
        u = urlparse(host)
        if u.scheme not in ("http", "https") or not u.hostname or not _is_local_addr(u.hostname):
            raise cfg.ConfigError("invalid Ollama host, or not local/private (strict local)")
        cfg.set_env({f"{agent.P}_OLLAMA_HOST": host, "UXMCP_MCP_OLLAMA_HOST": host,
                     "OLLAMA_MODEL": str(b.get("model", "")).strip() or None})
        if S.provider == "ollama":
            S.base = host

    return await asyncio.to_thread(apply_config, fn, None, S.provider == "ollama")


def _provider_updates(name: str, b: dict) -> dict[str, str | None]:
    n = name.upper()
    upd: dict[str, str | None] = {}
    if b.get("api_key"):
        upd[f"{n}_API_KEY"] = str(b["api_key"]).strip()
        upd[f"{agent.P}_{n}_API_KEY"] = None   # legacy variants: they would take precedence
        upd[f"UXMCP_{n}_API_KEY"] = None
    if b.get("clear_key"):
        upd.update({v: None for v in key_vars(name)})
    if "model" in b:
        upd[f"{n}_MODEL"] = str(b["model"] or "").strip() or None
        upd[f"{agent.P}_{n}_MODEL"] = None
    return upd


@app.post("/api/config/providers")
async def add_provider(request: Request):
    b = await request.json()
    name = str(b.get("name", "")).strip().lower()

    def fn() -> None:
        if not _NAME_RE.match(name):
            raise cfg.ConfigError("provider name: 2-20 characters [a-z0-9], starting with a letter")
        if name in agent.PROVIDERS:
            raise cfg.ConfigError("provider already exists")
        url = str(b.get("base_url", "")).strip()
        if urlparse(url).scheme not in ("http", "https") or not urlparse(url).hostname:
            raise cfg.ConfigError("invalid base URL (e.g. https://host/v1)")
        if not b.get("api_key"):
            raise cfg.ConfigError("API key required (use any value if the server does not verify it)")
        if not str(b.get("model", "")).strip():
            raise cfg.ConfigError("model required")
        n = name.upper()
        cfg.set_env({f"INFRACHAT_PROVIDER_{n}_BASE_URL": url, **_provider_updates(name, b)})

    return await asyncio.to_thread(apply_config, fn)


@app.put("/api/config/providers/{name}")
async def put_provider(name: str, request: Request):
    b = await request.json()

    def fn() -> None:
        if name not in agent.PROVIDERS or name in ("ollama", "cloudflare"):
            raise cfg.ConfigError("unknown provider")
        upd = _provider_updates(name, b)
        if name not in BUILTIN and b.get("base_url"):
            upd[f"INFRACHAT_PROVIDER_{name.upper()}_BASE_URL"] = str(b["base_url"]).strip()
        cfg.set_env(upd)

    return await asyncio.to_thread(apply_config, fn, None, S.provider == name)


@app.delete("/api/config/providers/{name}")
async def delete_provider(name: str):
    def fn() -> None:
        if name not in agent.PROVIDERS or name in ("ollama", "cloudflare"):
            raise cfg.ConfigError("unknown provider")
        n = name.upper()
        upd = {v: None for v in key_vars(name)}
        upd[f"{n}_MODEL"] = upd[f"{agent.P}_{n}_MODEL"] = None
        if name not in BUILTIN:
            upd[f"INFRACHAT_PROVIDER_{n}_BASE_URL"] = upd[f"INFRACHAT_PROVIDER_{n}_DEFAULT_MODEL"] = None
        cfg.set_env(upd)
        if S.provider == name:
            use_provider("ollama")

    return await asyncio.to_thread(apply_config, fn)


@app.put("/api/config/proxmox")
async def put_proxmox(request: Request):
    b = await request.json()

    def fn() -> None:
        host = str(b.get("host", "")).strip()
        if not host:
            raise cfg.ConfigError("Proxmox host required")
        port = str(b.get("port") or "8006").strip()
        if not port.isdigit():
            raise cfg.ConfigError("invalid port")
        upd: dict[str, str | None] = {
            f"{agent.P}_HOST": host, f"{agent.P}_PORT": port,
            f"{agent.P}_USER": str(b.get("user", "")).strip() or None,
            f"{agent.P}_VERIFY_SSL": str(b.get("verify_ssl", "")).strip() or None,
            f"{agent.P}_TOKEN_ID": str(b.get("token_id", "")).strip() or None,
        }
        if b.get("image"):
            upd[f"{agent.P}_DOCKER_IMAGE"] = agent._validate_image(str(b["image"]).strip())
        if b.get("password"):
            upd[f"{agent.P}_PASSWORD"] = str(b["password"])
        if b.get("clear_password"):
            upd[f"{agent.P}_PASSWORD"] = None
        if b.get("token_secret"):
            upd[f"{agent.P}_TOKEN_SECRET"] = str(b["token_secret"])
        if b.get("clear_token_secret"):
            upd[f"{agent.P}_TOKEN_SECRET"] = None
        cfg.set_env(upd)

    return await asyncio.to_thread(apply_config, fn, "proxmox")


@app.put("/api/config/settings")
async def put_settings(request: Request):
    b = await request.json()

    def fn() -> None:
        upd: dict[str, str | None] = {}
        if "max_tool_rounds" in b:
            raw = str(b["max_tool_rounds"]).strip()
            if not raw.isdigit() or not 1 <= int(raw) <= MAX_ROUNDS_CAP:
                raise cfg.ConfigError(f"max tool-call rounds must be an integer between 1 and {MAX_ROUNDS_CAP}")
            upd["INFRACHAT_MAX_TOOL_ROUNDS"] = str(int(raw))
        if "llm_timeout" in b:
            raw = str(b["llm_timeout"]).strip()
            if raw and (not raw.isdigit() or not 10 <= int(raw) <= agent.MAX_LLM_TIMEOUT):
                raise cfg.ConfigError(f"provider timeout must be a number of seconds between 10 and {agent.MAX_LLM_TIMEOUT}")
            upd["INFRACHAT_LLM_TIMEOUT"] = str(int(raw)) if raw else None
        if "streaming" in b:
            upd["INFRACHAT_STREAMING"] = "1" if b["streaming"] else "0"
        if "log_level" in b:
            lvl = str(b["log_level"] or "").strip().lower()
            if lvl and lvl not in llmlog.LEVELS:
                raise cfg.ConfigError(f"log detail must be one of: {', '.join(llmlog.LEVELS)}")
            upd["INFRACHAT_LOG_LEVEL"] = None if lvl in ("", "info") else lvl
        if "router_heuristic" in b:
            upd["INFRACHAT_ROUTER_HEURISTIC"] = "1" if b["router_heuristic"] else "0"
        if "cache_enabled" in b:
            upd["INFRACHAT_CACHE"] = "1" if b["cache_enabled"] else "0"
        if "cache_ttl" in b:
            raw = str(b["cache_ttl"]).strip()
            if raw and (not raw.isdigit() or not 1 <= int(raw) <= 86400 * 30):
                raise cfg.ConfigError("cache lifetime must be a number of seconds between 1 and 2592000")
            upd["INFRACHAT_CACHE_TTL"] = str(int(raw)) if raw else None
        if "redis_url" in b and cfg.MASK not in str(b["redis_url"] or ""):  # masked = unchanged
            url = str(b["redis_url"] or "").strip()
            if url and urlparse(url).scheme not in ("redis", "rediss", "unix"):
                raise cfg.ConfigError("Redis URL must start with redis://, rediss:// or unix://")
            upd["INFRACHAT_REDIS_URL"] = url or None
        if "memory_enabled" in b:
            upd["INFRACHAT_MEMORY"] = "1" if b["memory_enabled"] else "0"
        if "memory_provider" in b:
            prov = str(b["memory_provider"] or "").strip()
            if prov and prov not in provider_names():
                raise cfg.ConfigError(f"unknown or unconfigured provider for the memory: {prov}")
            upd["INFRACHAT_MEMORY_PROVIDER"] = prov or None
        for key, var, (lo, hi), what in (("memory_facts", "INFRACHAT_MEMORY_FACTS", MEMORY_FACTS_RANGE, "memory facts per request"),
                                         ("memory_chars", "INFRACHAT_MEMORY_CHARS", MEMORY_CHARS_RANGE, "memory characters per request"),
                                         ("memory_chunk", "INFRACHAT_MEMORY_CHUNK", (2000, 500000), "memory extraction chunk"),
                                         ("attach_chars", "INFRACHAT_ATTACH_CHARS", (1000, 1000000), "attachment characters per message"),
                                         ("history_chars", "INFRACHAT_HISTORY_CHARS", HISTORY_RANGE, "conversation characters per call")):
            if key in b:
                raw = str(b[key] if b[key] is not None else "").strip()
                if raw and (not raw.isdigit() or not lo <= int(raw) <= hi):
                    raise cfg.ConfigError(f"{what} must be an integer between {lo} and {hi}")
                upd[var] = str(int(raw)) if raw else None
        if "memory_model" in b:
            model = str(b["memory_model"] or "").strip()
            if len(model) > 200 or any(ch.isspace() for ch in model):
                raise cfg.ConfigError("invalid memory model name")
            upd["INFRACHAT_MEMORY_MODEL"] = model or None
        for key, var in (("web_search", "INFRACHAT_WEB_SEARCH"), ("software_versions", "INFRACHAT_SOFTWARE_VERSIONS")):
            if key in b:
                upd[var] = "1" if b[key] else "0"
        if "searxng_url" in b:
            url = str(b["searxng_url"] or "").strip().rstrip("/")
            if url and (urlparse(url).scheme not in ("http", "https") or not urlparse(url).hostname):
                raise cfg.ConfigError("the SearXNG URL must start with http:// or https://")
            upd["INFRACHAT_SEARXNG_URL"] = url or None
        if "web_proxy" in b:
            px = str(b["web_proxy"] or "").strip()
            if px and (urlparse(px).scheme not in ("http", "https") or not urlparse(px).hostname):
                raise cfg.ConfigError("the proxy must be like http://proxy.example.com:8080")
            upd["INFRACHAT_WEB_PROXY"] = px or None
        if "web_ca_bundle" in b:
            ca = str(b["web_ca_bundle"] or "").strip()
            if ca and not os.path.isfile(ca):
                raise cfg.ConfigError(f"CA bundle not found in the container: {ca} (mount it in docker-compose.yml)")
            upd["INFRACHAT_WEB_CA_BUNDLE"] = ca or None
        if "memory_embed_model" in b:
            model = str(b["memory_embed_model"] or "").strip()
            if len(model) > 200 or any(ch.isspace() for ch in model):
                raise cfg.ConfigError("invalid embedding model name")
            upd["INFRACHAT_MEMORY_EMBED_MODEL"] = model or None
        if "vision_provider" in b:
            prov = str(b["vision_provider"] or "").strip()
            if prov and prov not in provider_names():
                raise cfg.ConfigError(f"unknown or unconfigured provider for images: {prov}")
            upd["INFRACHAT_VISION_PROVIDER"] = prov or None
        if "vision_model" in b:
            model = str(b["vision_model"] or "").strip()
            if len(model) > 200 or any(ch.isspace() for ch in model):
                raise cfg.ConfigError("invalid vision model name")
            upd["INFRACHAT_VISION_MODEL"] = model or None
        if "allowed_origins" in b:
            try:
                origins = sorted({normalize_origin(x) for x in re.split(r"[,\s]+", str(b["allowed_origins"] or "")) if x})
            except ValueError as exc:
                raise cfg.ConfigError(str(exc)) from exc
            upd["INFRACHAT_ALLOWED_ORIGINS"] = ",".join(origins) or None
        cfg.set_env(upd)

    out = await asyncio.to_thread(apply_config, fn)
    if memory_enabled() and any(k.startswith("memory_") for k in b):
        threading.Thread(target=memory_backfill, daemon=True).start()
    return out


@app.post("/api/config/cache/clear")
async def clear_cache():
    return await asyncio.to_thread(apply_config, cache.CACHE.clear)


@app.put("/api/config/linux")
async def put_linux(request: Request):
    b = await request.json()

    def fn() -> None:
        cfg.set_env({"UXMCP_MCP_DOCKER_IMAGE": agent._validate_image(str(b.get("image", "")).strip())})

    return await asyncio.to_thread(apply_config, fn, "linux")


@app.post("/api/config/servers")
async def add_server(request: Request):
    b = await request.json()

    def fn() -> None:
        servers = cfg.read_servers()
        cfg.write_servers(servers + [cfg.clean_server(b)], len(servers))

    return await asyncio.to_thread(apply_config, fn, "linux")


@app.put("/api/config/servers/{i}")
async def put_server(i: int, request: Request):
    b = await request.json()

    def fn() -> None:
        servers = cfg.read_servers()
        if not 1 <= i <= len(servers):
            raise cfg.ConfigError("server does not exist")
        servers[i - 1] = cfg.clean_server(b, servers[i - 1])
        cfg.write_servers(servers, len(servers))

    return await asyncio.to_thread(apply_config, fn, "linux")


@app.delete("/api/config/servers/{i}")
async def delete_server(i: int):
    def fn() -> None:
        servers = cfg.read_servers()
        if not 1 <= i <= len(servers):
            raise cfg.ConfigError("server does not exist")
        n = len(servers)
        del servers[i - 1]
        cfg.write_servers(servers, n)

    return await asyncio.to_thread(apply_config, fn, "linux")


@app.post("/api/config/mcp/{domain}/restart")
async def restart(domain: str):
    if domain not in STARTERS:
        return JSONResponse({"error": "unknown MCP"}, status_code=404)
    return await asyncio.to_thread(apply_config, lambda: None, domain)


# Angular static files (registered last: /api routes take precedence).
# ── Memory API ────────────────────────────────────────────────────────────────
def _mem_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, KeyError):
        return JSONResponse({"error": str(exc).strip("'")}, status_code=404)
    return JSONResponse({"error": str(exc)}, status_code=400)


def _audit_fact(action: str, f: dict) -> None:
    """Private facts are audited without their value: the audit trail is visible to every user."""
    detail = {"id": f.get("id"), "entity": f.get("entity", ""), "attribute": f.get("attribute", "")}
    if not f.get("private"):
        detail.update(value=f.get("value", ""), statement=f.get("statement", ""))
    audit("memory", action, target=f"{f.get('entity', '')} · {f.get('attribute', '')}", detail=detail)


@app.get("/api/memory")
async def memory_list(q: str = "", kind: str = "", scope: str = ""):
    ents = await asyncio.to_thread(memory.MEMORY.listing, current_user(), q[:200], kind, scope)
    return {"entities": ents, "kinds": list(memory.KINDS)}


@app.get("/api/memory/graph")
async def memory_graph():
    return await asyncio.to_thread(memory.MEMORY.graph, current_user())


@app.get("/api/memory/status")
async def memory_status():
    def get() -> dict:
        provider = os.getenv("INFRACHAT_MEMORY_PROVIDER", "").strip() or S.provider
        model = os.getenv("INFRACHAT_MEMORY_MODEL", "").strip() or (S.model if provider == S.provider else "")
        chats = sum(1 for _ in CHATS_DIR.glob("*.json")) if CHATS_DIR.is_dir() else 0
        return {"enabled": memory_enabled(), "provider": provider, "model": model or "(provider default)",
                "chats": chats, **memory.MEMORY.stats(), **LEARNER.status()}
    return await asyncio.to_thread(get)


def memory_rescan_now(everything: bool) -> int:
    """Queue the chats for the extractor: those with unread messages (or read by an older extractor), or every
    chat from the start."""
    if everything:
        memory.MEMORY.forget_scans()
    return memory_backfill()


memory.RESCAN = memory_rescan_now   # the memory_rescan tool of the chat model


@app.post("/api/memory/rescan")
async def memory_rescan(request: Request):
    """Read the history again: only the new messages, or (`all`) every chat from the start."""
    b = await request.json() if (await request.body()) else {}
    if not memory_enabled():
        return JSONResponse({"error": "the memory is turned off (Configuration > General)"}, status_code=409)
    n = await asyncio.to_thread(memory_rescan_now, bool(b.get("all")))
    audit("memory", "rescan", target="all" if b.get("all") else "new", detail={"queued": n})
    return {"queued": n}


@app.post("/api/memory/facts")
async def memory_add(request: Request):
    b = await request.json()
    user = current_user()
    try:
        r = await asyncio.to_thread(lambda: memory.MEMORY.save(
            str(b.get("subject", "")), str(b.get("attribute", "")), str(b.get("value", "")),
            statement=str(b.get("statement", "")), kind=str(b.get("kind", "")), related=str(b.get("related", "") or ""),
            single=not b.get("multi_valued"), private_to=user if b.get("private") else "", confidence=1.0,
            source="user", author=user))
    except (ValueError, TypeError) as exc:
        return _mem_error(exc)
    if r["action"] == "skipped":
        return JSONResponse({"error": r.get("reason", "not saved")}, status_code=400)
    f = memory.MEMORY.fact(r["id"], user) or {}
    _audit_fact("fact.add", f)
    return {**r, "fact": f}


@app.put("/api/memory/facts/{fid}")
async def memory_edit(fid: int, request: Request):
    b = await request.json()
    user = current_user()
    try:
        f = await asyncio.to_thread(lambda: memory.MEMORY.update_fact(
            fid, user, attribute=b.get("attribute"), value=b.get("value"), statement=b.get("statement"),
            private=b.get("private"), related=b.get("related")))
    except (KeyError, ValueError) as exc:
        return _mem_error(exc)
    _audit_fact("fact.edit", f)
    return {"fact": f}


@app.delete("/api/memory/facts/{fid}")
async def memory_delete(fid: int):
    try:
        f = await asyncio.to_thread(memory.MEMORY.delete_fact, fid, current_user())
    except KeyError as exc:
        return _mem_error(exc)
    _audit_fact("fact.delete", f)
    return {"ok": True}


@app.post("/api/memory/facts/{fid}/dispute")
async def memory_dispute(fid: int, request: Request):
    """Mark a fact as wrong ({"wrong": true}, the default) or clear the mark: a wrong fact is no longer given to the
    model and is offered for deletion in the cleanup."""
    b = await request.json() if await request.body() else {}
    wrong = bool(b.get("wrong", True)) if isinstance(b, dict) else True
    try:
        f = await asyncio.to_thread(memory.MEMORY.dispute_fact, fid, current_user(), wrong)
    except KeyError as exc:
        return _mem_error(exc)
    _audit_fact("fact.dispute" if wrong else "fact.confirm", f)
    return {"fact": f}


@app.get("/api/memory/cleanup")
async def memory_cleanup():
    """Suggested fixes: facts marked wrong, near-duplicates, general facts that belong to a known entity."""
    return {"suggestions": await asyncio.to_thread(memory.MEMORY.cleanup, current_user())}


@app.post("/api/memory/cleanup")
async def memory_cleanup_apply(request: Request):
    """Apply one suggestion: the body is its `op` ({"op": "delete", "fact": id} or {"op": "move", ...})."""
    b = await request.json()
    user = current_user()
    before = memory.MEMORY.fact(int(b.get("fact") or 0), user) if isinstance(b, dict) else None
    try:
        r = await asyncio.to_thread(memory.MEMORY.apply_cleanup, b, user)
    except (KeyError, ValueError, TypeError) as exc:
        return _mem_error(exc)
    if before:
        _audit_fact("fact.delete" if b["op"] == "delete" else "fact.move", {**before, **(
            {"entity": f"{before['entity']} → {b.get('entity')}"} if b["op"] == "move" else {})})
    return r


@app.put("/api/memory/entities/{eid}")
async def memory_entity_edit(eid: int, request: Request):
    b = await request.json()
    aliases = b.get("aliases")
    if isinstance(aliases, str):
        aliases = [a for a in re.split(r"[,\n]+", aliases)]
    try:
        await asyncio.to_thread(memory.MEMORY.update_entity, eid, b.get("name"), b.get("kind"), aliases)
    except (KeyError, ValueError) as exc:
        return _mem_error(exc)
    audit("memory", "entity.edit", target=str(b.get("name") or eid), detail={"id": eid, **{k: b[k] for k in ("name", "kind", "aliases") if k in b}})
    return {"ok": True}


@app.delete("/api/memory/entities/{eid}")
async def memory_entity_delete(eid: int):
    user = current_user()
    others = memory.MEMORY.q("SELECT COUNT(*) FROM facts WHERE entity_id=? AND scope='private' AND owner<>?", [eid, user])
    if others and others[0][0]:
        return JSONResponse({"error": "other users keep private facts about this entity: delete your facts one by one"},
                            status_code=409)
    try:
        n = await asyncio.to_thread(memory.MEMORY.delete_entity, eid)
    except KeyError as exc:
        return _mem_error(exc)
    audit("memory", "entity.delete", target=str(eid), detail={"id": eid, "facts": n})
    return {"ok": True, "facts": n}


# recipes and documents
def _mem_body_private(b: dict, user: str) -> str:
    return user if b.get("private") else ""


@app.get("/api/memory/recipes")
async def recipes_list(q: str = ""):
    return {"recipes": await asyncio.to_thread(memory.MEMORY.recipes, current_user(), q[:200])}


@app.post("/api/memory/recipes")
async def recipe_add(request: Request):
    b = await request.json()
    user = current_user()
    try:
        r = await asyncio.to_thread(lambda: memory.MEMORY.save_recipe(
            str(b.get("name", "")), str(b.get("steps", "")), goal=str(b.get("goal", "")),
            applies_to=str(b.get("applies_to", "")), params=b.get("params"), verify=str(b.get("verify", "")),
            tags=str(b.get("tags", "")), private_to=_mem_body_private(b, user), source="user", author=user))
    except (ValueError, TypeError) as exc:
        return _mem_error(exc)
    if r["action"] == "skipped":
        return JSONResponse({"error": r.get("reason", "not saved")}, status_code=400)
    rec = memory.MEMORY.recipe(r["id"], user) or {}
    audit("memory", "recipe.add" if r["action"] == "added" else "recipe.edit", target=rec.get("name", ""), detail={"id": r["id"]})
    return {**r, "recipe": rec}


@app.put("/api/memory/recipes/{rid}")
async def recipe_edit(rid: int, request: Request):
    b = await request.json()
    user = current_user()
    try:
        cur = memory.MEMORY.recipe(rid, user)
        if cur is None:
            raise KeyError("recipe not found")
        if "private" in b and bool(b["private"]) != cur["private"]:
            await asyncio.to_thread(memory.MEMORY.set_recipe_private, rid, user, bool(b["private"]))
        if any(k in b for k in ("name", "steps", "goal", "applies_to", "params", "verify", "tags")):
            r = await asyncio.to_thread(lambda: memory.MEMORY.save_recipe(
                str(b.get("name", cur["name"])), str(b.get("steps", cur["steps"])), goal=str(b.get("goal", cur["goal"])),
                applies_to=str(b.get("applies_to", cur["applies_to"])), params=b.get("params", cur["params"]),
                verify=str(b.get("verify", cur["verify"])), tags=str(b.get("tags", cur["tags"])), source="user",
                author=user, rid=rid, user=user))
            if r["action"] == "skipped":
                return JSONResponse({"error": r.get("reason", "not saved")}, status_code=400)
    except (KeyError, ValueError, TypeError) as exc:
        return _mem_error(exc)
    rec = memory.MEMORY.recipe(rid, user) or {}
    audit("memory", "recipe.edit", target=rec.get("name", ""), detail={"id": rid, "private": rec.get("private")})
    return {"recipe": rec}


@app.delete("/api/memory/recipes/{rid}")
async def recipe_delete(rid: int):
    try:
        r = await asyncio.to_thread(memory.MEMORY.delete_recipe, rid, current_user())
    except KeyError as exc:
        return _mem_error(exc)
    audit("memory", "recipe.delete", target=r["name"], detail={"id": rid})
    return {"ok": True}


@app.get("/api/memory/documents")
async def documents_list(q: str = ""):
    return {"documents": await asyncio.to_thread(memory.MEMORY.documents, current_user(), q[:200]),
            "kinds": list(memory.DOC_KINDS)}


@app.get("/api/memory/documents/{did}")
async def document_get(did: int, download: int = 0):
    d = await asyncio.to_thread(memory.MEMORY.document, did, current_user())
    if d is None:
        return JSONResponse({"error": "document not found"}, status_code=404)
    if download:
        return Response(d["content"], media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{attachments.safe_name(d["name"])}"',
                                 "X-Content-Type-Options": "nosniff"})
    return {"document": d}


@app.post("/api/memory/documents")
async def document_add(request: Request):
    b = await request.json()
    user = current_user()
    try:
        r = await asyncio.to_thread(lambda: memory.MEMORY.save_document(
            str(b.get("name", "")), str(b.get("content", "")), kind=str(b.get("kind", "")),
            entity=str(b.get("entity", "") or ""), description=str(b.get("description", "")),
            private_to=_mem_body_private(b, user), source="user", author=user))
    except (ValueError, TypeError) as exc:
        return _mem_error(exc)
    if r["action"] == "skipped":
        return JSONResponse({"error": r.get("reason", "not saved")}, status_code=400)
    d = memory.MEMORY.document(r["id"], user) or {}
    audit("memory", "document.add" if r["action"] == "added" else "document.edit", target=d.get("name", ""),
          detail={"id": r["id"], "kind": d.get("kind"), "size": d.get("size")})
    return {**r, "document": {k: v for k, v in d.items() if k != "content"}}


@app.put("/api/memory/documents/{did}")
async def document_edit(did: int, request: Request):
    b = await request.json()
    user = current_user()
    try:
        cur = memory.MEMORY.document(did, user)
        if cur is None:
            raise KeyError("document not found")
        if "private" in b and bool(b["private"]) != cur["private"]:
            await asyncio.to_thread(memory.MEMORY.set_document_private, did, user, bool(b["private"]))
        if any(k in b for k in ("name", "content", "kind", "entity", "description")):
            r = await asyncio.to_thread(lambda: memory.MEMORY.save_document(
                str(b.get("name", cur["name"])), str(b.get("content", cur["content"])), kind=str(b.get("kind", cur["kind"])),
                entity=str(b.get("entity", cur["entity"] or "") or ""), description=str(b.get("description", cur["description"])),
                source="user", author=user, did=did, user=user))
            if r["action"] == "skipped":
                return JSONResponse({"error": r.get("reason", "not saved")}, status_code=400)
    except (KeyError, ValueError, TypeError) as exc:
        return _mem_error(exc)
    d = memory.MEMORY.document(did, user) or {}
    audit("memory", "document.edit", target=d.get("name", ""), detail={"id": did, "private": d.get("private")})
    return {"document": {k: v for k, v in d.items() if k != "content"}}


@app.delete("/api/memory/documents/{did}")
async def document_delete(did: int):
    try:
        d = await asyncio.to_thread(memory.MEMORY.delete_document, did, current_user())
    except KeyError as exc:
        return _mem_error(exc)
    audit("memory", "document.delete", target=d["name"], detail={"id": did})
    return {"ok": True}


@app.get("/api/memory/export")
async def memory_export():
    """The memory as a JSON file: every shared fact, recipe and document plus the caller's private ones, and the scan
    bookkeeping."""
    user = current_user()
    data = await asyncio.to_thread(memory.MEMORY.export, user)
    audit("memory", "export", detail={"entities": len(data["entities"]), "facts": len(data["facts"]),
                                           "recipes": len(data["recipes"]), "documents": len(data["documents"])})
    name = f"infrachat-memory-{time.strftime('%Y%m%d-%H%M%S')}.json"
    return Response(json.dumps(data, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/memory/import")
async def memory_import(request: Request):
    """Merge an export into the memory: new entities, facts, recipes and documents are added, what is already known
    is kept."""
    body = await request.body()
    if len(body) > 50 * 1024 * 1024:
        return JSONResponse({"error": "file too large (max 50 MB)"}, status_code=413)
    try:
        data = json.loads(body or b"{}")
        r = await asyncio.to_thread(memory.MEMORY.import_, data, current_user())
    except (ValueError, TypeError, KeyError) as exc:
        return JSONResponse({"error": f"not a valid InfraChat memory export: {exc}"}, status_code=400)
    audit("memory", "import", detail=r)
    return r


# ── prompt library (1.15) ────────────────────────────────────────────────────
async def _json_object(request: Request, limit: int = 256 * 1024) -> dict:
    body = await request.body()
    if len(body) > limit:
        raise ValueError(f"request too large (max {limit // 1024} KB)")
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("not valid JSON") from None
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def _prompt_choices() -> dict:
    """What the @server and @vm variables offer: the SSH servers, and the VMs / containers known to the memory or
    linked to an SSH server."""
    smap = hosts.server_map()
    servers = sorted({s["label"] for s in smap.values() if s["label"]}, key=str.lower)
    vms = {s["label"] for s in smap.values() if s.get("vmid")}
    try:
        vms |= {r["name"] for r in memory.MEMORY.q("SELECT name FROM entities WHERE kind IN ('vm', 'container')")}
    except Exception as exc:  # noqa: BLE001 - the list is a convenience, never a reason to fail
        print(f"[warn] prompt choices: VMs from the memory not available: {exc}", flush=True)
    return {"servers": servers, "vms": sorted(vms, key=str.lower)}


def _render_prompt(text: str, values: Any) -> str:
    """Render with the values checked: @server must be one of the configured servers (by label or address)."""
    if not isinstance(values, dict):
        raise ValueError("values must be an object {name: value}")
    smap = hosts.server_map()
    servers = {s["label"] for s in smap.values()} | {s["host"] for s in smap.values()}
    return prompts.render(text, values, servers=servers or None)


def _prompt_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, prompts.PromptError):
        return JSONResponse({"error": "some fields are missing or not valid", "fields": exc.fields}, status_code=422)
    if isinstance(exc, KeyError):
        return JSONResponse({"error": str(exc).strip("'")}, status_code=404)
    return JSONResponse({"error": str(exc)}, status_code=400)


def _prompt_body(b: dict, old: Optional[dict] = None) -> dict:
    # Without sign-in there is no owner, so a "private" prompt would be invisible to everybody: it is shared.
    return prompts.prepare(b, old, can_be_private=bool(current_user()), looks_secret=memory.secret_hint)


@app.get("/api/prompts")
async def prompts_list(q: str = ""):
    items = await asyncio.to_thread(store.STORE.prompts, current_user())
    if q.strip():
        items = [p for p in items if prompts.matches(p, q[:200])]
    return {"prompts": items, "modes": [m for m in prompts.MODES if m]}


@app.get("/api/prompts/choices")
async def prompts_choices():
    return await asyncio.to_thread(_prompt_choices)


@app.get("/api/prompts/export")
async def prompts_export():
    """The caller's prompts (shared ones and their private ones) as a JSON file."""
    items = await asyncio.to_thread(store.STORE.prompts, current_user())
    audit("prompt", "export", detail={"prompts": len(items)})
    name = f"infrachat-prompts-{time.strftime('%Y%m%d-%H%M%S')}.json"
    return Response(json.dumps(prompts.export(items), ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/prompts/import")
async def prompts_import(request: Request):
    """Add the prompts of an export. A prompt whose name is already used in the same place (shared, or private to the
    caller) is skipped; the variables are extracted again from each text."""
    user = current_user()
    try:
        items = prompts.import_items(await _json_object(request, limit=10 * 1024 * 1024))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    added, skipped = 0, []
    for raw in items:
        try:
            await asyncio.to_thread(store.STORE.save_prompt, _prompt_body(raw), user)
            added += 1
        except (ValueError, TypeError) as exc:
            skipped.append({"name": str(raw.get("name", ""))[:120], "reason": str(exc)})
    audit("prompt", "import", detail={"added": added, "skipped": len(skipped)})
    return {"added": added, "skipped": skipped}


@app.post("/api/prompts/parse")
async def prompts_parse(request: Request):
    """Variables, errors and warnings of a text (the editor's live view, and messages written in the chat)."""
    try:
        b = await _json_object(request)
    except ValueError as exc:
        return _prompt_error(exc)
    return prompts.parse(str(b.get("text") or ""))


@app.post("/api/prompts/generalize")
async def prompts_generalize(request: Request):
    """🪄 Make generic: the concrete values of `text` (host name, addresses, sizes, users, passwords...) become
    [variables], without the model. `overrides` {id: {use, name, default}} and `extra` (values picked by hand) are the
    choices made in the preview. Nothing is saved or audited here: saving the result is (POST /api/prompts)."""
    try:
        b = await _json_object(request)
        servers = set()
        for s in hosts.server_map().values():
            servers |= {s["label"], s["host"]}
        extra = b.get("extra") or []
        if not isinstance(extra, list):
            raise ValueError("extra must be a list of values")
        # pure CPU work on up to MAX_TEXT characters: off the event loop
        out = await asyncio.to_thread(prompts.generalize, str(b.get("text") or ""), servers=servers,
                                      overrides=b.get("overrides") or {}, extra=[str(x) for x in extra],
                                      looks_secret=memory.looks_secret)
    except (ValueError, TypeError) as exc:
        return _prompt_error(exc)
    hidden = [v["default"] or "" for v in out["variables"]]
    hint = memory.secret_hint(prompts.strip_variables(out["text"]), *hidden)
    if hint:
        out["warnings"].append({"line": 0, "message": f"the text still looks like it contains a secret: {hint}. "
                                                      "Pick it with “make it a variable”"})
    return out


@app.post("/api/prompts/render")
async def prompts_render(request: Request):
    """The text with the variables filled in: of a saved prompt (`id`, counted as a use) or of `text` (a message
    written in the chat). Missing or invalid fields: 422 with `fields`."""
    user = current_user()
    try:
        b = await _json_object(request)
        values = b.get("values") or {}
        if b.get("id") is not None:
            p = await asyncio.to_thread(store.STORE.prompt, int(b["id"]), user)
            if p is None:
                raise KeyError("prompt not found")
            out = _render_prompt(p["text"], values)
            await asyncio.to_thread(store.STORE.prompt_used, p["id"])
            audit("prompt", "use", target=p["name"], detail={"id": p["id"], "values": values})
            return {"text": out, "mode": p["mode"], "prompt": {"id": p["id"], "name": p["name"]}}
        return {"text": _render_prompt(str(b.get("text") or ""), values), "mode": ""}
    except (prompts.PromptError, KeyError, ValueError, TypeError) as exc:
        return _prompt_error(exc)


def _write_prompt(msgs: list, complete, step) -> tuple[dict, dict, int]:
    """The model writes the template: `complete(messages)` returns its reply, `step(text)` tells what is happening.
    When the reply is not a template, or its [variables] have syntax errors, the model is asked once to fix it."""
    draft: dict = {}
    parsed: dict = {}
    tries = 0
    for tries in (1, 2):
        step(f"asking {S.model} to write the template" if tries == 1 else f"asking {S.model} again (last try)")
        raw = complete(msgs)
        try:
            draft = prompts.parse_generated(raw)
        except ValueError as exc:
            if tries == 2:
                raise
            step(f"the reply is not a template ({exc}): asking to answer with the JSON object only")
            msgs = msgs + [{"role": "assistant", "content": raw},
                           {"role": "user", "content": f"{exc}. Reply with the JSON object only."}]
            continue
        parsed = prompts.parse(draft["text"])
        step(f"template “{draft['name']}” received: {len(parsed['variables'])} variables, "
             f"{len(parsed['errors'])} syntax errors")
        if not parsed["errors"] or tries == 2:
            break
        step("asking to fix the syntax of the variables")
        msgs = msgs + [{"role": "assistant", "content": raw},
                       {"role": "user", "content": prompts.fix_request(parsed["errors"])}]
    return draft, parsed, tries


def _generate_failed(source: str, exc: BaseException) -> dict:
    log(f"prompt generate: failed: {type(exc).__name__}: {str(exc)[:300]}")
    audit("prompt", "generate", status="error", detail={"from": source, "error": str(exc)[:300]})
    return {"error": f"the model could not write the prompt: {exc}"}


def _generate_done(source: str, draft: dict, parsed: dict, tries: int, t0: float) -> dict:
    ms = int((time.perf_counter() - t0) * 1000)
    log(f"prompt generate: done in {ms / 1000:.1f}s, {tries} tries, {len(parsed['variables'])} variables, "
        f"{len(parsed['errors'])} syntax errors left")
    audit("prompt", "generate", target=draft["name"], duration_ms=ms,
          detail={"from": source, "model": S.model, "tries": tries,
                  "variables": [v["name"] for v in parsed["variables"]], "errors": len(parsed["errors"])})
    return {"prompt": draft, **parsed, "model": S.model}


@app.post("/api/prompts/generate")
async def prompts_generate(request: Request):
    """A template written by the chat model, from a description (`goal`) or from a message sent in the chat
    (`message`). It is not saved: the editor opens with it. When the model gets the [variable] syntax wrong it is
    asked once to fix it; what is still wrong is returned in `errors`.

    With `stream: true` the answer is NDJSON, one event per line, so the page shows what is happening: `start`
    (provider, model), `step` (text), `token` (text written by the model), then `done` (the result) or `error`.
    Closing the connection stops the model call."""
    try:
        b = await _json_object(request)
    except ValueError as exc:
        return _prompt_error(exc)
    goal, message = str(b.get("goal") or "").strip(), str(b.get("message") or "").strip()
    if not goal and not message:
        return JSONResponse({"error": "describe what the prompt is for"}, status_code=400)
    if S.llm is None:
        return JSONResponse({"error": "no chat model configured"}, status_code=503)
    source = "message" if message else "goal"
    servers = [s["label"] for s in hosts.server_map().values()]
    msgs = prompts.generator_messages(goal=goal, message=message, servers=servers)
    llm, model, t0 = S.llm, S.model, time.perf_counter()
    log(f"prompt generate: from the {source} ({len(goal or message)} chars), model {S.provider}/{model}, "
        f"{'streamed to the page' if b.get('stream') is True else 'one reply'}")

    def step(text: str) -> None:
        log(f"prompt generate: {text}")

    if b.get("stream") is not True:
        def plain(m: list) -> str:
            resp = llm.chat.completions.create(model=model, messages=m, timeout=agent.llm_timeout())
            return (resp.choices[0].message.content or "") if resp.choices else ""
        try:
            draft, parsed, tries = await asyncio.to_thread(_write_prompt, msgs, plain, step)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            return JSONResponse(_generate_failed(source, exc), status_code=502)
        return _generate_done(source, draft, parsed, tries, t0)

    q: queue.Queue = queue.Queue()
    cancel = threading.Event()

    def streamed_step(text: str) -> None:
        step(text)
        q.put({"ev": "step", "text": text})

    def streamed(m: list) -> str:
        resp = chat_completion(llm, {"model": model, "messages": m, "timeout": agent.llm_timeout()}, cancel,
                               lambda t: q.put({"ev": "token", "text": t}))
        return (resp.choices[0].message.content or "") if resp.choices else ""

    def work() -> None:
        try:
            draft, parsed, tries = _write_prompt(msgs, streamed, streamed_step)
            q.put({"ev": "done", "data": _generate_done(source, draft, parsed, tries, t0)})
        except Cancelled:
            log(f"prompt generate: stopped by the user after {time.perf_counter() - t0:.1f}s")
        except Exception as exc:  # noqa: BLE001 - shown to the user
            q.put({"ev": "error", **_generate_failed(source, exc)})
        finally:
            q.put(None)

    ctx = contextvars.copy_context()   # the audit events keep the user of the request
    threading.Thread(target=ctx.run, args=(work,), daemon=True).start()

    async def events():
        yield json.dumps({"ev": "start", "provider": S.provider, "model": model}) + "\n"
        try:
            while True:
                try:
                    item = await asyncio.to_thread(q.get, True, 0.5)
                except queue.Empty:
                    continue
                if item is None:
                    break
                yield json.dumps(item, ensure_ascii=False) + "\n"
        finally:
            cancel.set()   # also when the page goes away: the model call is stopped

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@app.post("/api/prompts/examples")
async def prompts_examples():
    """Add the example prompts (shared) that are not in the library yet; the ones already there are left alone."""
    user = current_user()
    added = []
    for ex in prompts.EXAMPLES:
        try:
            p = await asyncio.to_thread(store.STORE.save_prompt, _prompt_body({**ex, "private": False}), user)
            added.append(p["name"])
        except ValueError:
            continue   # same name already used
    audit("prompt", "examples", detail={"added": added})
    return {"added": added}


@app.get("/api/prompts/{pid}")
async def prompt_get(pid: int):
    p = await asyncio.to_thread(store.STORE.prompt, pid, current_user())
    if p is None:
        return JSONResponse({"error": "prompt not found"}, status_code=404)
    return {"prompt": p}


@app.post("/api/prompts")
async def prompt_add(request: Request):
    user = current_user()
    try:
        p = await asyncio.to_thread(store.STORE.save_prompt, _prompt_body(await _json_object(request)), user)
    except (ValueError, TypeError) as exc:
        return _prompt_error(exc)
    audit("prompt", "add", target=p["name"], detail={"id": p["id"], "private": p["private"],
                                                      "variables": [v["name"] for v in p["variables"]]})
    return {"prompt": p}


@app.put("/api/prompts/{pid}")
async def prompt_edit(pid: int, request: Request):
    user = current_user()
    try:
        b = await _json_object(request)
        old = await asyncio.to_thread(store.STORE.prompt, pid, user)
        if old is None:
            raise KeyError("prompt not found")
        p = await asyncio.to_thread(store.STORE.save_prompt, _prompt_body(b, old), user, pid)
    except (KeyError, ValueError, TypeError) as exc:
        return _prompt_error(exc)
    changed = sorted(k for k in ("name", "text", "description", "tags", "mode", "private", "variables") if old[k] != p[k])
    audit("prompt", "edit", target=p["name"], detail={"id": pid, "changed": changed, "private": p["private"]})
    return {"prompt": p}


@app.delete("/api/prompts/{pid}")
async def prompt_delete(pid: int):
    try:
        p = await asyncio.to_thread(store.STORE.delete_prompt, pid, current_user())
    except KeyError as exc:
        return _prompt_error(exc)
    audit("prompt", "delete", target=p["name"], detail={"id": pid})
    return {"ok": True}


@app.get("/{path:path}", include_in_schema=False)
async def spa(path: str):
    if path.startswith("api/"):
        return JSONResponse({"error": "not found"}, status_code=404)
    root = STATIC_DIR.resolve()
    f = (root / path).resolve()
    if path and f.is_file() and root in f.parents:
        return FileResponse(f)
    index = root / "index.html"
    if not index.is_file():
        return JSONResponse({"error": f"frontend not built ({STATIC_DIR})"}, status_code=503)
    return FileResponse(index)


# ── Startup ─────────────────────────────────────────────────────────────────────
def main() -> None:
    ap = argparse.ArgumentParser(description="Web GUI for mcp_agent.py")
    ap.add_argument("--host", default=os.getenv("INFRACHAT_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.getenv("INFRACHAT_PORT", "8765")))
    ap.add_argument("--provider", default=os.getenv("INFRACHAT_PROVIDER", "ollama"), )
    ap.add_argument("--model", default=None)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    agent.DEBUG = args.debug

    load_custom_providers()
    try:
        use_provider(args.provider)
    except (ValueError, SystemExit) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)
    if args.model:
        S.model = args.model

    print(f"[*] InfraChat {VERSION}")
    print(f"[*] LLM: {S.provider} — model: {S.model}")
    for domain, starter in (("proxmox", agent.start_proxmox), ("linux", agent.start_linux)):
        print(f"[*] Starting MCP {domain} …")
        try:
            n = S.registry.add(domain, starter(), starter)
            print(f"    ready — {n} tools")
        except Exception as exc:  # noqa: BLE001
            print(f"    [warn] MCP {domain} unavailable: {exc}", file=sys.stderr)
            S.mcp_errors[domain] = str(exc)
    S.available = _available()
    if not S.available:
        # Do not exit: the Configuration page must stay reachable to fix the problem.
        print("[warn] No MCP available: starting anyway so the configuration can be fixed from the GUI.",
              file=sys.stderr)

    store.STORE.purge_sessions()
    threading.Thread(target=memory_backfill, daemon=True).start()   # learn from the chats not read yet
    store.STORE.audit("system", "start", user="system", detail={
        "version": VERSION, "provider": S.provider, "model": S.model, "mcp": S.available,
        "mcp_errors": S.mcp_errors, "auth": auth_enabled()})
    print(f"[*] Authentication: {'LDAP (' + directory.users_dn() + ')' if auth_enabled() else 'OFF (anyone who reaches the port has full access)'}")
    print(f"[*] GUI at http://{args.host}:{args.port}/")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="info" if args.debug else "warning")
    finally:
        S.registry.close()


if __name__ == "__main__":
    main()

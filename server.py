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
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
import uvicorn
from openai import BadRequestError, UnprocessableEntityError

import cache
import config_store as cfg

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
class State:
    def __init__(self) -> None:
        self.llm: Any = None
        self.model = ""
        self.registry = agent.ToolRegistry()
        self.available: list[str] = []
        self.sessions: dict[str, list[dict]] = {}
        self.turn_lock = threading.Lock()   # one LLM turn at a time
        self.cancel = threading.Event()     # stop request for the current turn
        self.mcp_errors: dict[str, str] = {}
        self.events: dict[str, list] = {}   # session -> UI events (to rebuild the history)
        self.provider = "ollama"
        self.base = ""


S = State()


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
    key = cache.make_key("models", S.provider, S.base, os.getenv("OPENAI_BASE_URL", ""), id(S.llm))
    cached = cache.CACHE.get(key)
    if cached:
        return json.loads(cached)
    if S.provider == "ollama":
        models = ollama_models()
    else:
        try:
            models = sorted(m.id for m in S.llm.models.list())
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
        "history": S.sessions.get(sid, []), "events": events,
    }, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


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
    print(f"{time.strftime('%H:%M:%S')} [infrachat] {msg}", flush=True)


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


def run_turn_events(session: str, user_input: str, emit) -> None:
    """Equivalent of agent.run_turn, but emits events instead of printing."""
    history = ensure_loaded(session)
    start_len = len(history)
    t_start = time.perf_counter()
    in_tok = out_tok = 0

    def stopped() -> bool:
        if not S.cancel.is_set():
            return False
        del history[start_len + 1:]  # keep the question, discard partial messages (tool_calls without a response)
        emit("stopped", {"sec": round(time.perf_counter() - t_start, 2)})
        return True

    ctx, recent = agent.recent_context(history, S.registry)  # before adding the new question
    history.append({"role": "user", "content": user_input})
    llm, model, available = S.llm, S.model, S.available
    try:
        domains = run_cancellable(
            lambda: agent.route_request(llm, model, user_input, available, ctx, recent), S.cancel)
    except Cancelled:
        stopped()
        return
    log(f"turn: routed to {domains}")
    emit("route", {"domains": domains})
    tools = S.registry.tools_for(domains)
    system = {"role": "system", "content": agent.build_system_prompt(domains)}
    limit = agent.max_tool_rounds()
    rounds = 0

    while True:
        if stopped():
            return
        if rounds >= limit:
            emit("error", {"message": agent.tool_rounds_message(limit)})
            return
        t0 = time.perf_counter()
        messages = [system] + history  # snapshot: `history` may be trimmed if the user stops
        kwargs: dict[str, Any] = {"model": model, "messages": messages}
        if tools:
            kwargs.update(tools=tools, tool_choice="auto")
        try:
            resp = chat_completion(llm, kwargs, S.cancel, lambda text: emit("token", {"text": text}))
        except Cancelled:
            stopped()
            return
        if not resp.choices:
            raise RuntimeError(f"The model returned no choices: {getattr(resp, 'error', '')}")
        if resp.usage:
            in_tok += resp.usage.prompt_tokens
            out_tok += resp.usage.completion_tokens
            emit("llm", {"sec": round(time.perf_counter() - t0, 2),
                         "prompt": resp.usage.prompt_tokens, "completion": resp.usage.completion_tokens})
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
            log(f"tool: {fn} called")
            emit("tool_call", {"id": tc["id"], "name": fn, "args": args})
            t1 = time.perf_counter()
            try:
                result = run_cancellable(lambda: S.registry.call(fn, args), S.cancel)
            except Cancelled:
                emit("tool_result", {"id": tc["id"], "name": fn, "sec": round(time.perf_counter() - t1, 2), "error": True,
                                     "result": "Cancelled by the user (the operation may still be running on the target)."})
                stopped()
                return
            log(f"tool: {fn} finished in {time.perf_counter() - t1:.1f}s")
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
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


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
    try:
        await asyncio.to_thread(use_provider, name)
    except (ValueError, SystemExit) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        S.turn_lock.release()
    return {"provider": S.provider, "model": S.model}


@app.post("/api/model")
async def set_model(request: Request):
    name = (await request.json()).get("model", "")
    if name not in await asyncio.to_thread(list_models):
        return JSONResponse({"error": "model not available for the current provider"}, status_code=400)
    if not S.turn_lock.acquire(blocking=False):  # never change the model in the middle of a turn
        return JSONResponse({"error": "another request is in progress"}, status_code=409)
    try:
        S.model = name
    finally:
        S.turn_lock.release()
    return {"model": S.model}


@app.get("/api/chats")
async def list_chats() -> list[dict]:
    def scan() -> list[dict]:
        out = []
        for f in CHATS_DIR.glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append({"id": d["id"], "title": d["title"], "updated": d["updated"]})
            except (OSError, ValueError, KeyError):
                continue
        return sorted(out, key=lambda c: c["updated"], reverse=True)
    return await asyncio.to_thread(scan)


@app.get("/api/chats/{sid}")
async def get_chat(sid: str):
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    d = await asyncio.to_thread(load_chat, sid)
    if d is None:
        return JSONResponse({"error": "chat not found"}, status_code=404)
    return {"id": sid, "title": d["title"], "events": d["events"]}


@app.delete("/api/chats/{sid}")
async def delete_chat(sid: str):
    if not _SID_RE.match(sid):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    S.sessions.pop(sid, None)
    S.events.pop(sid, None)
    _chat_file(sid).unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/stop")
async def stop() -> dict:
    S.cancel.set()
    return {"ok": True}


@app.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    text = (body.get("message") or "").strip()
    session = body.get("session") or "default"
    if not _SID_RE.match(session):
        return JSONResponse({"error": "invalid chat id"}, status_code=400)
    if not text:
        return JSONResponse({"error": "empty message"}, status_code=400)
    if not S.available:
        return JSONResponse({"error": "No MCP server is running. Check the Configuration page "
                                      "(MCP servers tab) and restart the MCP."}, status_code=503)
    if not S.turn_lock.acquire(blocking=False):
        return JSONResponse({"error": "another request is in progress"}, status_code=409)
    S.cancel.clear()

    q: "queue.Queue[tuple[str, dict] | None]" = queue.Queue()

    def worker() -> None:
        def emit(ev: str, data: dict) -> None:
            if ev not in ("llm", "token"):  # transient events: not part of the saved history
                S.events.setdefault(session, []).append((ev, data))
            q.put((ev, data))

        try:
            ensure_loaded(session)
            emit("user", {"text": text})
            run_turn_events(session, text, emit)
        except Exception as exc:  # noqa: BLE001
            emit("error", {"message": f"{type(exc).__name__}: {exc}"})
        finally:
            try:
                save_chat(session)
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] failed to save chat: {exc}", file=sys.stderr)
            S.turn_lock.release()
            q.put(None)

    log(f"chat: request received (chat {session}, streaming={'on' if streaming_enabled() else 'off'})")
    threading.Thread(target=worker, daemon=True).start()

    async def stream():
        sent_tokens = 0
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

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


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
        "settings": {"max_tool_rounds": agent.max_tool_rounds(),
                     "default_max_tool_rounds": agent.DEFAULT_MAX_TOOL_ROUNDS,
                     "allowed_origins": ", ".join(sorted(allowed_origins())),
                     "streaming": streaming_enabled(),
                     "router_heuristic": agent.router_heuristic_enabled(),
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
    except (cfg.ConfigError, ValueError, SystemExit) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except OSError as exc:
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
        if "streaming" in b:
            upd["INFRACHAT_STREAMING"] = "1" if b["streaming"] else "0"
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
        if "allowed_origins" in b:
            try:
                origins = sorted({normalize_origin(x) for x in re.split(r"[,\s]+", str(b["allowed_origins"] or "")) if x})
            except ValueError as exc:
                raise cfg.ConfigError(str(exc)) from exc
            upd["INFRACHAT_ALLOWED_ORIGINS"] = ",".join(origins) or None
        cfg.set_env(upd)

    return await asyncio.to_thread(apply_config, fn)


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

    print(f"[*] GUI at http://{args.host}:{args.port}/")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="info" if args.debug else "warning")
    finally:
        S.registry.close()


if __name__ == "__main__":
    main()

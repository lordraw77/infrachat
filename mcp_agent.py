#!/usr/bin/env python3
"""InfraChat agent: Proxmox + Linux SSH.

Merges ttt.py (Proxmox MCP) and qqq.py (Linux SSH MCP). For every request a router
decides from context which MCP servers are needed (proxmox, linux or both) and only
the tools of the selected domains are exposed to the LLM.

Usage:
    python3 mcp_agent.py [--provider PROVIDER] [--model MODEL] [--debug]

.env variables: unchanged from ttt.py (PROXMOX_MCP_*) and qqq.py (UXMCP_*).
For the LLM, the ttt.py name takes precedence, then the qqq.py one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Optional

import cache
from dotenv import load_dotenv
from openai import OpenAI

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE / ".env", override=True)

try:  # optional rate limiter for NVIDIA
    sys.path.insert(0, str(_HERE.parent))
    from nvidia_ratelimit import wrap_if_nvidia
except ImportError:  # pragma: no cover
    def wrap_if_nvidia(provider, client, api_key):  # type: ignore[no-redef]
        return client

P = "PROXMOX_MCP"
DEBUG = False
MAX_TOOL_RESULT = 20000
DEFAULT_MAX_TOOL_ROUNDS = 20


def max_tool_rounds() -> int:
    """Maximum number of tool-call rounds per request (INFRACHAT_MAX_TOOL_ROUNDS, default 20).

    Read on every turn so that changes made from the settings page apply immediately.
    """
    try:
        n = int(os.getenv("INFRACHAT_MAX_TOOL_ROUNDS", ""))
    except ValueError:
        return DEFAULT_MAX_TOOL_ROUNDS
    return n if n > 0 else DEFAULT_MAX_TOOL_ROUNDS


DEFAULT_LLM_TIMEOUT = 600.0
MAX_LLM_TIMEOUT = 86400


def llm_timeout() -> float:
    """Seconds to wait for the model provider (INFRACHAT_LLM_TIMEOUT, default 600).

    For a streamed answer it is the longest silence tolerated between two chunks, for a plain request
    the wait for the whole reply. Read on every call, so the settings page applies it at once."""
    try:
        n = float(os.getenv("INFRACHAT_LLM_TIMEOUT", ""))
    except ValueError:
        return DEFAULT_LLM_TIMEOUT
    return min(n, MAX_LLM_TIMEOUT) if n >= 1 else DEFAULT_LLM_TIMEOUT


def tool_rounds_message(limit: int) -> str:
    return (f"Stopped after {limit} tool-call rounds without a final answer "
            "(limit set in Configuration → Settings, INFRACHAT_MAX_TOOL_ROUNDS).")


def _first(*names: str, default: str = "") -> str:
    """Return the first non-empty value among the given environment variables."""
    for n in names:
        val = os.getenv(n)
        if val:
            return val
    return default


# ── Provider registry ─────────────────────────────────────────────────────────
PROVIDERS: dict[str, dict] = {
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "model": "openrouter/auto"},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-2.0-flash"},
    "cloudflare": {"base_url": None, "model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast"},
    "cerebras": {"base_url": "https://api.cerebras.ai/v1", "model": "llama-3.3-70b"},
    "mistral": {"base_url": "https://api.mistral.ai/v1", "model": "mistral-small-latest"},
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1", "model": "meta/llama-3.3-70b-instruct"},
    "ollama": {"base_url": None, "model": "llama3.2:1b"},
}


def build_client(provider: str) -> tuple[OpenAI, str]:
    cfg = PROVIDERS.get(provider)
    if cfg is None:
        raise ValueError(f"Invalid provider '{provider}'. Available: {', '.join(PROVIDERS)}")
    name = provider.upper()

    if provider == "ollama":
        api_key = "ollama"
        base_url = _first(f"{P}_OLLAMA_HOST", "UXMCP_OLLAMA_BASE_URL", default="http://localhost:11434")
        if not base_url.rstrip("/").endswith("/v1"):
            base_url = base_url.rstrip("/") + "/v1"
    else:
        key_vars = (f"{P}_{name}_API_KEY", f"UXMCP_{name}_API_KEY", f"{name}_API_KEY")
        api_key = _first(*key_vars)
        if not api_key:
            raise ValueError(f"Missing API key for {provider}: {key_vars[2]} (or {key_vars[0]}) in .env")
        if provider == "cloudflare":
            acc = _first(f"{P}_CLOUDFLARE_ACCOUNT_ID", "UXMCP_CLOUDFLARE_ACCOUNT_ID")
            if not acc:
                raise ValueError(f"{P}_CLOUDFLARE_ACCOUNT_ID is required for cloudflare")
            base_url = f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/v1"
        else:
            base_url = cfg["base_url"]

    # Model: global override > per-provider > default
    model = _first(
        f"{name}_MODEL", f"{P}_MODEL", f"{P}_{name}_MODEL", "UXMCP_AGENT_MODEL", f"UXMCP_{name}_DEFAULT_MODEL",
        default=cfg["model"],
    )
    if provider == "ollama":  # local host: ignore HTTP(S)_PROXY/NO_PROXY (urllib/httpx handle CIDRs differently)
        try:
            import httpx
            client = OpenAI(base_url=base_url, api_key=api_key, max_retries=1,
                            http_client=httpx.Client(trust_env=False, timeout=llm_timeout()))
        except ImportError:  # httpx missing: default client (will use the environment's NO_PROXY)
            client = OpenAI(base_url=base_url, api_key=api_key, max_retries=1)
    else:
        client = OpenAI(base_url=base_url, api_key=api_key, max_retries=1)
    return wrap_if_nvidia(provider, client, api_key), model


# ── MCP stdio client (JSON-RPC over docker) ─────────────────────────────────────
_DOCKER_IMAGE_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9._\-/:@]*[a-zA-Z0-9])?$")


def _validate_image(image: str) -> str:
    if not _DOCKER_IMAGE_RE.match(image):
        raise ValueError(f"Invalid Docker image name: {image!r}")
    return image


class MCPClient:
    def __init__(self, name: str, cmd: list[str]) -> None:
        self.name = name
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._lock = threading.Lock()
        self._responses: dict[str, Any] = {}
        self._events: dict[str, threading.Event] = {}
        self._exited = threading.Event()              # set when the process stdout reaches EOF
        self._stderr_tail: deque[str] = deque(maxlen=5)  # last stderr lines, for error messages
        threading.Thread(target=self._read_loop, daemon=True).start()
        self._stderr_thread = threading.Thread(target=self._stderr_loop, daemon=True)
        self._stderr_thread.start()

    @property
    def dead(self) -> bool:
        """True once the MCP process has exited (or closed its stdout)."""
        return self._exited.is_set() or self._proc.poll() is not None

    def _dead_error(self) -> str:
        if self.dead:  # stderr hits EOF when the process exits: let the reader drain the last lines
            self._stderr_thread.join(timeout=1)
        tail = " | ".join(self._stderr_tail)
        return f"[{self.name}] MCP process is not running" + (f" (last output: {tail})" if tail else "")

    def _stderr_loop(self) -> None:
        for line in self._proc.stderr or []:
            line = line.strip()
            if not line:
                continue
            self._stderr_tail.append(line[:300])
            if DEBUG:
                print(f"[{self.name}] {line}", file=sys.stderr)

    def _read_loop(self) -> None:
        for raw in self._proc.stdout or []:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg_id = msg.get("id")
            if msg_id is None:
                continue
            with self._lock:
                self._responses[msg_id] = msg
                ev = self._events.get(msg_id)
            if ev:
                ev.set()
        # EOF: the process is gone. Wake every waiting request so it fails now instead of
        # waiting for its (up to 600 s) timeout.
        self._exited.set()
        with self._lock:
            for ev in self._events.values():
                ev.set()

    def _write(self, msg: dict) -> None:
        if not self._proc.stdin or self.dead:
            raise RuntimeError(self._dead_error())
        try:
            self._proc.stdin.write(json.dumps(msg) + "\n")
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:  # broken pipe / closed file
            raise RuntimeError(self._dead_error()) from exc

    def _rpc(self, method: str, params: Optional[dict] = None, timeout: float = 60) -> Any:
        req_id = str(uuid.uuid4())
        req: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params:
            req["params"] = params
        if self.dead:
            raise RuntimeError(self._dead_error())
        ev = threading.Event()
        with self._lock:
            self._events[req_id] = ev
        try:
            self._write(req)
        except Exception:
            with self._lock:
                self._events.pop(req_id, None)
            raise
        if not ev.wait(timeout):
            with self._lock:
                self._events.pop(req_id, None)
                self._responses.pop(req_id, None)
            raise TimeoutError(f"[{self.name}] timeout on '{method}'")
        with self._lock:
            resp = self._responses.pop(req_id, None)
            self._events.pop(req_id, None)
        if resp is None:  # woken by the read loop because the process exited
            raise RuntimeError(self._dead_error())
        if "error" in resp:
            raise RuntimeError(f"[{self.name}] MCP error: {resp['error']}")
        return resp.get("result")

    def initialize(self) -> None:
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "clientInfo": {"name": "mcp-agent", "version": "1.0.0"},
        }, timeout=float(os.getenv("INFRACHAT_MCP_INIT_TIMEOUT", "300")))  # includes the image pull, if any
        self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> list[dict]:
        result = self._rpc("tools/list")
        return result.get("tools", []) if result else []

    def call_tool(self, name: str, arguments: dict) -> str:
        result = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=600)
        if not isinstance(result, dict):
            return str(result)
        content = result.get("content", [])
        if isinstance(content, list):
            parts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if parts:
                return "\n".join(parts)
        return json.dumps(result)

    def close(self) -> None:
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.wait(timeout=5)
        except Exception:
            self._proc.kill()


def _net_args() -> list[str]:
    """Network for the MCP containers (e.g. INFRACHAT_MCP_NETWORK=host if the Docker bridge NAT does not work)."""
    net = os.getenv("INFRACHAT_MCP_NETWORK", "").strip()
    if net and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", net):
        raise ValueError(f"Invalid INFRACHAT_MCP_NETWORK: {net!r}")
    return ["--network", net] if net else []


def start_proxmox() -> MCPClient:
    image = _validate_image(os.getenv(f"{P}_DOCKER_IMAGE", "lordraw/proxmox-mcp:latest"))
    cmd = ["docker", "run", "--rm", "-i", *_net_args()]
    for var in ("HOST", "PORT", "USER", "PASSWORD", "VERIFY_SSL", "TOKEN_ID", "TOKEN_SECRET"):
        val = os.getenv(f"{P}_{var}")
        if val:
            cmd += ["-e", f"PROXMOX_{var}={val}", "-e", f"PROXMOX_MCP_{var}={val}"]
    cmd.append(image)
    return MCPClient("proxmox", cmd)


def start_linux() -> MCPClient:
    image = _validate_image(os.getenv("UXMCP_MCP_DOCKER_IMAGE", "lordraw/linux-mcp:latest"))
    ssh_dir = os.path.expanduser(os.getenv("UXMCP_MCP_SSH_KEY_DIR", "~/.ssh"))
    cmd = [
        "docker", "run", "--rm", "-i", *_net_args(),
        "--env-file", str(_HERE / ".env"),
        "-v", f"{ssh_dir}:/root/.ssh:ro",
    ]
    # Pass the already-parsed values explicitly: `docker run --env-file` does not understand the
    # quoting used in .env, so a quoted value (e.g. a password with a space or a quote) would
    # otherwise reach the container with the quote characters included. -e overrides --env-file.
    # The MCP image reads UXMCP_SERVER_N_*; SERVER_N_* is kept for older image versions.
    idx = 1
    while os.getenv(f"UXMCP_SERVER_{idx}_HOST"):
        for sfx in ("LABEL", "HOST", "PORT", "USER", "PASSWORD", "KEY_PATH", "SUDO_PASSWORD", "VMID", "TAGS"):
            val = os.getenv(f"UXMCP_SERVER_{idx}_{sfx}")
            if val is not None:
                cmd += ["-e", f"UXMCP_SERVER_{idx}_{sfx}={val}", "-e", f"SERVER_{idx}_{sfx}={val}"]
        idx += 1
    cmd.append(image)
    return MCPClient("linux", cmd)


# ── Tool registry per domain ─────────────────────────────────────────────────
class ToolRegistry:
    """Collects the tools of several MCP servers and routes calls to the right client."""

    # The three dicts below are copy-on-write: they are never mutated in place, only
    # replaced by a new dict under self._lock. Readers (the web server's status endpoint,
    # the agent loop) can therefore read them without locking and always see a consistent
    # snapshot, even while an MCP is being restarted.
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._revive_lock = threading.Lock()
        self._starters: dict[str, Any] = {}   # domain -> callable that starts a fresh client
        self.clients: dict[str, MCPClient] = {}
        self.by_domain: dict[str, list[dict]] = {}   # domain -> tools in OpenAI format
        self._route: dict[str, tuple[str, str]] = {}  # exposed name -> (domain, original name)

    def add(self, domain: str, client: MCPClient, starter: Any = None) -> int:
        """Register (or replace) the MCP of a domain. The slow part runs outside the lock.

        `starter` (optional) lets the registry restart the MCP by itself if it dies."""
        try:
            client.initialize()
            tools = client.list_tools()
        except Exception:
            client.close()  # do not leak the docker process of a client that failed to start
            raise
        with self._lock:
            route = {k: v for k, v in self._route.items() if v[0] != domain}
            exposed = []
            for t in tools:
                name = t["name"]
                if name in route:  # name collision between MCPs: prefix with the domain
                    name = f"{domain}__{name}"
                route[name] = (domain, t["name"])
                exposed.append({
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": t.get("description", ""),
                        "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
                    },
                })
            old = self.clients.get(domain)
            if starter is not None:
                self._starters = {**self._starters, domain: starter}
            self._route = route
            self.clients = {**self.clients, domain: client}
            self.by_domain = {**self.by_domain, domain: exposed}
        if old is not None and old is not client:
            old.close()
        return len(exposed)

    def remove(self, domain: str) -> None:
        """Unregister the MCP of a domain and stop it."""
        with self._lock:
            old = self.clients.get(domain)
            self._route = {k: v for k, v in self._route.items() if v[0] != domain}
            self.clients = {k: v for k, v in self.clients.items() if k != domain}
            self.by_domain = {k: v for k, v in self.by_domain.items() if k != domain}
            self._starters = {k: v for k, v in self._starters.items() if k != domain}
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass

    def domain_of(self, tool_name: str) -> Optional[str]:
        route = self._route.get(tool_name)
        return route[0] if route else None

    def _revive(self, domain: str, dead: MCPClient) -> MCPClient:
        """Restart an MCP whose process died. Raises if it cannot be restarted."""
        starter = self._starters.get(domain)
        if starter is None:
            raise RuntimeError(dead._dead_error())
        with self._revive_lock:
            current = self.clients.get(domain)
            if current is not None and current is not dead and not current.dead:
                return current  # another call already restarted it
            self.add(domain, starter(), starter)
            return self.clients[domain]

    def tools_for(self, domains: list[str]) -> list[dict]:
        by_domain = self.by_domain
        return [t for d in domains for t in by_domain.get(d, [])]

    def call(self, name: str, args: dict) -> str:
        route, clients = self._route, self.clients  # one consistent snapshot
        if name not in route:
            return json.dumps({"error": f"Unknown tool: {name}"})
        domain, orig = route[name]
        client = clients.get(domain)
        if client is None:
            return json.dumps({"error": f"MCP '{domain}' is not running"})
        if client.dead:  # the container died: try one automatic restart before failing
            try:
                client = self._revive(domain, client)
            except Exception as exc:  # noqa: BLE001
                return json.dumps({"error": f"MCP '{domain}' stopped and could not be restarted: {exc}"})
        try:
            text = client.call_tool(orig, args)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
        if len(text) > MAX_TOOL_RESULT:
            text = text[:MAX_TOOL_RESULT] + f"\n…[truncated, {len(text)} characters total]"
        return text

    def close(self) -> None:
        for c in list(self.clients.values()):
            c.close()


# ── Router: decides which MCP servers to use ────────────────────────────────────────────
_PVE_WORDS = re.compile(
    r"\b(proxmox|pve|vms?|vmids?|qm|lxc|containers?|snapshots?|backups?|clusters?|nodes?|ceph|"
    r"storages?|local-lvm|iso|bridges?|vmbr\w*|templates?|ha|replicas?|pools?|sdn|cdrom|"
    r"create (a |the )?server|virtual machines?)\b",
    re.I,
)
_LNX_WORDS = re.compile(
    r"\b(linux|ssh|systemd|services?|apt|dnf|yum|docker|nginx|apache|cron|logs?|"
    r"journal|firewall|ufw|users?|sudo|passwords?|files?|director(?:y|ies)|process(?:es)?|disks?|"
    r"mount|package\w*|commands?|shell|bash|grep)\b",
    re.I,
)

ROUTER_PROMPT = (
    "Classify the user's request by choosing which tools are needed:\n"
    '- "proxmox": Proxmox VE API (VMs/LXC, storage, virtual networking, snapshots, backups, cluster, nodes).\n'
    '- "linux": SSH shell on Linux servers (commands, files, services, packages, users, docker, logs), '
    "including on the Proxmox node itself.\n"
    "If the request needs both, include both (proxmox first, then linux).\n"
    "You may be given recent messages: use them only to resolve follow-ups such as \"restart it\"; "
    "classify the CURRENT request.\n"
    'Reply with JSON ONLY: {"domains": ["proxmox"|"linux", ...]}'
)


def _heuristic_route(text: str) -> list[str]:
    domains = []
    if _PVE_WORDS.search(text):
        domains.append("proxmox")
    if _LNX_WORDS.search(text):
        domains.append("linux")
    return domains


def recent_context(history: list[dict], registry: "ToolRegistry | None" = None,
                   max_msgs: int = 3, window: int = 12) -> tuple[list[str], list[str]]:
    """Look at the tail of the conversation for the router.

    Returns (recent user messages, newest first; MCP domains of the most recent tool calls)."""
    texts: list[str] = []
    domains: list[str] = []
    for m in reversed(history[-window:]):
        if m.get("role") == "user" and isinstance(m.get("content"), str) and len(texts) < max_msgs:
            texts.append(m["content"][:300])
        elif m.get("role") == "assistant" and registry is not None:
            for tc in reversed(m.get("tool_calls") or []):
                d = registry.domain_of(tc["function"]["name"])
                if d and d not in domains:
                    domains.append(d)
    return texts, domains


def router_heuristic_enabled() -> bool:
    """Keyword routing first (no model call); INFRACHAT_ROUTER_HEURISTIC=0 always asks the model."""
    return os.getenv("INFRACHAT_ROUTER_HEURISTIC", "1").strip().lower() not in ("0", "false", "no", "off")


def route_request(llm: OpenAI, model: str, text: str, available: list[str],
                  context: Optional[list[str]] = None, recent_domains: Optional[list[str]] = None,
                  info: Optional[dict] = None) -> list[str]:
    if len(available) == 1:
        if info is not None:
            info["via"] = "single"
        return available
    if router_heuristic_enabled():
        hit = [d for d in _heuristic_route(text) if d in available]
        if hit:
            log_route("heuristic", hit, info)
            return hit
    key = cache.make_key("route", model, ",".join(available), text, "|".join(context or []))
    cached = cache.CACHE.get(key)
    if cached:
        try:
            hit = [d for d in json.loads(cached) if d in available]
            if hit:
                log_route("cache", hit, info)
                return hit
        except ValueError:
            pass
    chosen: list[str] = []
    prompt = text
    if context:
        recent = "\n".join(f"- {c}" for c in reversed(context))  # oldest first
        prompt = f"Recent user messages:\n{recent}\n\nCurrent request:\n{text}"
    try:
        resp = llm.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": ROUTER_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0,
            timeout=llm_timeout(),
        )
        raw = resp.choices[0].message.content or ""
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            chosen = [d for d in json.loads(m.group(0)).get("domains", []) if d in available]
        if chosen:
            cache.CACHE.set(key, json.dumps(chosen))
            log_route("model", chosen, info)
    except Exception as exc:  # noqa: BLE001
        if DEBUG:
            print(f"  [router] LLM failed ({exc}), falling back to heuristics", file=sys.stderr)
    if not chosen:
        chosen = [d for d in _heuristic_route(text) if d in available]
    if not chosen and recent_domains:  # a follow-up with no keywords: keep the domains just used
        chosen = [d for d in recent_domains if d in available]
    if not chosen and context:
        chosen = [d for d in _heuristic_route(" ".join(context)) if d in available]
    return chosen or available


def log_route(how: str, domains: list[str], info: Optional[dict] = None) -> None:
    if info is not None:
        info["via"] = how
    print(f"{time.strftime('%H:%M:%S')} [infrachat] router: {domains} via {how}", flush=True)


# ── Multi-line input ───────────────────────────────────────────────────────────
def read_multiline(prompt: str, idle: float = 0.15) -> str:
    """Read a prompt that may span several lines (e.g. pasted text).

    The first line is read normally; any lines that arrive immediately after
    (a paste) are appended, and the prompt is returned only once the input goes
    idle, i.e. at the end of the paste.
    """
    first = input(prompt)
    if not sys.stdin.isatty():
        return first
    lines = [first]
    while select.select([sys.stdin], [], [], idle)[0]:
        line = sys.stdin.readline()
        if not line:
            break
        lines.append(line.rstrip("\n"))
    return "\n".join(lines)


# ── Stats ─────────────────────────────────────────────────────────────────────
class StatsTracker:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.in_tok = 0
        self.out_tok = 0
        self.tool_times: dict[str, list[float]] = {}
        self.start = time.perf_counter()

    def print(self) -> None:
        print(f"  ⏱ Round: {time.perf_counter() - self.start:.2f}s | Tokens: {self.in_tok} in, {self.out_tok} out")
        for tool, times in self.tool_times.items():
            print(f"    • {tool}: {len(times)} call(s), {sum(times) / len(times):.2f}s avg, {sum(times):.2f}s total")


# ── System prompt ─────────────────────────────────────────────────────────────
def linux_servers() -> list[str]:
    out, idx = [], 1
    while os.getenv(f"UXMCP_SERVER_{idx}_HOST"):
        host = os.getenv(f"UXMCP_SERVER_{idx}_HOST")
        label = os.getenv(f"UXMCP_SERVER_{idx}_LABEL", host)
        port = os.getenv(f"UXMCP_SERVER_{idx}_PORT", "22")
        user = os.getenv(f"UXMCP_SERVER_{idx}_USER", "")
        extra = ""
        for key in ("VMID", "TAGS"):
            val = os.getenv(f"UXMCP_SERVER_{idx}_{key}")
            if val:
                extra += f' {key.lower()}="{val}"'
        out.append(f'  - server_id="{idx}" label={label} host={host} port={port} user={user}{extra}')
        idx += 1
    return out


def build_system_prompt(domains: list[str]) -> str:
    parts = [
        "You are a DevOps/sysadmin assistant expert in Proxmox VE and Linux. "
        "Actually perform the requested operations using the tools instead of just describing them. "
        "Reply in English, concisely; format tables and lists so they are easy to read."
    ]
    if "proxmox" in domains:
        host = os.getenv(f"{P}_HOST", "unknown")
        parts.append(
            f"Proxmox (API) tools on cluster {host}: VM/LXC, storage, network, snapshot and backup management. "
            "To create a VM use the Proxmox tools (vm_create, vm_set_config, vm_resize_disk, vm_start...); "
            "first check with list_nodes/list_vms/list_storage/storage_content that the node, VMID, storage and ISO exist."
        )
    if "linux" in domains:
        servers = linux_servers()
        block = "\n".join(servers) if servers else "  (none configured: use list_servers)"
        parts.append(
            "Linux (SSH) tools: execute_command, files, services, packages, users, docker, logs. "
            "Use the server_id to choose where to operate. For operations the Proxmox API does not cover "
            "(e.g. `qm`, `pvesm`, files on the node) run commands on the server_id of the matching Proxmox node.\n"
            f"Available SSH servers:\n{block}"
        )
    parts.append(
        "For destructive operations that were not explicitly requested (delete VM, rollback, node reboot/shutdown, "
        "disk format) ask for confirmation. If an operation fails, report the real error and do not claim success. "
        "When done, verify the final state and summarize what was done."
    )
    return "\n\n".join(parts)


# ── Agent loop ────────────────────────────────────────────────────────────────
def assistant_msg(msg: Any) -> dict:
    d: dict = {"role": "assistant", "content": msg.content or ""}
    calls = [tc for tc in (msg.tool_calls or []) if tc.id and tc.function and tc.function.name]
    if calls:
        d["tool_calls"] = [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in calls
        ]
    return d


def run_turn(llm: OpenAI, model: str, registry: ToolRegistry, domains: list[str],
             history: list[dict], user_input: str, stats: StatsTracker) -> str:
    history.append({"role": "user", "content": user_input})
    tools = registry.tools_for(domains)
    system = {"role": "system", "content": build_system_prompt(domains)}
    limit = max_tool_rounds()
    rounds = 0

    while True:
        if rounds >= limit:
            return tool_rounds_message(limit)
        t0 = time.perf_counter()
        resp = llm.chat.completions.create(
            model=model,
            messages=[system] + history,
            tools=tools or None,
            tool_choice="auto" if tools else None,
            timeout=llm_timeout(),
        )
        elapsed = time.perf_counter() - t0
        if not resp.choices:
            raise RuntimeError(f"The provider returned no choices: {getattr(resp, 'error', '')}")
        if resp.usage:
            stats.in_tok += resp.usage.prompt_tokens
            stats.out_tok += resp.usage.completion_tokens
            print(f"  📊 LLM: {elapsed:.2f}s | {resp.usage.prompt_tokens} prompt, {resp.usage.completion_tokens} completion")

        msg = resp.choices[0].message
        out = assistant_msg(msg)
        history.append(out)
        if "tool_calls" not in out:
            return msg.content or ""

        for tc in out["tool_calls"]:
            fn = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            preview = json.dumps(args, ensure_ascii=False)
            print(f"  → {fn}({preview if len(preview) <= 100 else preview[:97] + '…'})")
            t1 = time.perf_counter()
            result = registry.call(fn, args)
            took = time.perf_counter() - t1
            stats.tool_times.setdefault(fn, []).append(took)
            print(f"    ✓ {took:.2f}s")
            history.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
        rounds += 1


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> None:
    global DEBUG
    ap = argparse.ArgumentParser(description="Unified Proxmox + Linux SSH agent")
    ap.add_argument("--provider", default=_first(f"{P}_PROVIDER", "UXMCP_AGENT_PROVIDER", default="openrouter"), choices=list(PROVIDERS))
    ap.add_argument("--model", default=None)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    DEBUG = args.debug

    try:
        llm, model = build_client(args.provider)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)
    if args.model:
        model = args.model

    print(f"[*] Provider: {args.provider} — model: {model}")

    registry = ToolRegistry()
    for domain, starter in (("proxmox", start_proxmox), ("linux", start_linux)):
        print(f"[*] Starting MCP {domain} …")
        try:
            n = registry.add(domain, starter(), starter)
            print(f"    ready — {n} tools")
        except Exception as exc:  # noqa: BLE001
            print(f"    [warn] MCP {domain} unavailable: {exc}", file=sys.stderr)
    available = list(registry.by_domain)
    if not available:
        print("[error] No MCP available.", file=sys.stderr)
        sys.exit(1)

    print("\nType your request (pasted multi-line text is fine), 'exit' to quit.\n")
    history: list[dict] = []
    stats = StatsTracker()

    try:
        while True:
            try:
                user_input = read_multiline("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye.")
                break
            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit", "q"}:
                print("Goodbye.")
                break

            stats.reset()
            ctx, recent = recent_context(history, registry)
            domains = route_request(llm, model, user_input, available, ctx, recent)
            print(f"  🧭 Selected MCPs: {', '.join(domains)}")
            try:
                answer = run_turn(llm, model, registry, domains, history, user_input, stats)
            except Exception as exc:  # noqa: BLE001
                print(f"  [error] {type(exc).__name__}: {exc}\n")
                continue
            print(f"\nAssistant: {answer}\n")
            stats.print()
    finally:
        registry.close()


if __name__ == "__main__":
    main()

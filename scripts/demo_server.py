#!/usr/bin/env python3
"""Run InfraChat with fake data, to take documentation screenshots without touching real infrastructure.

Nothing here talks to Proxmox, SSH hosts or an LLM: the MCP servers and the model are simulated,
the environment is a throw-away temporary `.env`, and the real `.env` is never read.

    cd frontend && npx ng build && cd ..
    python3 scripts/demo_server.py --port 8799
    NODE_PATH=$(npm root -g) node scripts/screenshots.mjs        # writes docs/assets/screenshots/
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEMO_ENV = """\
PROXMOX_MCP_HOST=pve01.example.lan
PROXMOX_MCP_PORT=8006
PROXMOX_MCP_USER=root@pam
PROXMOX_MCP_PASSWORD=demo-not-a-real-password
PROXMOX_MCP_VERIFY_SSL=false
PROXMOX_MCP_TOKEN_ID=infrachat@pve!agent
PROXMOX_MCP_TOKEN_SECRET=demo-not-a-real-secret
PROXMOX_MCP_OLLAMA_HOST=http://127.0.0.1:11434
NVIDIA_API_KEY=demo-not-a-real-key
NVIDIA_MODEL=meta/llama-3.3-70b-instruct
UXMCP_SERVER_1_LABEL=web-01
UXMCP_SERVER_1_HOST=10.0.10.11
UXMCP_SERVER_1_PORT=22
UXMCP_SERVER_1_USER=deploy
UXMCP_SERVER_1_PASSWORD=demo
UXMCP_SERVER_2_LABEL=db-01
UXMCP_SERVER_2_HOST=10.0.10.21
UXMCP_SERVER_2_PORT=22
UXMCP_SERVER_2_USER=admin
UXMCP_SERVER_2_KEY_PATH=/root/.ssh/id_ed25519
UXMCP_SERVER_2_TAGS=prod;db
UXMCP_SERVER_3_LABEL=docker-01
UXMCP_SERVER_3_HOST=10.0.10.31
UXMCP_SERVER_3_PORT=22
UXMCP_SERVER_3_USER=root
UXMCP_SERVER_3_PASSWORD=demo
UXMCP_SERVER_3_SUDO_PASSWORD=demo
UXMCP_SERVER_3_VMID=103
UXMCP_SERVER_3_TAGS=docker;monitoring
UXMCP_SERVER_4_LABEL=backup-01
UXMCP_SERVER_4_HOST=10.0.10.41
UXMCP_SERVER_4_PORT=22
UXMCP_SERVER_4_USER=backup
UXMCP_SERVER_4_PASSWORD=demo
"""

PROXMOX_TOOLS = {
    "list_nodes": "List the nodes of the cluster with their load.",
    "list_vms": "List all VMs and containers with their status.",
    "vm_status": "Show the current status of a VM or container.",
    "vm_start": "Start a VM or container.",
    "vm_stop": "Stop a VM or container immediately.",
    "vm_shutdown": "Shut a VM down gracefully.",
    "vm_reboot": "Reboot a VM or container.",
    "vm_clone": "Clone a VM or template.",
    "vm_create": "Create a new VM.",
    "vm_delete": "Delete a VM (destructive).",
    "create_snapshot": "Create a snapshot of a VM.",
    "list_snapshots": "List the snapshots of a VM.",
    "rollback_snapshot": "Roll a VM back to a snapshot.",
    "list_storage": "List the storages and their usage.",
    "storage_content": "List the content of a storage (ISOs, backups, templates).",
    "list_backups": "List the available backups.",
    "create_backup": "Start a backup of a VM.",
    "cluster_status": "Show the cluster status and quorum.",
    "cluster_resources": "List all cluster resources.",
    "node_syslog": "Read the system log of a node.",
}
LINUX_TOOLS = {
    "list_servers": "List the configured SSH servers.",
    "execute_command": "Run a shell command on a server.",
    "get_system_info": "Return OS, kernel, CPU and memory information.",
    "disk_usage": "Show disk usage.",
    "top_processes": "Show the processes using the most CPU or memory.",
    "list_services": "List systemd services.",
    "service_control": "Start, stop or restart a systemd service.",
    "docker_ps": "List Docker containers.",
    "docker_logs": "Read the logs of a Docker container.",
    "docker_control": "Start, stop or restart a Docker container.",
    "tail_log": "Show the last lines of a log file.",
    "grep_logs": "Search the logs for a pattern.",
    "list_directory": "List a directory.",
    "read_file": "Read a text file.",
    "write_file": "Write a text file.",
    "check_port": "Check whether a TCP port is open.",
    "ping_host": "Ping a host.",
    "nginx_control": "Test, reload or restart nginx.",
    "package_control": "Install, remove or upgrade packages.",
    "firewall_rules": "Show the firewall rules.",
}

VM_TABLE = """\
VMID  NAME            NODE   STATUS   CPU   MEM
100   web-frontend    pve01  running  3%    2.1 / 4.0 GB
101   web-backend     pve01  running  7%    3.4 / 8.0 GB
102   db-primary      pve02  running  12%   11.8 / 16.0 GB
103   docker-host     pve02  running  9%    6.2 / 8.0 GB
104   test-runner     pve03  stopped  -     -
105   staging-app     pve03  stopped  -     -
106   backup-target   pve03  running  1%    1.0 / 2.0 GB
"""

ANSWER_VMS = """\
There are **7 guests** in the cluster, and **2 of them are stopped**:

| VMID | Name | Node | Status |
| --- | --- | --- | --- |
| 104 | test-runner | pve03 | stopped |
| 105 | staging-app | pve03 | stopped |

The other 5 are running. Everything on `pve01` and `pve02` is up; the two stopped guests are both on `pve03`.

Want me to start them, or take a snapshot of `staging-app` first?
"""

ANSWER_STREAM = """\
Here is the current state of the cluster:

- **pve01**: 2 guests running, load is low
- **pve02**: 2 guests running, `db-primary` uses 11.8 of 16 GB of memory
- **pve03**: 1 guest running, 2 stopped (`test-runner`, `staging-app`)

Nothing needs attention right now. The only thing worth watching is the memory of `db-primary`: it is at 74 %.

I can start the two stopped guests, or snapshot `db-primary` before your next change. Just tell me which.
"""


class DemoMCP:
    """Stand-in for MCPClient with canned answers."""

    dead = False

    def __init__(self, tools: dict[str, str]) -> None:
        self._tools = tools

    def initialize(self) -> None: ...
    def close(self) -> None: ...
    def _dead_error(self) -> str: return "demo"

    def list_tools(self) -> list[dict]:
        return [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": {}}}
                for n, d in self._tools.items()]

    def call_tool(self, name: str, arguments: dict) -> str:
        time.sleep(0.4)
        if name == "list_vms":
            return VM_TABLE
        return json.dumps({"ok": True, "tool": name})


def chunk(content=None, tool_calls=None, usage=None, choices=True):
    delta = types.SimpleNamespace(content=content, tool_calls=tool_calls)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta)] if choices else [], usage=usage)


class DemoLLM:
    """Simulated chat model: router answers, one tool call, then a slowly streamed answer."""

    def __init__(self) -> None:
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kw):
        if str(kw["messages"][0].get("content", "")).startswith("You write reusable prompt templates"):
            return self._template(kw)
        if not kw.get("stream"):  # the router
            msg = types.SimpleNamespace(content='{"domains": ["proxmox"]}', tool_calls=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)
        return self._stream(kw)

    @staticmethod
    def _template(kw):
        """The prompt generator: a fixed, valid template (from a description, or from a chat message)."""
        from_message = "Turn this request" in kw["messages"][1]["content"]
        tpl = {"name": "Restart a service and check it" if from_message else "Backup freshness check",
               "description": "Restart, verify and show the log if it fails" if from_message
               else "Last backup of a VM and space left on the backup storage",
               "tags": "service, restart" if from_message else "proxmox, backup", "mode": "ask" if from_message else "plan",
               "text": ("Restart [service=nginx] on [host:@server], check that it is active and listening, and show the "
                        "last [lines:number=50] lines of its log if it does not come back.") if from_message else
                       ("Check the last backup of [vm:@vm]: date, size and storage. Flag it if it is older than "
                        "[max_age_days:number=2] days, and show how full the backup storage is.\n"
                        "Only the storage: [storage?]")}
        if kw.get("stream"):   # the page shows the template as it is written
            return DemoLLM._slowly(json.dumps(tpl, indent=1))
        msg = types.SimpleNamespace(content=json.dumps(tpl), tool_calls=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)

    @staticmethod
    def _slowly(text: str):
        for i in range(0, len(text), 6):
            time.sleep(0.05)
            yield chunk(text[i:i + 6])
        yield chunk(None, choices=False, usage=types.SimpleNamespace(prompt_tokens=903, completion_tokens=148))

    def _stream(self, kw):
        usage = types.SimpleNamespace(prompt_tokens=412, completion_tokens=96)
        if kw["messages"][-1]["role"] != "tool":  # first round: call a tool
            fn = types.SimpleNamespace(name="list_vms", arguments="{}")
            yield chunk(tool_calls=[types.SimpleNamespace(index=0, id="call_1", function=fn)])
            yield chunk(None, choices=False, usage=usage)
            return
        for word in ANSWER_STREAM.replace("\n", " \n").split(" "):  # second round: stream the answer
            time.sleep(0.07)
            yield chunk(word + " ")
        yield chunk(None, choices=False, usage=usage)


DEMO_USERS = {
    "admin": ("Administrator", "", "demo-admin-password"),
    "alice": ("Alice Romano", "alice@example.com", "demo-password"),
    "bruno": ("Bruno Ferri", "bruno@example.com", "demo-password"),
    "chiara": ("Chiara Gallo", "chiara@example.com", "demo-password"),
}


class DemoDirectory:
    """In-memory stand-in for the LDAP directory (same functions as `directory.py`)."""

    def __init__(self, directory) -> None:
        self.d = directory
        self.users = {u: {"username": u, "display_name": n, "email": e, "password": p, "created": "20261201090000Z"}
                      for u, (n, e, p) in DEMO_USERS.items()}

    def install(self) -> None:
        d = self.d
        os.environ.update(INFRACHAT_LDAP_URL="ldap://demo:3890", INFRACHAT_LDAP_BIND_PASSWORD="demo-admin-password")
        pub = lambda u: {k: v for k, v in u.items() if k != "password"}  # noqa: E731
        d.list_users = lambda: [pub(u) for u in self.users.values()]
        d.get_user = lambda n: pub(self.users[n]) if n in self.users else None
        d.authenticate = lambda n, p: pub(self.users[n]) if n in self.users and p and self.users[n]["password"] == p else None
        d.test_connection = lambda: {"ok": True, "users": len(self.users), "flavor": "lldap", "users_dn": d.users_dn()}

        def create(name, password, display_name="", email=""):
            name = d.normalize_username(name)
            d.check_password(password, name)
            if name in self.users:
                raise d.DirectoryError("this username is already taken", 409)
            self.users[name] = {"username": name, "display_name": display_name or name, "email": email,
                                "password": password, "created": time.strftime("%Y%m%d%H%M%SZ", time.gmtime())}
            return pub(self.users[name])

        def update(name, display_name=None, email=None):
            u = self.users[d.normalize_username(name)]
            u["display_name"] = display_name if display_name is not None else u["display_name"]
            u["email"] = email if email is not None else u["email"]
            return pub(u)

        def set_password(name, password):
            d.check_password(password, name)
            self.users[d.normalize_username(name)]["password"] = password

        def change(name, old, new):
            if d.authenticate(name, old) is None:
                raise d.DirectoryError("the current password is wrong", 403)
            set_password(name, new)

        d.create_user, d.update_user, d.set_password, d.change_password = create, update, set_password, change
        d.delete_user = lambda n: self.users.pop(d.normalize_username(n), None)


def seed_audit(store) -> None:
    """A believable two-day history, so the audit page has something to show."""
    now = time.time()
    h = 3600

    def ev(ago, category, action, user, **kw):
        ip = {"alice": "10.0.0.21", "bruno": "10.0.0.35", "chiara": "10.0.0.48"}.get(user, "10.0.0.5")
        ua = "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0" if user != "bruno" else "Mozilla/5.0 (Macintosh) Safari/605.1"
        store.STORE.audit(category, action, user=user, ip=kw.pop("ip", ip), ua=ua,
                          session=kw.pop("session", f"{user[:2]}{int(ago) % 9973:04x}"), ts=now - ago, **kw)

    ev(30 * h, "system", "start", "system", detail={"version": "1.4.0", "provider": "ollama", "model": "llama3.1:8b",
                                                    "mcp": ["proxmox", "linux"], "auth": True})
    ev(29 * h, "auth", "register", "alice", target="alice", detail={"display_name": "Alice Romano", "email": "alice@example.com"})
    ev(29 * h, "auth", "login", "alice", target="alice", detail={"via": "registration"})
    ev(28.9 * h, "config", "change", "alice", target="INFRACHAT_MAX_TOOL_ROUNDS", detail={"old": None, "new": "15"})
    ev(28.8 * h, "config", "mcp.restart", "alice", target="proxmox", detail={"error": "", "tools": 20})
    ev(26 * h, "auth", "register", "bruno", target="bruno", detail={"display_name": "Bruno Ferri", "email": "bruno@example.com"})
    ev(25.5 * h, "user", "create", "alice", target="chiara", detail={"display_name": "Chiara Gallo", "email": "chiara@example.com"})
    ev(25 * h, "auth", "login", "bruno", target="bruno")
    ev(24.9 * h, "chat", "message", "bruno", chat="demo-snap", target="Snapshot VM 105 before the upgrade",
       detail={"text": "Snapshot VM 105 before the upgrade", "chars": 35, "truncated": False})
    ev(24.9 * h, "chat", "route", "bruno", chat="demo-snap", target="proxmox", detail={"domains": ["proxmox"], "via": "heuristic"})
    ev(24.9 * h, "llm", "completion", "bruno", chat="demo-snap", target="llama3.1:8b", duration_ms=1820,
       detail={"model": "llama3.1:8b", "provider": "ollama", "round": 1, "prompt": 412, "completion": 38, "tool_calls": 1, "sec": 1.82})
    ev(24.9 * h, "tool", "create_snapshot", "bruno", chat="demo-snap", target="create_snapshot", duration_ms=2300,
       detail={"args": {"vmid": 105, "name": "pre-upgrade"}, "result": "Snapshot 'pre-upgrade' created for VM 105.",
               "result_chars": 42, "truncated": False})
    ev(24.9 * h, "chat", "answer", "bruno", chat="demo-snap", target="Done: snapshot pre-upgrade was created for VM 105",
       detail={"text": "Done: snapshot **pre-upgrade** was created for VM 105 (`staging-app`).", "chars": 69, "truncated": False})
    ev(5 * h, "auth", "login", "mallory", ip="203.0.113.9", status="failed", target="admin",
       detail={"reason": "wrong username or password"})
    ev(5 * h, "auth", "login", "mallory", ip="203.0.113.9", status="failed", target="root",
       detail={"reason": "wrong username or password"})
    ev(4 * h, "auth", "login", "alice", target="alice")
    ev(3.9 * h, "chat", "message", "alice", chat="demo-vms", target="Which VMs are stopped?",
       detail={"text": "Which VMs are stopped?", "chars": 22, "truncated": False})
    ev(3.9 * h, "chat", "route", "alice", chat="demo-vms", target="proxmox", detail={"domains": ["proxmox"], "via": "heuristic"})
    ev(3.9 * h, "tool", "list_vms", "alice", chat="demo-vms", target="list_vms", duration_ms=410,
       detail={"args": {}, "result": VM_TABLE, "result_chars": len(VM_TABLE), "truncated": False})
    ev(3.9 * h, "chat", "answer", "alice", chat="demo-vms", target="There are 7 guests in the cluster, and 2 of them are stopped",
       detail={"text": ANSWER_VMS, "chars": len(ANSWER_VMS), "truncated": False})
    ev(3.9 * h, "chat", "turn", "alice", chat="demo-vms", duration_ms=4800, detail={"sec": 4.8, "in": 1180, "out": 164})
    ev(2 * h, "auth", "login", "chiara", target="chiara")
    ev(1.9 * h, "chat", "message", "chiara", chat="demo-disk", target="Check disk usage on docker-01 and list the running containers",
       detail={"text": "Check disk usage on docker-01 and list the running containers", "chars": 59, "truncated": False})
    ev(1.9 * h, "tool", "disk_usage", "chiara", chat="demo-disk", target="disk_usage", duration_ms=900,
       detail={"args": {"server_id": "3"}, "result": "/dev/sda1  40G  22G  16G  58%  /", "result_chars": 36, "truncated": False})
    ev(1.9 * h, "tool", "docker_ps", "chiara", chat="demo-disk", target="docker_ps", duration_ms=1100,
       detail={"args": {"server_id": "3"}, "result": "grafana  Up 3 days\nprometheus  Up 3 days", "result_chars": 41, "truncated": False})
    ev(1.5 * h, "tool", "vm_stop", "chiara", chat="demo-disk", target="vm_stop", status="error", duration_ms=300,
       detail={"args": {"vmid": 104}, "result": '{"error": "VM 104 is already stopped"}', "result_chars": 38, "truncated": False})
    ev(1 * h, "config", "change", "alice", target="UXMCP_SERVER_5_HOST", detail={"old": None, "new": "10.0.10.51"})
    ev(1 * h, "config", "change", "alice", target="UXMCP_SERVER_5_PASSWORD", detail={"secret": True, "action": "set"})
    ev(0.9 * h, "config", "mcp.restart", "alice", target="linux", detail={"error": "", "tools": 20})
    ev(0.5 * h, "user", "password-reset", "alice", target="bruno", detail={"sessions_closed": 1})
    ev(0.2 * h, "audit", "export", "alice", target="csv", detail={"filters": {"category": "tool"}})


def seed_chats(chats_dir: Path) -> None:
    chats_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()

    def write(sid: str, age: int, events: list) -> None:
        title = next(d["text"] for ev, d in events if ev == "user")
        (chats_dir / f"{sid}.json").write_text(json.dumps(
            {"id": sid, "title": title, "updated": now - age, "owner": "alice", "history": [], "events": events}),
            encoding="utf-8")

    write("demo-vms", 60, [
        ["user", {"text": "Which VMs are stopped?"}],
        ["route", {"domains": ["proxmox"]}],
        ["tool_call", {"id": "c1", "name": "list_vms", "args": {}}],
        ["tool_result", {"id": "c1", "name": "list_vms", "sec": 0.41, "result": VM_TABLE, "error": False}],
        ["answer", {"text": ANSWER_VMS}],
        ["done", {"sec": 4.8, "in": 1180, "out": 164}],
    ])
    write("demo-disk", 3600, [
        ["user", {"text": "Check disk usage on docker-01 and list the running containers"}],
        ["route", {"domains": ["linux"]}],
        ["tool_call", {"id": "c1", "name": "disk_usage", "args": {"server_id": "3"}}],
        ["tool_result", {"id": "c1", "name": "disk_usage", "sec": 0.9,
                         "result": "Filesystem  Size  Used  Avail  Use%  Mounted on\n/dev/sda1    40G   22G    16G   58%  /\n", "error": False}],
        ["tool_call", {"id": "c2", "name": "docker_ps", "args": {"server_id": "3"}}],
        ["tool_result", {"id": "c2", "name": "docker_ps", "sec": 1.1,
                         "result": "grafana     Up 3 days\nprometheus  Up 3 days\nloki        Up 3 days\n", "error": False}],
        ["answer", {"text": "`docker-01` is at **58 %** of its root disk (22 of 40 GB).\n\nThree containers are running: `grafana`, `prometheus` and `loki`, all up for 3 days."}],
        ["done", {"sec": 6.3, "in": 2210, "out": 201}],
    ])
    write("demo-snap", 86400, [
        ["user", {"text": "Snapshot VM 105 before the upgrade"}],
        ["route", {"domains": ["proxmox"]}],
        ["tool_call", {"id": "c1", "name": "create_snapshot", "args": {"vmid": 105, "name": "pre-upgrade"}}],
        ["tool_result", {"id": "c1", "name": "create_snapshot", "sec": 2.3, "result": "Snapshot 'pre-upgrade' created for VM 105.", "error": False}],
        ["answer", {"text": "Done: snapshot **pre-upgrade** was created for VM 105 (`staging-app`)."}],
        ["done", {"sec": 3.9, "in": 960, "out": 88}],
    ])


def main() -> None:
    ap = argparse.ArgumentParser(description="InfraChat with fake data, for documentation screenshots")
    ap.add_argument("--port", type=int, default=8799)
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="infrachat-demo-"))
    env_file = tmp / ".env"
    env_file.write_text(DEMO_ENV, encoding="utf-8")
    os.environ.update(INFRACHAT_ENV_FILE=str(env_file), INFRACHAT_DATA=str(tmp / "data"),
                      INFRACHAT_STATIC=str(ROOT / "frontend" / "dist" / "frontend" / "browser"))

    import dotenv
    for k, v in dotenv.dotenv_values(env_file).items():
        os.environ[k] = v or ""
    dotenv.load_dotenv = lambda *a, **k: False  # never read the real .env of the repository

    sys.path.insert(0, str(ROOT))
    import server as sv
    import uvicorn

    sv.list_models = lambda: ["llama3.1:8b", "qwen2.5:14b", "llama3.2:1b"]
    sv.use_provider("ollama")
    sv.S.llm, sv.S.model = DemoLLM(), "llama3.1:8b"
    starters = {"proxmox": lambda: DemoMCP(PROXMOX_TOOLS), "linux": lambda: DemoMCP(LINUX_TOOLS)}
    sv.STARTERS = starters
    for domain, starter in starters.items():
        sv.S.registry.add(domain, starter(), starter)
    sv.S.available = ["proxmox", "linux"]
    original = sv.config_snapshot
    sv.config_snapshot = lambda: {**original(), "env_file": "/app/.env"}  # what a Docker install shows
    seed_chats(sv.CHATS_DIR)
    DemoDirectory(sv.directory).install()                 # authentication on, with a few demo accounts
    seed_audit(sv.store)

    print("[demo] sign in as alice / demo-password")
    print(f"[demo] InfraChat {sv.VERSION} with fake data on http://127.0.0.1:{args.port}/ (data in {tmp})")
    uvicorn.run(sv.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

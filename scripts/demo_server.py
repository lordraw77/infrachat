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
        if not kw.get("stream"):  # the router
            msg = types.SimpleNamespace(content='{"domains": ["proxmox"]}', tool_calls=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)
        return self._stream(kw)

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


def seed_chats(chats_dir: Path) -> None:
    chats_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()

    def write(sid: str, age: int, events: list) -> None:
        title = next(d["text"] for ev, d in events if ev == "user")
        (chats_dir / f"{sid}.json").write_text(json.dumps(
            {"id": sid, "title": title, "updated": now - age, "history": [], "events": events}), encoding="utf-8")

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

    print(f"[demo] InfraChat {sv.VERSION} with fake data on http://127.0.0.1:{args.port}/ (data in {tmp})")
    uvicorn.run(sv.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

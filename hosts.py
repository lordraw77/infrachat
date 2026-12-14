"""Per-host history: which tool calls touched a server, who ran them and from which chat.

Built on the audit trail (category `tool`). Each tool call is recorded with the hosts it acted on (`detail.hosts`),
resolved when the call is made: the Linux MCP addresses servers by a number (`server_id`), which can change when the
SSH server list is edited, so the label is stored. Older audit entries without `hosts` are resolved with the current
server list (best effort)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional

# Commands that change something on the host (the rest are treated as read-only checks).
_WRITE_CMD = re.compile(
    r"(^|[;&|`(]\s*|\bsudo\s+)(\w+=\S*\s+)*(rm|rmdir|mv|cp|dd|mkfs\S*|mkdir|ln|touch|chmod|chown|chgrp|truncate|tee|install|"
    r"useradd|userdel|usermod|groupadd|passwd|chpasswd|"
    r"(apt|apt-get)\s+(-\S+\s+)*(install|remove|purge|upgrade|full-upgrade|dist-upgrade|autoremove|reinstall)|"
    r"(dnf|yum|zypper)\s+(-\S+\s+)*(install|remove|erase|upgrade|update|autoremove|reinstall|downgrade)|"
    r"rpm\s+-[a-zA-Z]*[iUeF][a-zA-Z]*|dpkg\s+(-[irP]|--install|--remove|--purge)|pip3?\s+(install|uninstall)|"
    r"npm\s+(install|i|uninstall|update)|snap\s+(install|remove|refresh)|"
    r"systemctl\s+(start|stop|restart|reload|enable|disable|mask|unmask|daemon-reload)|service\s+\S+\s+(start|stop|restart|reload)|"
    r"reboot|shutdown|poweroff|kill|pkill|killall|mount|umount|swapon|swapoff|lvextend|lvcreate|lvremove|lvresize|"
    r"vgextend|pvcreate|resize2fs|xfs_growfs|growpart|parted|fdisk|sgdisk|wipefs|crontab|update-ca-trust|"
    r"update-ca-certificates|update-alternatives|firewall-cmd|ufw|iptables|nft|setenforce|semanage|sysctl\s+-w|"
    r"hostnamectl\s+set|timedatectl\s+set|nmcli\s+\S+\s+(mod|add|del|up|down)|docker\s+(run|rm|stop|start|restart|"
    r"pull|compose|create|kill|rmi|exec)|podman\s+(run|rm|stop|start|restart|pull)|qm\s+(create|set|start|stop|"
    r"shutdown|reboot|destroy|clone|migrate|resize|rollback|snapshot|delsnapshot)|pct\s+(create|set|start|stop|"
    r"destroy|clone|migrate|resize|rollback|snapshot)|git\s+(pull|checkout|reset|clone|merge|commit|push)|"
    r"sed\s+-i|perl\s+-pi|patch|tar\s+\S*x|unzip|curl\s+[^|]*-o|wget)\b"
    r"|(^|\s)1?>>?\s*(?!/dev/null)[/~\w.$]")   # a redirect to a file (not 2>, not inside awk 'NR>1')
# Tools that only read; the others change something unless they run a read-only command.
_READ_TOOL = re.compile(r"^(list_|get_|check_|tail_|grep_|search_|read_|watch_|top_|ping_|traceroute_|disk_usage|"
                        r"docker_ps|docker_logs|git_status|git_log|cluster_|ceph_|ha_|node_(apt_updates|certificates|"
                        r"dns|network|rrddata|smart|subscription|syslog|tasks|top)|storage_|vm_(status|config|rrddata|"
                        r"agent_info|agent_network|console_url)|wait_for_task|host_history|memory_|recipe_find|"
                        r"document_get)")


# Destructive actions: confirmed by the user when they ask for it (Configuration › My preferences).
_DESTRUCTIVE_TOOL = re.compile(
    r"^(vm_delete|vm_stop|vm_shutdown|vm_reboot|vm_unlink_disk|vm_template|vm_migrate|vm_move_disk|node_reboot|"
    r"node_shutdown|node_apt_upgrade|rollback_snapshot|restore_backup|prune_backups|delete_\w+|remove_\w+|"
    r"kill_process|user_control|apply_network_config|firewall_control|mount_control|cancel_task)$")
_DESTRUCTIVE_CMD = re.compile(
    r"(^|[;&|`(]\s*|\bsudo\s+)(\w+=\S*\s+)*("
    r"rm\s|rmdir\s|shred\s|mkfs\S*|dd\s+[^|;]*\bof=|wipefs|fdisk|sfdisk|parted|sgdisk|"
    r"lvremove|vgremove|pvremove|lvreduce|zpool\s+destroy|zfs\s+destroy|ceph\s+osd\s+(out|purge|destroy|rm)|"
    r"qm\s+(destroy|stop|shutdown|reboot|rollback|delsnapshot|unlink)|pct\s+(destroy|stop|shutdown|reboot|rollback|delsnapshot)|"
    r"pvecm\s+delnode|reboot|shutdown|poweroff|halt|init\s+[06]|"
    r"systemctl\s+(stop|disable|mask|kill|reboot|poweroff|halt|isolate)|service\s+\S+\s+stop|"
    r"userdel|groupdel|kill\s|pkill|killall|truncate\s|"
    r"docker\s+(rm|rmi|kill|stop|volume\s+rm|network\s+rm|system\s+prune|compose\s+down)|podman\s+(rm|rmi|kill|stop)|"
    r"iptables\s+-(F|X|P)|nft\s+flush|ufw\s+(disable|reset|deny)|firewall-cmd\s+[^;|]*--remove|"
    r"ip\s+(link\s+set\s+\S+\s+down|addr\s+(del|flush)|route\s+(del|flush))|ifdown|nmcli\s+\S+\s+(down|del)|"
    r"(apt|apt-get|dnf|yum|zypper)\s+(-\S+\s+)*(remove|purge|erase|autoremove)|"
    r"git\s+(reset\s+--hard|clean\s+-\S*f|push\s+[^;|]*--force)|crontab\s+-r)"
    r"|\b(drop\s+(database|table|schema)|truncate\s+table)\b", re.I)


def is_destructive(tool: str, args: Any) -> bool:
    """Whether a tool call can destroy data, stop a service or a machine, or cut access (heuristic)."""
    name = tool.split("__")[-1]
    if name in ("execute_command", "broadcast_command"):
        return bool(_DESTRUCTIVE_CMD.search(command_of(args)))
    if name in ("service_control", "docker_control", "nginx_control", "apache_control"):
        action = str((args or {}).get("action") or "").lower() if isinstance(args, dict) else ""
        return action in ("stop", "restart", "disable", "kill", "remove", "rm", "mask")
    return bool(_DESTRUCTIVE_TOOL.match(name))


def server_map() -> dict[str, dict]:
    """The SSH servers of the Linux MCP: server_id -> {label, host, vmid}."""
    out, i = {}, 1
    while os.getenv(f"UXMCP_SERVER_{i}_HOST"):
        host = os.getenv(f"UXMCP_SERVER_{i}_HOST", "")
        out[str(i)] = {"label": os.getenv(f"UXMCP_SERVER_{i}_LABEL") or host, "host": host,
                       "vmid": os.getenv(f"UXMCP_SERVER_{i}_VMID", "")}
        i += 1
    return out


def hosts_of(args: Any, smap: Optional[dict] = None) -> list[str]:
    """Names of the hosts a tool call acts on: SSH servers (server_id, server_ids), Proxmox nodes (node), VMs
    (vmid: the SSH server with that VMID, else `vmid N`)."""
    if not isinstance(args, dict):
        return []
    smap = server_map() if smap is None else smap
    out: list[str] = []

    def add(name: str) -> None:
        if name and name not in out:
            out.append(name)

    ids = args.get("server_ids") if isinstance(args.get("server_ids"), list) else []
    for sid in [args.get("server_id"), *ids]:
        if sid not in (None, ""):
            add(smap.get(str(sid), {}).get("label") or f"server {sid}")
    if isinstance(args.get("node"), str):
        add(args["node"].strip())
    vmid = str(args.get("vmid") or "").strip()
    if vmid:
        add(next((s["label"] for s in smap.values() if s.get("vmid") == vmid), f"vmid {vmid}"))
    return out


def command_of(args: Any) -> str:
    return str(args.get("command") or "") if isinstance(args, dict) else ""


def is_change(tool: str, args: Any) -> bool:
    """Whether a tool call changed something (heuristic): a write tool, or a command that writes."""
    name = tool.split("__")[-1]
    if name in ("execute_command", "broadcast_command"):
        return bool(_WRITE_CMD.search(command_of(args)))
    return not _READ_TOOL.match(name)


def _item(r: Any, smap: dict) -> dict:
    d = json.loads(r["detail"]) if r["detail"] else {}
    args = d.get("args") or {}
    return {"id": r["id"], "ts": r["ts"], "user": r["user"], "chat": r["chat"], "tool": r["action"],
            "status": r["status"], "duration_ms": r["duration_ms"], "purpose": d.get("purpose", ""),
            "command": command_of(args), "args": {k: v for k, v in args.items() if k != "command"},
            "hosts": d.get("hosts") or hosts_of(args, smap), "change": is_change(r["action"], args),
            "result": str(d.get("result") or "")[:2000]}


def history(st: Any, host: str, *, limit: int = 100, before: Optional[int] = None, changes_only: bool = False,
            days: Optional[float] = None) -> dict:
    """Tool calls on `host` (by label, host name or node), newest first. `st`: the audit store."""
    want = host.strip().lower()
    smap = server_map()
    aliases = {want} | {s["label"].lower() for s in smap.values() if want in (s["label"].lower(), s["host"].lower())}
    base, base_args = ["category='tool'", "status<>'blocked'"], []   # blocked: not run (plan mode, denied)
    if days:
        base.append("ts>=?")
        base_args.append(time.time() - days * 86400)
    items: list[dict] = []
    cursor = before
    while True:
        cond, args = list(base), list(base_args)
        if cursor:
            cond.append("id<?")
            args.append(cursor)
        rows = st.execute(f"SELECT * FROM audit WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT 500", args)
        for r in rows:
            it = _item(r, smap)
            if {h.lower() for h in it["hosts"]} & aliases and (it["change"] or not changes_only):
                items.append(it)
                if len(items) >= limit:
                    return {"host": host, "items": items, "next": r["id"]}
        if len(rows) < 500:
            return {"host": host, "items": items, "next": None}
        cursor = rows[-1]["id"]


def known(st: Any, scan: int = 20000) -> list[dict]:
    """Hosts with tool calls in the most recent `scan` audit entries, plus the configured SSH servers."""
    smap = server_map()
    seen: dict[str, dict] = {s["label"]: {"name": s["label"], "calls": 0, "changes": 0, "last": None, "configured": True}
                             for s in smap.values()}
    for r in st.execute("SELECT * FROM audit WHERE category='tool' AND status<>'blocked' ORDER BY id DESC LIMIT ?", [scan]):
        it = _item(r, smap)
        for h in it["hosts"]:
            e = seen.setdefault(h, {"name": h, "calls": 0, "changes": 0, "last": None, "configured": False})
            e["calls"] += 1
            e["changes"] += 1 if it["change"] else 0
            e["last"] = max(e["last"] or 0, r["ts"])
    return sorted(seen.values(), key=lambda e: (-(e["last"] or 0), e["name"]))


TOOL = {"type": "function", "function": {
    "name": "host_history",
    "description": "What was done on a server through InfraChat: the tool calls and commands run on it, when, by whom "
                   "and from which chat (from the audit trail). Use it when the user asks what was changed or done on "
                   "a host, or before repeating work that may already have been done.",
    "parameters": {"type": "object", "properties": {
        "host": {"type": "string", "description": "Server label, host name or Proxmox node"},
        "days": {"type": "number", "description": "Only the last N days (default 30)"},
        "changes_only": {"type": "boolean", "description": "Only the calls that changed something (default true)"}},
        "required": ["host"]}}}


def call_tool(st: Any, args: dict) -> str:
    host = str(args.get("host") or "").strip()
    if not host:
        return json.dumps({"error": "host is required"})
    days = args.get("days")
    r = history(st, host, limit=60, days=float(days) if isinstance(days, (int, float)) and days > 0 else 30.0,
                changes_only=args.get("changes_only", True) is not False)
    rows = [{"when": time.strftime("%Y-%m-%d %H:%M", time.localtime(i["ts"])), "user": i["user"], "chat": i["chat"],
             "tool": i["tool"], "command": i["command"][:500], "purpose": i["purpose"], "status": i["status"],
             "change": i["change"]} for i in r["items"]]
    return json.dumps({"host": host, "calls": rows, "note": "" if rows else "no recorded call on this host in that period"},
                      ensure_ascii=False)

"""Read/write the configuration (.env) used by the configuration page.

The file is modified in place (same inode) because inside the container it is a single-file
bind mount: an atomic rename would fail with EBUSY. Comments and line order are preserved.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
ENV_PATH = Path(os.getenv("INFRACHAT_ENV_FILE") or HERE / ".env")
DATA_DIR = Path(os.getenv("INFRACHAT_DATA") or HERE / "data")

SERVER_FIELDS = ("LABEL", "HOST", "PORT", "USER", "PASSWORD", "KEY_PATH", "SUDO_PASSWORD", "VMID", "TAGS")
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_SAFE = re.compile(r"^[^\s#'\"$\\`]*$")
MASK = "••••••••"


class ConfigError(ValueError):
    pass


# Called with [(name, old, new), ...] after every change that reaches the .env file (used for the audit trail).
CHANGE_HOOK = None


def _fmt(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ConfigError("values cannot contain newlines")
    if _SAFE.match(value):
        return value
    if "'" in value or "\\" in value:
        # Single quotes cannot hold a single quote, and python-dotenv treats \\ and \' inside them as
        # escapes while docker compose does not, so a value with a quote or a backslash is written
        # between double quotes with \\ and \" escaped (read identically by both).
        # `$` is the one character they disagree on in double quotes (compose expands it, python-dotenv
        # does not), so it cannot be combined with a quote or a backslash.
        if "$" in value:
            raise ConfigError("values containing a dollar sign ($) together with a single quote (') "
                              "or a backslash are not supported")
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"'{value}'"  # literal in every parser, `$` included


def env_writable() -> bool:
    return ENV_PATH.exists() and os.access(ENV_PATH, os.W_OK)


def set_env(updates: dict[str, str | None]) -> None:
    """Apply updates to .env (None = remove the variable) and to os.environ."""
    if not updates:
        return
    if not env_writable():
        raise ConfigError(f"{ENV_PATH} is not writable (mount .env read/write)")
    # Only what actually changes in the file: unchanged lines (and their comments) stay intact.
    current = dotenv_values(ENV_PATH)
    vals = {k: (v or None) for k, v in updates.items() if (v or None) != (current.get(k) or None)}
    if not vals:
        _sync_environ(updates)
        return
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = _LINE.match(line) if not line.lstrip().startswith("#") else None
        if m and m.group(1) in vals:
            name = m.group(1)
            if vals[name] is None or name in seen:
                continue
            out.append(f"{name}={_fmt(vals[name])}")  # type: ignore[arg-type]
            seen.add(name)
        else:
            out.append(line)
    new = [f"{k}={_fmt(v)}" for k, v in vals.items() if v is not None and k not in seen]
    if new:
        if out and out[-1].strip():
            out.append("")
        out += new
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(ENV_PATH, DATA_DIR / "env.bak")
    except OSError:
        pass
    with open(ENV_PATH, "r+", encoding="utf-8") as f:
        f.seek(0)
        f.write("\n".join(out) + "\n")
        f.truncate()
    _sync_environ(updates)
    if CHANGE_HOOK:
        try:
            CHANGE_HOOK([(k, current.get(k) or None, v) for k, v in vals.items()])
        except Exception:  # noqa: BLE001 - auditing must never break a configuration change
            pass


def _sync_environ(values: dict[str, str | None]) -> None:
    for k, v in values.items():
        if v:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)


def first(*names: str, default: str = "") -> str:
    for n in names:
        v = os.getenv(n)
        if v:
            return v
    return default


# ── SSH servers ────────────────────────────────────────────────────────────────
def read_servers() -> list[dict[str, str]]:
    out, idx = [], 1
    while os.getenv(f"UXMCP_SERVER_{idx}_HOST"):
        out.append({f.lower(): os.getenv(f"UXMCP_SERVER_{idx}_{f}", "") for f in SERVER_FIELDS})
        idx += 1
    return out


def write_servers(servers: list[dict[str, str]], previous_count: int) -> None:
    """Rewrite all servers with contiguous indices (the MCP stops at the first missing HOST)."""
    upd: dict[str, str | None] = {}
    for i in range(1, max(len(servers), previous_count) + 1):
        for f in SERVER_FIELDS:
            key = f"UXMCP_SERVER_{i}_{f}"
            if i <= len(servers):
                val = (servers[i - 1].get(f.lower()) or "").strip() if f not in ("PASSWORD", "SUDO_PASSWORD") \
                    else (servers[i - 1].get(f.lower()) or "")
                upd[key] = val or None
            else:
                upd[key] = None
    set_env(upd)


def clean_server(data: dict, base: dict[str, str] | None = None) -> dict[str, str]:
    """Merge received fields into the existing ones; empty password = unchanged, clear_* = empty it."""
    cur = dict(base or {f.lower(): "" for f in SERVER_FIELDS})
    for f in SERVER_FIELDS:
        k = f.lower()
        if k in data and data[k] is not None:
            v = str(data[k])
            if k in ("password", "sudo_password"):
                if v:
                    cur[k] = v
            else:
                cur[k] = v.strip()
        if data.get(f"clear_{k}"):
            cur[k] = ""
    if not cur["host"]:
        raise ConfigError("host required")
    if not cur["user"]:
        raise ConfigError("user required")
    if cur["vmid"] and not cur["vmid"].isdigit():
        raise ConfigError("VMID must be numeric")
    cur["port"] = cur["port"] or "22"
    if not cur["port"].isdigit() or not 0 < int(cur["port"]) < 65536:
        raise ConfigError("invalid port")
    cur["label"] = cur["label"] or cur["host"]
    return cur


def public_server(i: int, s: dict[str, str]) -> dict:
    return {"index": i, "label": s["label"], "host": s["host"], "port": s["port"] or "22", "user": s["user"],
            "key_path": s["key_path"], "vmid": s["vmid"], "tags": s["tags"], "password_set": bool(s["password"]),
            "sudo_password_set": bool(s["sudo_password"])}

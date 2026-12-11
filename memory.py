"""Long-term infrastructure memory: facts learned from the chats, kept as a small graph in SQLite.

* An **entity** is anything worth remembering facts about: a host, a VM, a service, a network, a site.
  The special entity `infrastructure` holds facts that are not tied to one thing (the DNS servers or the
  proxy everybody uses, the domain name, conventions).
* A **fact** is `entity · attribute = value` plus a one-sentence `statement`. When the value names another
  entity (`docker-01 · dns_server = dns-01`) the fact also points to it (`target_id`): those facts are the
  edges of the graph.
* Facts are **shared** by default; a user can make one **private** (visible only to them).

Facts come from three sources: the background extractor (a model reads the chats, see `Learner`), the
`memory_save` tool the chat model can call, and the Memory page (`source = "user"`). Facts edited by a
user are never overwritten by the extractor.

Two more kinds of knowledge live next to the facts:

* **recipes**: reusable, parameterised procedures (\"configure the system proxy on a Debian server\") written by
  the chat model after doing a configuration with the user, by the extractor from the history, or by hand. When a
  request matches one, the model fetches it and follows it on the new target, and improves it if it had to deviate;
* **documents**: reference texts tied to an entity: public certificates (the CA of a proxy), configuration files,
  scripts. Private keys are always refused.

Secrets never enter the memory: the chat text is masked before extraction and facts that still look like
credentials are rejected."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import store

DATA_DIR = Path(os.getenv("INFRACHAT_DATA") or Path(__file__).resolve().parent / "data")
GLOBAL = "infrastructure"
KINDS = ("infrastructure", "host", "vm", "container", "service", "network", "storage", "cluster", "site",
         "user", "other")
# Subjects that are a category, not a named thing ("vm", "the server"): facts about them would overwrite
# each other (twelve VMs all stored as `vm · name`).
GENERIC_SUBJECTS = {"vm", "vms", "host", "hosts", "server", "servers", "node", "nodes", "container", "containers",
                    "lxc", "service", "services", "guest", "guests", "machine", "machines", "network", "storage",
                    "disk", "disks", "cluster node", "the server", "the host", "the vm", "unknown", "n/a", "none", ""}
# Attributes that describe a moment, not the infrastructure.
TRANSIENT = re.compile(r"(^|_)(state|status|uptime|load|load_avg|cpu_percent|usage|free|used|running|pid|progress|"
                       r"last_seen|current_time|temperature|avail|available)$|^(free|used|avail|available)_")
# Different spellings of the same attribute, so one entity does not end up with both `ip` and `ip_address`.
ATTRIBUTE_ALIASES = {"ip_address": "ip", "ipaddress": "ip", "ip_addr": "ip", "ipv4": "ip", "ipv4_address": "ip",
                     "address_ip": "ip", "vm_id": "vmid", "ct_id": "vmid", "ctid": "vmid", "container_id": "vmid",
                     "proxmox_node": "node", "host_node": "node", "pve_node": "node", "node_name": "node",
                     "operating_system": "os", "os_name": "os", "dns": "dns_servers", "dns_server": "dns_servers",
                     "nameservers": "dns_servers", "nameserver": "dns_servers", "default_gateway": "gateway",
                     "gw": "gateway", "fqdn": "hostname", "host_name": "hostname"}
EXPORT_FORMAT = "infrachat-memory"
# Bumped when the extractor learns to find something new: chats read by an older version are read again from the
# start at the next start-up (1: facts; 2: recipes and documents).
EXTRACTOR_VERSION = 2
MAX_INJECT_FACTS = 60
MAX_INJECT_CHARS = 6000
MAX_INJECT_RECIPES = 8
MAX_INJECT_DOCUMENTS = 8
DOC_KINDS = ("certificate", "config", "script", "note", "other")
MAX_DOC_BYTES = 256 * 1024
MAX_RECIPE_STEPS = 20000

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other', aliases TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    attribute TEXT NOT NULL, value TEXT NOT NULL,
    target_id INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    statement TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'shared', owner TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.8, source TEXT NOT NULL DEFAULT 'extract',
    chat TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', previous TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL, updated REAL NOT NULL, seen INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS facts_entity ON facts(entity_id, attribute);
CREATE INDEX IF NOT EXISTS facts_target ON facts(target_id);
CREATE TABLE IF NOT EXISTS recipes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
    applies_to TEXT NOT NULL DEFAULT '', params TEXT NOT NULL DEFAULT '[]', steps TEXT NOT NULL,
    verify TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'shared', owner TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'chat',
    chat TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', previous TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1, uses INTEGER NOT NULL DEFAULT 0, last_used REAL,
    created REAL NOT NULL, updated REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS recipes_key ON recipes(key, scope, owner);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'other',
    entity_id INTEGER REFERENCES entities(id) ON DELETE SET NULL, description TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'shared', owner TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'chat', chat TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL, updated REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS documents_key ON documents(key, scope, owner);
CREATE TABLE IF NOT EXISTS scans (
    chat TEXT PRIMARY KEY, msgs INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL, facts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '');
"""

_SECRETISH = re.compile(r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|private key|bearer)\s*[:=]\s*\S{4,}|-----BEGIN")
_PUBLIC_PEM = re.compile(r"-----BEGIN (CERTIFICATE|TRUSTED CERTIFICATE|X509 CRL|CERTIFICATE REQUEST|NEW CERTIFICATE "
                         r"REQUEST|PUBLIC KEY|PGP PUBLIC KEY BLOCK)-----.*?-----END \1-----", re.S)
_PRIVATE_PEM = re.compile(r"PRIVATE KEY( BLOCK)?-----|-----BEGIN OPENSSH PRIVATE|-----BEGIN ENCRYPTED")
_STOP = {"the", "and", "for", "with", "from", "this", "that", "una", "uno", "per", "con", "del", "della", "dei", "sul",
         "sulla", "che", "come", "fai", "fare", "puoi", "please", "can", "you", "on", "in", "su", "di", "da", "il", "lo",
         "la", "le", "gli", "un", "server", "host", "questo", "quest", "altro", "other", "new", "nuovo",
         # verbs of almost every request: alone they would tie a request to any recipe that installs or checks
         "install", "installa", "installare", "installato", "installata", "installed", "controlla", "controlli",
         "controllare", "check", "verifica", "verificare", "verify", "c'è", "presente"}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_LONG = re.compile(r"[A-Za-z0-9+/=_-]{32,}")   # candidate keys, tokens, hashes


def norm(name: str) -> str:
    """Lookup key of an entity name: lower case, single spaces."""
    return re.sub(r"\s+", " ", str(name or "").strip().lower())[:120]


def _clean(v: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()[:limit]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:120]


def stems(text: str) -> set[str]:
    """Rough word stems for matching a request with recipes and documents, across Italian and English
    (\"configura\" ~ \"configure\", \"proxy\" = \"proxy\")."""
    return {w[:6] for w in re.findall(r"[a-z0-9][a-z0-9._-]+", str(text or "").lower()) if len(w) >= 3 and w not in _STOP}


def document_problem(content: str) -> str:
    """Why `content` cannot be kept as a document ('' when it can): private keys and credentials are refused,
    public certificates and keys are fine."""
    if _PRIVATE_PEM.search(content):
        return "contains a private key: private keys are never stored (keep only where the key file is)"
    rest = _PUBLIC_PEM.sub("", content)
    if store.MASK in rest or _SECRETISH.search(rest):
        return "looks like it contains a password, token or key: remove it or replace it with a placeholder"
    return ""


def looks_secret(*texts: str) -> bool:
    for t in texts:
        if not t:
            continue
        if store.MASK in t or _SECRETISH.search(t):
            return True
        for m in _LONG.finditer(t):   # random-looking: many digits and letters mixed, few separators
            w = m.group(0)
            if ("/" in w and w.count("/") > 2) or _UUID.fullmatch(w):
                continue   # a path, a disk/partition UUID
            digits, letters = sum(ch.isdigit() for ch in w), sum(ch.isalpha() for ch in w)
            if digits >= 6 and letters >= 6 and sum(ch in "-_" for ch in w) <= 4:
                return True
    return False


class Memory:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or DATA_DIR / "memory.db"
        self._local = threading.local()
        self.mu = threading.RLock()   # writes are serialised (the extractor and the API write concurrently)
        self._names: Optional[list[tuple[int, str, list[str]]]] = None   # cache for `relevant`

    # ── low level ──────────────────────────────────────────────────────────
    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None or getattr(self._local, "path", None) != self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript(SCHEMA)
            if "version" not in {r[1] for r in c.execute("PRAGMA table_info(scans)")}:   # memory.db of 1.9/1.10
                c.execute("ALTER TABLE scans ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
                c.commit()
            self._local.c, self._local.path = c, self.path
        return c

    def q(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self._conn().execute(sql, tuple(args)).fetchall()

    def _write(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        with self.mu:
            c = self._conn()
            with c:
                out = fn(c)
            self._names = None
            return out

    def reset(self) -> None:
        """Remove everything (tests)."""
        self._write(lambda c: c.executescript("DELETE FROM documents; DELETE FROM recipes; DELETE FROM facts; "
                                              "DELETE FROM entities; DELETE FROM scans;"))

    # ── entities ───────────────────────────────────────────────────────────
    def _entity(self, c: sqlite3.Connection, name: str, kind: str = "") -> int:
        name = _clean(name, 120) or GLOBAL
        key = norm(name)
        kind = GLOBAL if key == GLOBAL else (kind if kind in KINDS else "")
        row = c.execute("SELECT id, kind FROM entities WHERE key=?", (key,)).fetchone()
        if row is None:   # maybe a known alias
            for r in c.execute("SELECT id, kind, aliases FROM entities"):
                if key in (norm(a) for a in json.loads(r["aliases"] or "[]")):
                    row = r
                    break
        now = time.time()
        if row is None:
            kind = kind or (GLOBAL if key == GLOBAL else "other")
            return c.execute("INSERT INTO entities(key, name, kind, created, updated) VALUES (?,?,?,?,?)",
                             (key, name, kind, now, now)).lastrowid
        if kind and row["kind"] == "other":
            c.execute("UPDATE entities SET kind=?, updated=? WHERE id=?", (kind, now, row["id"]))
        return row["id"]

    def update_entity(self, eid: int, name: Optional[str] = None, kind: Optional[str] = None,
                      aliases: Optional[list[str]] = None) -> None:
        def fn(c: sqlite3.Connection) -> None:
            if c.execute("SELECT 1 FROM entities WHERE id=?", (eid,)).fetchone() is None:
                raise KeyError("entity not found")
            if name is not None:
                n = _clean(name, 120)
                if not n:
                    raise ValueError("the name cannot be empty")
                other = c.execute("SELECT id FROM entities WHERE key=? AND id<>?", (norm(n), eid)).fetchone()
                if other:
                    raise ValueError(f"an entity named '{n}' already exists")
                c.execute("UPDATE entities SET name=?, key=? WHERE id=?", (n, norm(n), eid))
            if kind is not None:
                if kind not in KINDS:
                    raise ValueError(f"kind must be one of: {', '.join(KINDS)}")
                c.execute("UPDATE entities SET kind=? WHERE id=?", (kind, eid))
            if aliases is not None:
                al = sorted({_clean(a, 120) for a in aliases if _clean(a, 120)})
                c.execute("UPDATE entities SET aliases=? WHERE id=?", (json.dumps(al), eid))
            c.execute("UPDATE entities SET updated=? WHERE id=?", (time.time(), eid))
        self._write(fn)

    def delete_entity(self, eid: int) -> int:
        def fn(c: sqlite3.Connection) -> int:
            n = c.execute("SELECT COUNT(*) FROM facts WHERE entity_id=?", (eid,)).fetchone()[0]
            if c.execute("DELETE FROM entities WHERE id=?", (eid,)).rowcount == 0:
                raise KeyError("entity not found")
            return n
        return self._write(fn)

    # ── facts ──────────────────────────────────────────────────────────────
    def save(self, subject: str, attribute: str, value: str, *, statement: str = "", kind: str = "",
             related: str = "", related_kind: str = "", single: bool = True, private_to: str = "",
             confidence: float = 0.8, source: str = "extract", chat: str = "", author: str = "") -> dict:
        """Add or refresh a fact. Returns {"id", "action": added|updated|unchanged|skipped, "reason"?}.

        `single`: the attribute has one value per entity (ip, os, dns_servers...), so a different value
        replaces the old one; otherwise (services, ports...) each value is its own fact."""
        attribute = re.sub(r"[^a-z0-9_.-]+", "_", _clean(attribute, 60).lower()).strip("_")
        attribute = ATTRIBUTE_ALIASES.get(attribute, attribute)
        value, statement = _clean(value, 500), _clean(statement, 400)
        if not attribute or not value:
            return {"action": "skipped", "reason": "attribute and value are required"}
        if norm(subject) in GENERIC_SUBJECTS:
            return {"action": "skipped", "reason": f"'{subject}' is a category, not a named entity: use the name"}
        if source == "extract" and TRANSIENT.search(attribute):
            return {"action": "skipped", "reason": "transient state is not remembered"}
        if looks_secret(value, statement):
            return {"action": "skipped", "reason": "looks like a secret: secrets are never stored in the memory"}
        scope, owner = ("private", private_to) if private_to else ("shared", "")
        statement = statement or f"{_clean(subject, 120) or GLOBAL} {attribute.replace('_', ' ')}: {value}"
        confidence = max(0.0, min(1.0, float(confidence or 0.8)))

        def fn(c: sqlite3.Connection) -> dict:
            eid = self._entity(c, subject, kind)
            tid = self._entity(c, related, related_kind) if _clean(related, 120) else None
            if tid == eid:
                tid = None
            now = time.time()
            same = c.execute("SELECT * FROM facts WHERE entity_id=? AND attribute=? AND lower(value)=lower(?)",
                             (eid, attribute, value)).fetchall()
            mine = [r for r in same if r["scope"] == scope and r["owner"] == owner]
            if mine:
                r = mine[0]
                c.execute("UPDATE facts SET seen=seen+1, updated=?, confidence=max(confidence, ?), "
                          "target_id=coalesce(target_id, ?) WHERE id=?", (now, confidence, tid, r["id"]))
                return {"id": r["id"], "action": "unchanged"}
            if same and scope == "shared":   # a user made this fact private: do not publish it again
                return {"id": same[0]["id"], "action": "skipped", "reason": "already known as a private fact"}
            if single:
                old = c.execute("SELECT * FROM facts WHERE entity_id=? AND attribute=? AND scope=? AND owner=? "
                                "ORDER BY updated DESC", (eid, attribute, scope, owner)).fetchall()
                if old:
                    r = old[0]
                    if r["source"] == "user" and source == "extract":
                        return {"id": r["id"], "action": "skipped", "reason": "edited by a user"}
                    c.execute("UPDATE facts SET value=?, statement=?, target_id=?, previous=?, confidence=?, "
                              "source=?, chat=?, author=?, updated=?, seen=seen+1 WHERE id=?",
                              (value, statement, tid, r["value"], confidence, source, chat or r["chat"],
                               author or r["author"], now, r["id"]))
                    for extra in old[1:]:
                        c.execute("DELETE FROM facts WHERE id=?", (extra["id"],))
                    return {"id": r["id"], "action": "updated", "previous": r["value"]}
            fid = c.execute(
                "INSERT INTO facts(entity_id, attribute, value, target_id, statement, scope, owner, confidence, "
                "source, chat, author, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, attribute, value, tid, statement, scope, owner, confidence, source, chat, author, now, now)).lastrowid
            return {"id": fid, "action": "added"}
        return self._write(fn)

    def _visible(self, user: str) -> tuple[str, list]:
        return "(f.scope='shared' OR f.owner=?)", [user or "\0"]

    def fact(self, fid: int, user: str) -> Optional[dict]:
        where, args = self._visible(user)
        rows = self.q(f"SELECT f.*, e.name AS entity, t.name AS target FROM facts f JOIN entities e ON e.id=f.entity_id "
                      f"LEFT JOIN entities t ON t.id=f.target_id WHERE f.id=? AND {where}", [fid, *args])
        return {"entity": rows[0]["entity"], **_public_fact(rows[0])} if rows else None

    def update_fact(self, fid: int, user: str, *, attribute: Optional[str] = None, value: Optional[str] = None,
                    statement: Optional[str] = None, private: Optional[bool] = None,
                    related: Optional[str] = None) -> dict:
        cur = self.fact(fid, user)
        if cur is None:
            raise KeyError("fact not found")
        new_value = _clean(value, 500) if value is not None else cur["value"]
        new_stmt = _clean(statement, 400) if statement is not None else cur["statement"]
        if not new_value:
            raise ValueError("the value cannot be empty")
        if looks_secret(new_value, new_stmt):
            raise ValueError("this looks like a secret: secrets are never stored in the memory")

        def fn(c: sqlite3.Connection) -> None:
            sets: dict[str, Any] = {"value": new_value, "statement": new_stmt, "source": "user",
                                    "author": user, "updated": time.time()}
            if new_value != cur["value"]:
                sets["previous"] = cur["value"]
            if attribute is not None:
                a = re.sub(r"[^a-z0-9_.-]+", "_", _clean(attribute, 60).lower()).strip("_")
                if not a:
                    raise ValueError("the attribute cannot be empty")
                sets["attribute"] = a
            if private is not None:
                sets["scope"], sets["owner"] = ("private", user) if private else ("shared", "")
            if related is not None:
                sets["target_id"] = self._entity(c, related) if _clean(related, 120) else None
            c.execute(f"UPDATE facts SET {', '.join(k + '=?' for k in sets)} WHERE id=?", [*sets.values(), fid])
        self._write(fn)
        return self.fact(fid, user) or {}

    def delete_fact(self, fid: int, user: str) -> dict:
        cur = self.fact(fid, user)
        if cur is None:
            raise KeyError("fact not found")

        def fn(c: sqlite3.Connection) -> None:
            c.execute("DELETE FROM facts WHERE id=?", (fid,))
            # an entity left with no facts and no incoming edges is noise
            c.execute("DELETE FROM entities WHERE id=? AND key<>? AND NOT EXISTS (SELECT 1 FROM facts WHERE entity_id=?) "
                      "AND NOT EXISTS (SELECT 1 FROM facts WHERE target_id=?)",
                      (cur["entity_id"], GLOBAL, cur["entity_id"], cur["entity_id"]))
        self._write(fn)
        return cur

    # ── reading ────────────────────────────────────────────────────────────
    def listing(self, user: str, q: str = "", kind: str = "", scope: str = "") -> list[dict]:
        """Entities with their visible facts, filtered. Sorted: `infrastructure` first, then by name."""
        where, args = self._visible(user)
        sql = (f"SELECT f.*, t.name AS target FROM facts f LEFT JOIN entities t ON t.id=f.target_id WHERE {where}")
        if scope in ("shared", "private"):
            sql += " AND f.scope=?"
            args.append(scope)
        facts: dict[int, list[dict]] = {}
        for r in self.q(sql + " ORDER BY f.attribute, f.value", args):
            facts.setdefault(r["entity_id"], []).append(_public_fact(r))
        needle = q.strip().lower()
        incoming = {f["target_id"] for fs in facts.values() for f in fs if f["target_id"]}
        out = []
        for e in self.q("SELECT * FROM entities ORDER BY key<>?, kind, key", [GLOBAL]):
            if kind and e["kind"] != kind:
                continue
            fs = facts.get(e["id"], [])
            ent = {"id": e["id"], "name": e["name"], "kind": e["kind"], "aliases": json.loads(e["aliases"] or "[]"),
                   "updated": e["updated"]}
            if needle:
                head = " ".join([e["name"], *ent["aliases"]]).lower()
                if needle not in head:
                    fs = [f for f in fs if needle in f"{f['attribute']} {f['value']} {f['statement']} {f['target'] or ''}".lower()]
                    if not fs:
                        continue
            if not fs and (needle or scope or e["id"] not in incoming):
                continue   # only shown when other facts point to it (a node of the graph)
            out.append({**ent, "facts": fs})
        return out

    def graph(self, user: str) -> dict:
        where, args = self._visible(user)
        rows = self.q(f"SELECT f.entity_id, f.target_id, f.attribute, f.id FROM facts f WHERE {where}", args)
        counts: dict[int, int] = {}
        for r in rows:
            counts[r["entity_id"]] = counts.get(r["entity_id"], 0) + 1
        edges = [{"id": r["id"], "source": r["entity_id"], "target": r["target_id"], "label": r["attribute"]}
                 for r in rows if r["target_id"]]
        used = set(counts) | {e["target"] for e in edges}
        nodes = [{"id": e["id"], "name": e["name"], "kind": e["kind"], "facts": counts.get(e["id"], 0)}
                 for e in self.q("SELECT * FROM entities") if e["id"] in used]
        return {"nodes": nodes, "edges": edges}

    def search(self, user: str, query: str, limit: int = 30) -> list[dict]:
        """Facts matching any of the words of `query` (entity name, alias, attribute, value, statement)."""
        words = [w for w in re.split(r"[\s,;]+", query.lower()) if len(w) >= 2][:12]
        if not words:
            return []
        where, args = self._visible(user)
        rows = self.q(f"SELECT f.*, e.name AS entity, e.aliases, t.name AS target FROM facts f "
                      f"JOIN entities e ON e.id=f.entity_id LEFT JOIN entities t ON t.id=f.target_id WHERE {where}", args)
        scored = []
        for r in rows:
            hay = f"{r['entity']} {r['aliases']} {r['attribute']} {r['value']} {r['statement']} {r['target'] or ''}".lower()
            s = sum(1 for w in words if w in hay)
            if s:
                scored.append((s, r["updated"], r))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [{"entity": r["entity"], **_public_fact(r)} for _, _, r in scored[:limit]]

    def _all_names(self) -> list[tuple[int, str, list[str]]]:
        if self._names is None:
            self._names = [(e["id"], e["key"], [norm(a) for a in json.loads(e["aliases"] or "[]")])
                           for e in self.q("SELECT id, key, aliases FROM entities")]
        return self._names

    def _named_in(self, text: str, rows: list[sqlite3.Row]) -> set[int]:
        """Ids of the entities named in `text`: by name, alias, or a value such as their IP or FQDN."""
        low = f" {str(text or '').lower()} "
        tokens = set(re.findall(r"[a-z0-9][a-z0-9._:/-]*[a-z0-9]|[a-z0-9]", low))

        def named(key: str) -> bool:
            if not key:
                return False
            if " " in key or len(key) > 40:
                return key in low
            return key in tokens or bool(re.search(rf"(?<![\w.-]){re.escape(key)}(?![\w-])", low))

        hit = {eid for eid, key, aliases in self._all_names() if key != GLOBAL and (named(key) or any(map(named, aliases)))}
        for r in rows:
            v = r["value"].lower()
            if len(v) >= 4 and r["attribute"] in ("ip", "ip_address", "ipv4", "ipv6", "fqdn", "hostname", "vmid",
                                                   "mac", "address", "url") and v in tokens:
                hit.add(r["entity_id"])
        return hit

    def relevant(self, user: str, text: str, max_facts: int = MAX_INJECT_FACTS, max_chars: int = MAX_INJECT_CHARS,
                 info: Optional[dict] = None, latest: str = "") -> list[dict]:
        """Facts to put in the prompt for a request: the `infrastructure` facts, the facts of every entity
        named in `text` (by name, alias, or a value such as its IP) and the facts of their direct neighbours.
        When `latest` (the newest message) names an entity, only the entities it names count: hosts discussed
        earlier in the chat would otherwise keep crowding the prompt after the user moved on to another one."""
        where, args = self._visible(user)
        rows = self.q(f"SELECT f.*, e.name AS entity, e.key AS ekey, t.name AS target FROM facts f "
                      f"JOIN entities e ON e.id=f.entity_id LEFT JOIN entities t ON t.id=f.target_id WHERE {where}", args)
        hit = self._named_in(latest, rows) if latest.strip() else set()
        if not hit:
            hit = self._named_in(text, rows)
        near = set(hit)
        for r in rows:
            if r["entity_id"] in hit and r["target_id"]:
                near.add(r["target_id"])
            if r["target_id"] in hit:
                near.add(r["entity_id"])
        # the hosts the request names come first: the general `infrastructure` facts can be many, and placed
        # first they used up the whole budget before the facts of the host being asked about
        rank = {**{e: 2 for e in near}, **{e: 0 for e in hit}}
        picked = [r for r in rows if r["ekey"] == GLOBAL or r["entity_id"] in rank]
        picked.sort(key=lambda r: (1 if r["ekey"] == GLOBAL else rank[r["entity_id"]], r["entity"], r["attribute"]))
        out, size = [], 0
        for r in picked:
            line = len(r["statement"]) + len(r["value"]) + 30
            if len(out) >= max_facts or size + line > max_chars:
                break
            out.append({"entity": r["entity"], **_public_fact(r)})
            size += line
        if info is not None:
            info["available"] = len(picked)   # relevant facts, also those left out by the limits
        return out

    def known_names(self, limit: int = 300) -> list[str]:
        return [f"{r['name']} ({r['kind']})" for r in
                self.q("SELECT name, kind FROM entities ORDER BY updated DESC LIMIT ?", [limit])]

    def stats(self) -> dict:
        r = self.q("SELECT (SELECT COUNT(*) FROM entities) AS entities, (SELECT COUNT(*) FROM facts) AS facts, "
                   "(SELECT COUNT(*) FROM recipes) AS recipes, (SELECT COUNT(*) FROM documents) AS documents, "
                   f"(SELECT COUNT(*) FROM scans WHERE version>={EXTRACTOR_VERSION}) AS scanned, "
                   "(SELECT COUNT(*) FROM scans WHERE error<>'') AS errors")[0]
        return dict(r)

    # ── recipes ────────────────────────────────────────────────────────────
    def _visible_plain(self, user: str) -> tuple[str, list]:
        return "(scope='shared' OR owner=?)", [user or "\0"]

    def save_recipe(self, name: str, steps: str, *, goal: str = "", applies_to: str = "", params: Any = None,
                    verify: str = "", tags: str = "", private_to: str = "", source: str = "chat", chat: str = "",
                    author: str = "", rid: Optional[int] = None, user: str = "") -> dict:
        """Add a recipe, or a new version of an existing one (same id, or same name in the same visibility).
        Returns {"id", "action": added|updated|unchanged|skipped, "reason"?}. A recipe written or edited by a
        person or by the chat model is never replaced by the background extractor."""
        name = _clean(name, 120)
        steps = str(steps or "").strip()[:MAX_RECIPE_STEPS]
        goal, applies_to = _clean(goal, 500), _clean(applies_to, 300)
        verify, tags = str(verify or "").strip()[:4000], _clean(tags, 200)
        plist = _params(params)
        if not name or not steps:
            return {"action": "skipped", "reason": "a recipe needs a name and its steps"}
        if looks_secret(steps, verify, goal, " ".join(p.get("example", "") for p in plist)):
            return {"action": "skipped", "reason": "looks like it contains a secret: use a {{parameter}} instead"}
        key = slug(name)
        scope, owner = ("private", private_to) if private_to else ("shared", "")

        def fn(c: sqlite3.Connection) -> dict:
            now = time.time()
            if rid is not None:
                old = c.execute("SELECT * FROM recipes WHERE id=? AND (scope='shared' OR owner=?)",
                                (rid, user or private_to or "\0")).fetchone()
                if old is None:
                    raise KeyError("recipe not found")
            else:
                old = c.execute("SELECT * FROM recipes WHERE key=? AND scope=? AND owner=?", (key, scope, owner)).fetchone()
            if old is None:
                cur = c.execute("INSERT INTO recipes(key, name, goal, applies_to, params, steps, verify, tags, scope, owner, "
                                "source, chat, author, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (key, name, goal, applies_to, json.dumps(plist), steps, verify, tags, scope, owner,
                                 source, chat, author, now, now))
                return {"id": cur.lastrowid, "action": "added"}
            if source == "extract" and old["source"] != "extract":
                return {"id": old["id"], "action": "skipped", "reason": "written by a person or during a chat"}
            same = (old["steps"].strip() == steps and old["goal"] == (goal or old["goal"])
                    and old["verify"].strip() == (verify or old["verify"]).strip()
                    and json.loads(old["params"] or "[]") == (plist or json.loads(old["params"] or "[]")))
            if same and (old["name"] == name or rid is None) and old["tags"] == (tags or old["tags"]):
                return {"id": old["id"], "action": "unchanged"}
            if rid is not None and c.execute("SELECT 1 FROM recipes WHERE key=? AND scope=? AND owner=? AND id<>?",
                                             (key, old["scope"], old["owner"], old["id"])).fetchone():
                raise ValueError(f"another recipe is already called {name!r}")
            name_ = name if rid is not None else old["name"]   # a new version keeps the name as first written
            c.execute("UPDATE recipes SET key=?, name=?, goal=?, applies_to=?, params=?, steps=?, verify=?, tags=?, "
                      "source=?, chat=coalesce(nullif(?, ''), chat), author=?, previous=?, version=version+1, updated=? "
                      "WHERE id=?",
                      (key, name_, goal or old["goal"], applies_to or old["applies_to"],
                       json.dumps(plist or json.loads(old["params"] or "[]")), steps, verify or old["verify"],
                       tags or old["tags"], source if source != "extract" else old["source"], chat, author or old["author"],
                       old["steps"] if old["steps"].strip() != steps else old["previous"], now, old["id"]))
            return {"id": old["id"], "action": "updated"}
        return self._write(fn)

    def set_recipe_private(self, rid: int, user: str, private: bool) -> None:
        def fn(c: sqlite3.Connection) -> None:
            r = c.execute("SELECT * FROM recipes WHERE id=? AND (scope='shared' OR owner=?)", (rid, user or "\0")).fetchone()
            if r is None:
                raise KeyError("recipe not found")
            scope, owner = ("private", user) if private else ("shared", "")
            if c.execute("SELECT 1 FROM recipes WHERE key=? AND scope=? AND owner=? AND id<>?",
                         (r["key"], scope, owner, rid)).fetchone():
                raise ValueError("a recipe with the same name already exists there")
            c.execute("UPDATE recipes SET scope=?, owner=?, updated=? WHERE id=?", (scope, owner, time.time(), rid))
        self._write(fn)

    def recipe(self, rid: int, user: str, used: bool = False) -> Optional[dict]:
        where, args = self._visible_plain(user)
        rows = self.q(f"SELECT * FROM recipes WHERE id=? AND {where}", [rid, *args])
        if not rows:
            return None
        if used:
            self._write(lambda c: c.execute("UPDATE recipes SET uses=uses+1, last_used=? WHERE id=?", (time.time(), rid)))
            rows = self.q("SELECT * FROM recipes WHERE id=?", [rid])
        return _public_recipe(rows[0], full=True)

    def find_recipe(self, user: str, name: str) -> Optional[dict]:
        where, args = self._visible_plain(user)
        rows = self.q(f"SELECT id FROM recipes WHERE key=? AND {where} ORDER BY scope='private' DESC", [slug(name), *args])
        return self.recipe(rows[0]["id"], user) if rows else None

    def recipes(self, user: str, q: str = "", full: bool = True) -> list[dict]:
        where, args = self._visible_plain(user)
        rows = self.q(f"SELECT * FROM recipes WHERE {where} ORDER BY name", args)
        if q.strip():
            want = q.strip().lower()
            words = stems(q)
            rows = [r for r in rows if want in f"{r['name']} {r['goal']} {r['tags']} {r['applies_to']} {r['steps']}".lower()
                    or words & stems(f"{r['name']} {r['goal']} {r['tags']} {r['applies_to']}")]
        return [_public_recipe(r, full) for r in rows]

    def relevant_recipes(self, user: str, text: str, limit: int = MAX_INJECT_RECIPES, latest: str = "") -> list[dict]:
        """Recipes to list in the prompt: the ones whose name, goal, tags or targets share words with the newest
        message (`latest`), or else with the recent conversation (`text`). An unrelated recipe is never listed,
        even when there are few: the model tends to follow whatever procedure it is shown."""
        rows = self.recipes(user, full=False)
        hay = {r["id"]: stems(f"{r['name']} {r['goal']} {r['tags']} {r['applies_to']}") for r in rows}
        scored: list = []
        for want in (stems(latest), stems(text)):
            scored = [(len(want & hay[r["id"]]), r) for r in rows]
            scored = [x for x in scored if x[0]]
            if scored:
                break
        scored.sort(key=lambda x: (-x[0], -x[1]["uses"], x[1]["name"]))
        return [r for _, r in scored[:limit]]

    def delete_recipe(self, rid: int, user: str) -> dict:
        r = self.recipe(rid, user)
        if r is None:
            raise KeyError("recipe not found")
        self._write(lambda c: c.execute("DELETE FROM recipes WHERE id=?", (rid,)))
        return r

    # ── documents ──────────────────────────────────────────────────────────
    def save_document(self, name: str, content: str, *, kind: str = "", entity: str = "", description: str = "",
                      private_to: str = "", source: str = "chat", chat: str = "", author: str = "",
                      did: Optional[int] = None, user: str = "") -> dict:
        """Add a document or replace the content of an existing one (same id, or same name in the same visibility)."""
        name = _clean(name, 120)
        content = str(content or "").replace("\r\n", "\n")
        if not name or not content.strip():
            return {"action": "skipped", "reason": "a document needs a name and a content"}
        if len(content.encode()) > MAX_DOC_BYTES:
            return {"action": "skipped", "reason": f"larger than {MAX_DOC_BYTES // 1024} KB"}
        problem = document_problem(content)
        if problem:
            return {"action": "skipped", "reason": problem}
        kind = kind if kind in DOC_KINDS else ("certificate" if "-----BEGIN CERTIFICATE" in content else "other")
        description = _clean(description, 400)
        key = slug(name)
        scope, owner = ("private", private_to) if private_to else ("shared", "")

        def fn(c: sqlite3.Connection) -> dict:
            now = time.time()
            eid = self._entity(c, entity) if _clean(entity, 120) else None
            if did is not None:
                old = c.execute("SELECT * FROM documents WHERE id=? AND (scope='shared' OR owner=?)",
                                (did, user or private_to or "\0")).fetchone()
                if old is None:
                    raise KeyError("document not found")
            else:
                old = c.execute("SELECT * FROM documents WHERE key=? AND scope=? AND owner=?", (key, scope, owner)).fetchone()
            if old is None:
                cur = c.execute("INSERT INTO documents(key, name, kind, entity_id, description, content, scope, owner, "
                                "source, chat, author, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (key, name, kind, eid, description, content, scope, owner, source, chat, author, now, now))
                return {"id": cur.lastrowid, "action": "added"}
            if source == "extract" and old["source"] != "extract":
                return {"id": old["id"], "action": "skipped", "reason": "written by a person or during a chat"}
            if (old["content"] == content and old["name"] == name and old["kind"] == kind
                    and (eid is None or old["entity_id"] == eid) and old["description"] == (description or old["description"])):
                return {"id": old["id"], "action": "unchanged"}
            if did is not None and c.execute("SELECT 1 FROM documents WHERE key=? AND scope=? AND owner=? AND id<>?",
                                             (key, old["scope"], old["owner"], old["id"])).fetchone():
                raise ValueError(f"another document is already called {name!r}")
            c.execute("UPDATE documents SET key=?, name=?, kind=?, entity_id=?, description=?, content=?, source=?, "
                      "author=?, updated=? WHERE id=?",
                      (key, name, kind, eid if eid is not None else (None if entity == "" and did is not None else old["entity_id"]),
                       description or old["description"], content, source, author or old["author"], now, old["id"]))
            return {"id": old["id"], "action": "updated"}
        return self._write(fn)

    def has_document_content(self, content: str) -> bool:
        return bool(self.q("SELECT 1 FROM documents WHERE content=? LIMIT 1", [content]))

    def set_document_private(self, did: int, user: str, private: bool) -> None:
        def fn(c: sqlite3.Connection) -> None:
            r = c.execute("SELECT * FROM documents WHERE id=? AND (scope='shared' OR owner=?)", (did, user or "\0")).fetchone()
            if r is None:
                raise KeyError("document not found")
            scope, owner = ("private", user) if private else ("shared", "")
            if c.execute("SELECT 1 FROM documents WHERE key=? AND scope=? AND owner=? AND id<>?",
                         (r["key"], scope, owner, did)).fetchone():
                raise ValueError("a document with the same name already exists there")
            c.execute("UPDATE documents SET scope=?, owner=?, updated=? WHERE id=?", (scope, owner, time.time(), did))
        self._write(fn)

    def document(self, did: int, user: str) -> Optional[dict]:
        rows = self.q("SELECT d.*, e.name AS entity FROM documents d LEFT JOIN entities e ON e.id=d.entity_id "
                      "WHERE d.id=? AND (d.scope='shared' OR d.owner=?)", [did, user or "\0"])
        return _public_document(rows[0], full=True) if rows else None

    def find_document(self, user: str, name: str) -> Optional[dict]:
        rows = self.q("SELECT id FROM documents WHERE key=? AND (scope='shared' OR owner=?) ORDER BY scope='private' DESC",
                      [slug(name), user or "\0"])
        return self.document(rows[0]["id"], user) if rows else None

    def documents(self, user: str, q: str = "") -> list[dict]:
        rows = self.q("SELECT d.*, e.name AS entity FROM documents d LEFT JOIN entities e ON e.id=d.entity_id "
                      "WHERE (d.scope='shared' OR d.owner=?) ORDER BY d.name", [user or "\0"])
        if q.strip():
            want = q.strip().lower()
            rows = [r for r in rows if want in f"{r['name']} {r['description']} {r['entity'] or ''} {r['kind']}".lower()
                    or stems(q) & stems(f"{r['name']} {r['description']} {r['entity'] or ''}")]
        return [_public_document(r) for r in rows]

    def relevant_documents(self, user: str, text: str, entity_ids: Iterable[int] = (),
                           limit: int = MAX_INJECT_DOCUMENTS, latest: str = "") -> list[dict]:
        """Documents to list in the prompt: those of the entities the request is about, and those whose name or
        description shares words with the newest message (`latest`), or else with the recent conversation."""
        docs = self.documents(user)
        ids = set(entity_ids)
        hay = {d["id"]: stems(f"{d['name']} {d['description']} {d['entity'] or ''}") for d in docs}
        scored: list = []
        for want in (stems(latest), stems(text)):
            scored = [((3 if d["entity_id"] in ids else 0) + len(want & hay[d["id"]]), d) for d in docs]
            scored = [x for x in scored if x[0]]
            if scored:
                break
        scored.sort(key=lambda x: (-x[0], x[1]["name"]))
        return [d for _, d in scored[:limit]]

    def delete_document(self, did: int, user: str) -> dict:
        d = self.document(did, user)
        if d is None:
            raise KeyError("document not found")
        self._write(lambda c: c.execute("DELETE FROM documents WHERE id=?", (did,)))
        return d

    # ── scan bookkeeping ───────────────────────────────────────────────────
    def scanned(self, chat: str) -> int:
        """Messages of `chat` already read by the current extractor (0 when an older version read them)."""
        r = self.q("SELECT msgs, version FROM scans WHERE chat=?", [chat])
        return r[0]["msgs"] if r and r[0]["version"] >= EXTRACTOR_VERSION else 0

    def mark_scanned(self, chat: str, msgs: int, facts: int = 0, error: str = "") -> None:
        def fn(c: sqlite3.Connection) -> None:
            if error:   # keep the progress made so far, only record the error
                c.execute("INSERT INTO scans(chat, msgs, at, error) VALUES (?,0,?,?) "
                          "ON CONFLICT(chat) DO UPDATE SET at=excluded.at, error=excluded.error",
                          (chat, time.time(), error[:500]))
            else:
                c.execute("INSERT INTO scans(chat, msgs, at, facts, error, version) VALUES (?,?,?,?,'',?) "
                          "ON CONFLICT(chat) DO UPDATE SET msgs=excluded.msgs, at=excluded.at, "
                          "facts=scans.facts+excluded.facts, error='', version=excluded.version",
                          (chat, msgs, time.time(), facts, EXTRACTOR_VERSION))
        self._write(fn)

    def forget_scans(self) -> None:
        self._write(lambda c: c.execute("DELETE FROM scans"))

    # ── export / import ────────────────────────────────────────────────────
    def export(self, user: str) -> dict:
        """Everything `user` can see (shared facts, recipes and documents + their private ones) and the scan
        bookkeeping, as plain data."""
        where, args = self._visible(user)
        facts = self.q(f"SELECT f.*, e.name AS entity, t.name AS target FROM facts f JOIN entities e ON e.id=f.entity_id "
                       f"LEFT JOIN entities t ON t.id=f.target_id WHERE {where} ORDER BY e.key, f.attribute, f.id", args)
        used = {r["entity_id"] for r in facts} | {r["target_id"] for r in facts if r["target_id"]}
        ents = [{"name": e["name"], "kind": e["kind"], "aliases": json.loads(e["aliases"] or "[]")}
                for e in self.q("SELECT * FROM entities ORDER BY key") if e["id"] in used]
        cols = ("attribute", "value", "statement", "confidence", "source", "chat", "author", "previous",
                "created", "updated", "seen")
        return {"format": EXPORT_FORMAT, "version": 1, "exported": time.time(), "entities": ents,
                "facts": [{"entity": r["entity"], "target": r["target"], "private": r["scope"] == "private",
                           **{k: r[k] for k in cols}} for r in facts],
                "scans": [dict(r) for r in self.q("SELECT chat, msgs, at, facts, version FROM scans WHERE error=''")],
                "recipes": [{**{k: r[k] for k in ("name", "goal", "applies_to", "steps", "verify", "tags", "source",
                                                  "author", "version", "uses", "created", "updated")},
                             "params": json.loads(r["params"] or "[]"), "private": r["scope"] == "private"}
                            for r in self.q("SELECT * FROM recipes WHERE scope='shared' OR owner=? ORDER BY key", [user or "\0"])],
                "documents": [{**{k: r[k] for k in ("name", "kind", "description", "content", "source", "author",
                                                    "created", "updated")},
                               "entity": r["entity"], "private": r["scope"] == "private"}
                              for r in self.q("SELECT d.*, e.name AS entity FROM documents d LEFT JOIN entities e "
                                              "ON e.id=d.entity_id WHERE d.scope='shared' OR d.owner=? ORDER BY d.key",
                                              [user or "\0"])]}

    def import_(self, data: dict, user: str) -> dict:
        """Merge an export. Entities are matched by name or alias; a fact already present (same entity, attribute and
        value) is kept as it is. Private facts become private to `user`. Returns the counts."""
        if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
            raise ValueError("unknown format")
        ents, facts, scans = data.get("entities") or [], data.get("facts") or [], data.get("scans") or []
        if not all(isinstance(x, list) for x in (ents, facts, scans)):
            raise ValueError("entities, facts and scans must be lists")
        out = {"entities": 0, "facts": 0, "unchanged": 0, "skipped": 0, "scans": 0}

        def fn(c: sqlite3.Connection) -> None:
            before = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            for e in ents:
                if not isinstance(e, dict) or not _clean(str(e.get("name", "")), 120):
                    continue
                eid = self._entity(c, str(e["name"]), str(e.get("kind", "")))
                row = c.execute("SELECT aliases FROM entities WHERE id=?", (eid,)).fetchone()
                have = json.loads(row["aliases"] or "[]")
                extra = [a for a in (e.get("aliases") or []) if isinstance(a, str) and _clean(a, 120)
                         and norm(a) not in {norm(x) for x in have}]
                if extra:
                    c.execute("UPDATE entities SET aliases=? WHERE id=?", (json.dumps(have + extra), eid))
            now = time.time()
            for f in facts:
                if not isinstance(f, dict):
                    out["skipped"] += 1
                    continue
                attribute = re.sub(r"[^a-z0-9_.-]+", "_", _clean(str(f.get("attribute", "")), 60).lower()).strip("_")
                value, statement = _clean(str(f.get("value", "")), 500), _clean(str(f.get("statement", "")), 400)
                if not attribute or not value or looks_secret(value, statement):
                    out["skipped"] += 1
                    continue
                scope, owner = ("private", user) if f.get("private") else ("shared", "")
                eid = self._entity(c, str(f.get("entity", "")))
                tid = self._entity(c, str(f["target"])) if _clean(str(f.get("target") or ""), 120) else None
                if c.execute("SELECT 1 FROM facts WHERE entity_id=? AND attribute=? AND lower(value)=lower(?) "
                             "AND scope=? AND owner=?", (eid, attribute, value, scope, owner)).fetchone():
                    out["unchanged"] += 1
                    continue
                c.execute("INSERT INTO facts(entity_id, attribute, value, target_id, statement, scope, owner, confidence, "
                          "source, chat, author, previous, created, updated, seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (eid, attribute, value, tid if tid != eid else None,
                           statement or f"{_clean(str(f.get('entity', '')), 120) or GLOBAL} {attribute.replace('_', ' ')}: {value}",
                           scope, owner, max(0.0, min(1.0, _num(f.get("confidence"), 0.8))),
                           str(f.get("source") or "import")[:20], str(f.get("chat") or "")[:100],
                           str(f.get("author") or "")[:100], _clean(str(f.get("previous") or ""), 500),
                           _num(f.get("created"), now), _num(f.get("updated"), now), int(_num(f.get("seen"), 1))))
                out["facts"] += 1
            for sc in scans:   # chats moved along with the memory need not be read again
                if isinstance(sc, dict) and str(sc.get("chat", "")).strip():
                    c.execute("INSERT INTO scans(chat, msgs, at, facts, error, version) VALUES (?,?,?,?,'',?) "
                              "ON CONFLICT(chat) DO UPDATE SET msgs=max(scans.msgs, excluded.msgs), "
                              "version=max(scans.version, excluded.version)",
                              (str(sc["chat"])[:100], int(_num(sc.get("msgs"), 0)), _num(sc.get("at"), now),
                               int(_num(sc.get("facts"), 0)), int(_num(sc.get("version"), 1))))
                    out["scans"] += 1
            out["entities"] = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0] - before

        self._write(fn)
        for r in data.get("recipes") or []:   # recipes and documents: through the normal checks (secrets...)
            if not isinstance(r, dict):
                continue
            res = self.save_recipe(str(r.get("name", "")), str(r.get("steps", "")), goal=str(r.get("goal", "")),
                                   applies_to=str(r.get("applies_to", "")), params=r.get("params"),
                                   verify=str(r.get("verify", "")), tags=str(r.get("tags", "")),
                                   private_to=user if r.get("private") else "", source=str(r.get("source") or "import")[:20],
                                   author=str(r.get("author") or "")[:100])
            k = {"added": "recipes", "updated": "recipes"}.get(res["action"], "unchanged" if res["action"] == "unchanged" else "skipped")
            out[k] = out.get(k, 0) + 1
        for d in data.get("documents") or []:
            if not isinstance(d, dict):
                continue
            res = self.save_document(str(d.get("name", "")), str(d.get("content", "")), kind=str(d.get("kind", "")),
                                     entity=str(d.get("entity") or ""), description=str(d.get("description", "")),
                                     private_to=user if d.get("private") else "", source=str(d.get("source") or "import")[:20],
                                     author=str(d.get("author") or "")[:100])
            k = {"added": "documents", "updated": "documents"}.get(res["action"], "unchanged" if res["action"] == "unchanged" else "skipped")
            out[k] = out.get(k, 0) + 1
        out.setdefault("recipes", 0)
        out.setdefault("documents", 0)
        return out


def _public_fact(r: sqlite3.Row) -> dict:
    keys = r.keys()
    return {"id": r["id"], "entity_id": r["entity_id"], "attribute": r["attribute"], "value": r["value"],
            "target": r["target"] if "target" in keys else None, "target_id": r["target_id"], "statement": r["statement"],
            "private": r["scope"] == "private", "confidence": r["confidence"], "source": r["source"],
            "chat": r["chat"], "author": r["author"], "previous": r["previous"], "updated": r["updated"],
            "seen": r["seen"]}


def _params(params: Any) -> list[dict]:
    """Recipe parameters as [{name, description, example}] from a list of dicts, a list of names or 'a: desc' lines."""
    if isinstance(params, str):
        params = [p for p in re.split(r"[\n;]+", params) if p.strip()]
    out = []
    for p in params or []:
        if isinstance(p, str):
            name, _, desc = p.partition(":")
            p = {"name": name, "description": desc}
        if not isinstance(p, dict):
            continue
        name = re.sub(r"[^A-Za-z0-9_]+", "_", _clean(p.get("name", ""), 60).strip("{} ")).strip("_")
        if name:
            out.append({"name": name, "description": _clean(p.get("description", ""), 200),
                        "example": _clean(p.get("example", ""), 200)})
    return out[:30]


def _public_recipe(r: sqlite3.Row, full: bool = True) -> dict:
    d = {"id": r["id"], "name": r["name"], "goal": r["goal"], "applies_to": r["applies_to"],
         "params": json.loads(r["params"] or "[]"), "tags": r["tags"], "private": r["scope"] == "private",
         "source": r["source"], "author": r["author"], "version": r["version"], "uses": r["uses"],
         "last_used": r["last_used"], "updated": r["updated"]}
    if full:
        d.update(steps=r["steps"], verify=r["verify"], previous=r["previous"], chat=r["chat"])
    return d


def _public_document(r: sqlite3.Row, full: bool = False) -> dict:
    keys = r.keys()
    d = {"id": r["id"], "name": r["name"], "kind": r["kind"], "entity_id": r["entity_id"],
         "entity": r["entity"] if "entity" in keys else None, "description": r["description"],
         "size": len(r["content"].encode()), "private": r["scope"] == "private", "source": r["source"],
         "author": r["author"], "updated": r["updated"]}
    if full:
        d["content"] = r["content"]
    return d


def prompt_section(facts: list[dict], recipes: Optional[list[dict]] = None, documents: Optional[list[dict]] = None) -> str:
    """The `## Memory` block of the system prompt."""
    lines = ["## Memory",
             "Facts learned in earlier conversations (shared by the team). They can be outdated: rely on them to "
             "know where to look and what to expect, but verify before changing anything. Use memory_search for "
             "facts not listed here. When you learn a durable fact (IPs, DNS, proxy, gateways, OS and versions, "
             "roles, service locations, config paths, conventions) or the user corrects one, record it with "
             "memory_save; never store secrets (passwords, tokens, keys), only where they are kept."]
    if not facts:
        lines.append("(nothing relevant to this request yet)")
    cur = None
    for f in facts:
        if f["entity"] != cur:
            cur = f["entity"]
            lines.append(f"- {cur}:")
        lines.append(f"  - [#{f['id']}] {f['attribute']} = {f['value']}"
                     + (f" — {f['statement']}" if f["statement"] and f["value"] not in f["statement"] else "")
                     + (" (private)" if f["private"] else ""))
    lines += ["", "## Recipes",
              "Reusable procedures the team built before. If the request matches one, get it with recipe_find (by id) "
              "and follow it on the new target: fill its {{parameters}} from the request and the memory (ask the user "
              "for missing ones), run and verify each step, and adapt it to what you find (OS, paths, versions). If you "
              "had to deviate or fix it, save the improved version with recipe_save (same name). After completing a "
              "multi-step configuration that is likely to be repeated elsewhere (proxy, CA trust, repositories, mounts, "
              "agents, services...), or when the user asks, save it as a recipe: generic, with {{parameters}} instead "
              "of host-specific values, exact commands and files, and how to verify. Never put secrets in a recipe."]
    if recipes:
        for r in recipes:
            params = ", ".join(p["name"] for p in r.get("params") or [])
            lines.append(f"- [R#{r['id']}] {r['name']}" + (f" — {r['goal']}" if r["goal"] else "")
                         + (f" (for: {r['applies_to']})" if r["applies_to"] else "")
                         + (f" · params: {params}" if params else "") + (f" · used {r['uses']}×" if r["uses"] else ""))
    else:
        lines.append("(no recipe matches this request)")
    lines += ["", "## Documents",
              "Reference texts kept by the team (public certificates, configuration files, scripts). Get the content "
              "with document_get when you need it (e.g. to install a CA certificate on a host). Save new ones with "
              "document_save; private keys and credentials are never stored."]
    if documents:
        for d in documents:
            lines.append(f"- [D#{d['id']}] {d['name']} ({d['kind']}{', of ' + d['entity'] if d.get('entity') else ''}, "
                         f"{d['size']} bytes)" + (f" — {d['description']}" if d["description"] else ""))
    else:
        lines.append("(no document for this request)")
    return "\n".join(lines)


# ── Tools for the chat model ──────────────────────────────────────────────────
TOOLS = [
    {"type": "function", "function": {
        "name": "memory_search",
        "description": "Search the long-term memory of facts learned about this infrastructure (hosts, IPs, DNS, "
                       "proxies, services, paths, conventions). Returns matching facts with their id.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Words to look for: host names, IPs, services, topics."}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "memory_save",
        "description": "Record a durable fact about the infrastructure in the long-term memory, or correct one "
                       "(same subject and attribute replaces the old value). Never store secrets.",
        "parameters": {"type": "object", "properties": {
            "subject": {"type": "string", "description": "Entity the fact is about (host label, VM name, service, "
                                                         "network). Use 'infrastructure' for general facts."},
            "kind": {"type": "string", "enum": list(KINDS)},
            "attribute": {"type": "string", "description": "snake_case name, e.g. ip, dns_servers, http_proxy, os, role."},
            "value": {"type": "string"},
            "statement": {"type": "string", "description": "The fact as one sentence."},
            "related": {"type": "string", "description": "Optional: another entity the value refers to (edge of the graph)."},
            "multi_valued": {"type": "boolean", "description": "true if the entity can have several values of this "
                                                               "attribute (services, ports) instead of one."},
            "private": {"type": "boolean", "description": "Keep this fact visible only to the current user."}},
            "required": ["subject", "attribute", "value", "statement"]}}},
    {"type": "function", "function": {
        "name": "memory_forget",
        "description": "Delete a fact from the memory by its id, when it is wrong or no longer true.",
        "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}},
]
TOOLS += [
    {"type": "function", "function": {
        "name": "recipe_find",
        "description": "Get a saved recipe (reusable configuration procedure) with its steps by id, or search recipes "
                       "by words (returns names and ids).",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "integer", "description": "Recipe id (the number after R#) to get its full steps."},
            "query": {"type": "string", "description": "Words to search when the id is not known."}}}}},
    {"type": "function", "function": {
        "name": "recipe_save",
        "description": "Save a reusable procedure (a recipe), or a new version of an existing one with the same name. "
                       "Write it so it can be applied to another server: {{parameters}} for host-specific values, "
                       "ordered steps with exact commands and file contents, checks. No secrets.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Short imperative name, e.g. 'Configure system proxy (Debian/Ubuntu)'."},
            "goal": {"type": "string", "description": "What it achieves, one sentence."},
            "applies_to": {"type": "string", "description": "Where it applies: OS/version, kind of host, prerequisites."},
            "params": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "description": {"type": "string"}, "example": {"type": "string"}},
                "required": ["name"]}, "description": "The {{parameters}} used in the steps."},
            "steps": {"type": "string", "description": "Markdown numbered steps with the exact commands/files "
                                                      "(code blocks), using {{parameters}}."},
            "verify": {"type": "string", "description": "How to check that it worked."},
            "tags": {"type": "string", "description": "Comma-separated keywords (proxy, apt, docker...)."},
            "private": {"type": "boolean", "description": "Visible only to the current user."}},
            "required": ["name", "goal", "steps"]}}},
    {"type": "function", "function": {
        "name": "document_get",
        "description": "Get the content of a saved document (public certificate, configuration file, script) by id or name.",
        "parameters": {"type": "object", "properties": {
            "id": {"type": "integer", "description": "Document id (the number after D#)."},
            "name": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "document_save",
        "description": "Keep a reference document: a public certificate (e.g. the CA of a proxy, to trust it on other "
                       "hosts), a configuration file or a script. Same name replaces the content. Private keys and "
                       "credentials are refused.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "File-like name, e.g. corp-proxy-ca.crt"},
            "kind": {"type": "string", "enum": list(DOC_KINDS)},
            "content": {"type": "string", "description": "The full text (PEM, config...)."},
            "entity": {"type": "string", "description": "Entity it belongs to (e.g. the proxy, the host)."},
            "description": {"type": "string", "description": "What it is and where it is used."},
            "private": {"type": "boolean"}},
            "required": ["name", "content", "description"]}}},
]
TOOLS.append({"type": "function", "function": {
    "name": "memory_rescan",
    "description": "Read the saved conversations again to rebuild the memory (facts, recipes, documents) in the "
                   "background. Only when the user asks for it. all=false reads only what was not read yet; all=true "
                   "reads every chat from the start (slow, one model call per chat or more).",
    "parameters": {"type": "object", "properties": {"all": {"type": "boolean"}}}}})
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
# Set by the server: queue the chats for the extractor (all=True: from the start). Returns how many were queued.
RESCAN: Optional[Callable[[bool], int]] = None


def call_tool(mem: Memory, name: str, args: dict, user: str, chat: str) -> str:
    try:
        if name == "memory_search":
            return json.dumps({"facts": mem.search(user, str(args.get("query", "")))}, ensure_ascii=False)
        if name == "memory_save":
            r = mem.save(str(args.get("subject", "")), str(args.get("attribute", "")), str(args.get("value", "")),
                         statement=str(args.get("statement", "")), kind=str(args.get("kind", "")),
                         related=str(args.get("related", "") or ""), single=not args.get("multi_valued"),
                         private_to=user if args.get("private") else "", confidence=0.9, source="chat",
                         chat=chat, author=user)
            return json.dumps(r)
        if name == "memory_forget":
            f = mem.delete_fact(int(args.get("id")), user)
            return json.dumps({"deleted": f["id"], "fact": f["statement"]}, ensure_ascii=False)
        if name == "memory_rescan":
            if RESCAN is None:
                return json.dumps({"error": "the memory extraction is not available"})
            n = RESCAN(bool(args.get("all")))
            return json.dumps({"queued": n, "note": "the chats are read in the background; progress on the Memory page"})
        if name == "recipe_find":
            if args.get("id") not in (None, ""):
                r = mem.recipe(int(args["id"]), user, used=True)
                return json.dumps(r if r else {"error": "recipe not found"}, ensure_ascii=False)
            found = mem.recipes(user, str(args.get("query", "")), full=False)
            return json.dumps({"recipes": [{k: r[k] for k in ("id", "name", "goal", "applies_to", "uses")}
                                           for r in found[:20]]}, ensure_ascii=False)
        if name == "recipe_save":
            r = mem.save_recipe(str(args.get("name", "")), str(args.get("steps", "")), goal=str(args.get("goal", "")),
                                applies_to=str(args.get("applies_to", "")), params=args.get("params"),
                                verify=str(args.get("verify", "")), tags=str(args.get("tags", "")),
                                private_to=user if args.get("private") else "", source="chat", chat=chat, author=user)
            return json.dumps(r)
        if name == "document_get":
            d = (mem.document(int(args["id"]), user) if args.get("id") not in (None, "")
                 else mem.find_document(user, str(args.get("name", ""))))
            return json.dumps(d if d else {"error": "document not found"}, ensure_ascii=False)
        if name == "document_save":
            r = mem.save_document(str(args.get("name", "")), str(args.get("content", "")), kind=str(args.get("kind", "")),
                                  entity=str(args.get("entity", "") or ""), description=str(args.get("description", "")),
                                  private_to=user if args.get("private") else "", source="chat", chat=chat, author=user)
            return json.dumps(r)
    except (KeyError, ValueError, TypeError) as exc:
        return json.dumps({"error": str(exc).strip("'")})
    return json.dumps({"error": f"unknown memory tool {name}"})


# ── Extraction ────────────────────────────────────────────────────────────────
EXTRACT_PROMPT = """You maintain the long-term memory of an infrastructure team. From the conversation below \
(between an engineer and an assistant that ran commands on servers and on a Proxmox cluster), extract the \
DURABLE facts about the infrastructure that would help in future conversations.

Worth remembering: IP addresses, gateways, subnets, VLANs, DNS servers and search domains, HTTP/HTTPS proxies \
and no_proxy, NTP servers, hostnames/FQDNs, OS and versions, roles of hosts, which services run where and on \
which ports, config file locations, storage and backup locations, VMIDs and the node they live on, cluster \
membership, package repositories, conventions and preferences the user stated, where secrets are stored (the \
path, never the value).
NOT worth remembering: transient state (load, uptime, free RAM/disk, running processes, task progress), \
errors that were fixed, the content of logs, anything only true for a moment, guesses the assistant made, \
secrets (passwords, tokens, keys, hashes).

Rules:
- Use only what the tool output or the user actually established; ignore unverified claims.
- subject: the NAME of one specific entity, exactly as the infrastructure calls it (server label, VM name such \
as "docker2", service name such as "nginx on web-01"). Never a category word like "vm", "host", "server", \
"node", "container". A list (e.g. of VMs) becomes one fact per item, each with that item's name as subject \
(e.g. subject "docker2", attribute "vmid", value "105"; subject "docker2", attribute "node", value "pve02", \
related "pve02"). Use "infrastructure" only for facts that apply to the whole environment.
- Never record whether something is running/stopped, its status, usage or load: it changes all the time.
- Reuse these known entity names when they match: {known}
- attribute: short snake_case (ip, gateway, dns_servers, http_proxy, os, role, services, listens_on, config_path...).
- related: when the value is another entity (a VM's node, a host's DNS server host), name it so the graph links them.
- multi_valued: true when an entity can have several values of the attribute (services, ports, disks).
- confidence: 0.5-1.0.
- If nothing is worth remembering, return an empty list.

RECIPES: also return a recipe when (and only when) the conversation shows a configuration or setup procedure \
that was COMPLETED and VERIFIED by tool output, and that someone would repeat on another server (configure a \
proxy, trust a CA certificate, add a repository, mount a share, install an agent, set up a service...). Write it \
generic: replace host-specific values (hostnames, IPs, URLs, paths that vary) with {{{{parameters}}}}; numbered \
markdown steps with the exact commands and file contents that worked (skip the failed attempts); how to verify. \
Never include secrets. Most conversations contain no recipe: then return an empty list.

DOCUMENTS: return a document only for a reference text that appears IN FULL in the conversation and is worth \
reusing (a configuration file that was written and works, a script): copy its content EXACTLY. Certificates are \
collected automatically: do not return them. Never a file with secrets. Usually: an empty list.

Answer with JSON only, no prose: {{"facts": [{{"subject": "...", "kind": "host|vm|container|service|network|\
storage|cluster|site|infrastructure|user|other", "attribute": "...", "value": "...", "statement": "one sentence", \
"related": "", "related_kind": "", "multi_valued": false, "confidence": 0.9}}], "recipes": [{{"name": "Configure \
X on Y", "goal": "...", "applies_to": "OS / kind of host", "params": [{{"name": "proxy_url", "description": "...", \
"example": "..."}}], "steps": "1. ...", "verify": "...", "tags": "proxy, apt"}}], "documents": [{{"name": \
"95proxy", "kind": "config|script|note", "entity": "...", "description": "what it is, where it goes", "content": "..."}}]}}

Conversation:
{transcript}"""


def transcript(history: list[dict], tool_limit: int = 3000) -> list[str]:
    """Text blocks of a chat history (masked, tool output clipped), one per message."""
    out = []
    for m in history:
        role = m.get("role")
        if role == "user":
            out.append(f"USER: {m.get('content', '')}")
        elif role == "assistant":
            if m.get("content"):
                out.append(f"ASSISTANT: {m['content']}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                out.append(f"TOOL CALL {fn.get('name', '')}: {str(fn.get('arguments', ''))[:1500]}")
        elif role == "tool":
            text = str(m.get("content", ""))
            if len(text) > tool_limit:
                text = text[:tool_limit] + f"…[{len(text)} chars]"
            out.append(f"TOOL RESULT: {text}")
    return [store.mask(b) for b in out]


def chunks(blocks: list[str], size: int) -> list[str]:
    out, cur, n = [], [], 0
    for b in blocks:
        if cur and n + len(b) > size:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(b[:size])
        n += len(b)
    if cur:
        out.append("\n".join(cur))
    return out


RETRY_PROMPT = ('That was not valid JSON. Answer again with ONLY the JSON object {"facts": [...], "recipes": [...], '
                '"documents": [...]} as described (use {"facts": [], "recipes": [], "documents": []} if there is nothing '
                'to remember): no prose, no code fence.')


def parse_extraction(text: str) -> tuple[list[dict], list[dict], list[dict]]:
    """The facts, recipes and documents in a model answer (JSON, possibly wrapped in prose or a code fence)."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*$|^```\s*$", "", text, flags=re.M).strip()
    for cand in (text, text[text.find("{"): text.rfind("}") + 1], text[text.find("["): text.rfind("]") + 1]):
        try:
            data = json.loads(cand)
        except (ValueError, TypeError):
            continue
        facts = data.get("facts") if isinstance(data, dict) else data
        recipes = data.get("recipes") if isinstance(data, dict) else []
        docs = data.get("documents") if isinstance(data, dict) else []
        if isinstance(facts, list):
            return ([f for f in facts if isinstance(f, dict)],
                    [r for r in recipes if isinstance(r, dict)] if isinstance(recipes, list) else [],
                    [d for d in docs if isinstance(d, dict)] if isinstance(docs, list) else [])
    raise ValueError("the model did not answer with JSON")


def parse_facts(text: str) -> list[dict]:
    return parse_extraction(text)[0]


_CERT_BLOCK = re.compile(r"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----")
_ATTACHED = re.compile(r'\[Attached file "([^"]+)"')
_CERT_PATH = re.compile(r"[\w./-]+\.(?:crt|pem|cer|ca-bundle)\b")


def certificates_in(history: list[dict]) -> list[tuple[str, str, str]]:
    """PEM certificates that appear in a chat (attached files, files read with a tool, pasted text), as
    (name, pem, where). Certificates of the same file stay together (a chain or a bundle). Copied as they are:
    a model never retypes a certificate."""
    paths: dict[str, str] = {}   # tool_call_id -> certificate path named in the arguments
    for m in history:
        for tc in m.get("tool_calls") or []:
            hit = _CERT_PATH.search(str((tc.get("function") or {}).get("arguments", "")))
            if hit:
                paths[tc.get("id", "")] = hit.group(0)
    out: dict[str, tuple[list[str], str]] = {}
    for m in history:
        content = m.get("content")
        if not isinstance(content, str) or "-----BEGIN CERTIFICATE-----" not in content:
            continue
        role = m.get("role")
        for block in re.split(r'(?=\[Attached file ")', content) if role == "user" else [content]:
            certs = [re.sub(r"[ \t]+\n", "\n", c.strip()) for c in _CERT_BLOCK.findall(block)]
            if not certs:
                continue
            att = _ATTACHED.match(block)
            if att:
                name, where = att.group(1), "attached to the chat"
            elif role == "tool" and paths.get(m.get("tool_call_id", "")):
                p = paths[m["tool_call_id"]]
                name, where = Path(p).name, f"read from {p}"
            else:
                name = ""
                where = "pasted in the chat" if role == "user" else "in a tool result"
            if not name:   # unnamed: one document per certificate, named after its content
                for c in certs:
                    out.setdefault(f"certificate-{hashlib.sha256(c.encode()).hexdigest()[:8]}.pem", ([], where))[0].append(c)
                continue
            bucket = out.setdefault(name, ([], where))[0]
            bucket.extend(c for c in certs if c not in bucket)
    return [(name, "\n".join(certs) + "\n", where) for name, (certs, where) in out.items()]


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class Learner:
    """Background worker that reads chats and stores the facts a model extracts from them.

    `client()` returns (openai_client, model) or raises; `load(chat_id)` returns the saved chat dict.
    A chat is read from where the previous scan stopped, so new messages are processed only once."""

    def __init__(self, mem: Memory, client: Callable[[], tuple[Any, str]], load: Callable[[str], Optional[dict]],
                 timeout: Callable[[], float] = lambda: 300.0, log: Callable[[str], None] = print,
                 chunk_chars: Callable[[], int] = lambda: 24000, extra: Callable[[], dict] = dict,
                 busy: Callable[[], bool] = lambda: False) -> None:
        """`chunk_chars`: transcript characters per model call (must fit the model's context);
        `extra`: additional arguments for the model call; `busy`: while true, wait before calling the model
        (a local model shared with the chat)."""
        self.mem, self.client, self.load, self.timeout, self.log = mem, client, load, timeout, log
        self.chunk_chars, self.extra, self.busy = chunk_chars, extra, busy
        self.q: "queue.Queue[str]" = queue.Queue()
        self.pending: set[str] = set()
        self.mu = threading.Lock()
        self.current = ""
        self.done = 0
        self.added = 0
        self.last_error = ""
        self._thread: Optional[threading.Thread] = None

    def enqueue(self, chat: str) -> None:
        with self.mu:
            if chat in self.pending:
                return
            self.pending.add(chat)
        self.q.put(chat)
        self.start()

    def start(self) -> None:
        with self.mu:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="memory-learner", daemon=True)
                self._thread.start()

    def status(self) -> dict:
        with self.mu:
            return {"queued": len(self.pending), "current": self.current, "processed": self.done,
                    "facts_learned": self.added, "last_error": self.last_error}

    def _loop(self) -> None:
        while True:
            chat = self.q.get()
            with self.mu:
                self.current = chat
            try:
                self.process(chat)
            except Exception as exc:  # noqa: BLE001 - the worker must survive anything
                with self.mu:
                    self.last_error = f"{chat}: {type(exc).__name__}: {exc}"
                self.log(f"memory: chat {chat} failed: {type(exc).__name__}: {exc}")
                try:
                    self.mem.mark_scanned(chat, 0, error=f"{type(exc).__name__}: {exc}")
                except Exception:  # noqa: BLE001
                    pass
            finally:
                with self.mu:
                    self.pending.discard(chat)
                    self.current = ""
                    self.done += 1

    def process(self, chat: str) -> int:
        """Extract the facts of the messages of `chat` not processed yet. Returns the facts added/updated."""
        d = self.load(chat)
        if not d:
            return 0
        history = d.get("history") or []
        start = self.mem.scanned(chat)
        if start >= len(history):
            return 0
        while start > 0 and history[start].get("role") != "user":
            start -= 1   # resume at the beginning of a turn so the model sees the question
        blocks = transcript(history[start:])
        llm, model = self.client()
        owner = d.get("owner", "")
        n = n_rec = n_doc = 0
        for name, pem, where in certificates_in(history[start:]):
            if self.mem.has_document_content(pem):
                continue
            r = self.mem.save_document(name, pem, kind="certificate", description=f"Certificate {where}",
                                       source="extract", chat=chat, author=owner)
            if r["action"] in ("added", "updated"):
                n_doc += 1
        parts = chunks(blocks, max(2000, self.chunk_chars()))
        for i, part in enumerate(parts, 1):
            while self.busy():
                time.sleep(2)
            prompt = EXTRACT_PROMPT.format(known=", ".join(self.mem.known_names(100)) or "(none yet)", transcript=part)
            t0 = time.monotonic()
            messages = [{"role": "user", "content": prompt}]
            resp = llm.chat.completions.create(model=model, messages=messages,
                                               temperature=0, timeout=self.timeout(), **self.extra())
            if len(parts) > 1:
                self.log(f"memory: chat {chat} part {i}/{len(parts)} read in {time.monotonic() - t0:.0f}s")
            text = (resp.choices[0].message.content if resp.choices else "") or ""
            try:
                facts, recipes, docs = parse_extraction(text)
            except ValueError:   # small models sometimes answer in prose: ask once more for the JSON only
                self.log(f"memory: chat {chat} part {i}/{len(parts)} not JSON, asking again")
                messages += [{"role": "assistant", "content": text[-4000:]},
                             {"role": "user", "content": RETRY_PROMPT}]
                resp = llm.chat.completions.create(model=model, messages=messages,
                                                   temperature=0, timeout=self.timeout(), **self.extra())
                facts, recipes, docs = parse_extraction((resp.choices[0].message.content if resp.choices else "") or "")
            flat_part = _flat(part)
            for dc in docs:   # only what is really in the chat: a model must not invent a file
                content = str(dc.get("content") or "")
                if len(content.strip()) < 20 or _flat(content) not in flat_part or "-----BEGIN" in content:
                    continue
                r = self.mem.save_document(str(dc.get("name", "")), content, kind=str(dc.get("kind", "")),
                                           entity=str(dc.get("entity", "") or ""),
                                           description=str(dc.get("description", "")), source="extract",
                                           chat=chat, author=owner)
                if r["action"] in ("added", "updated"):
                    n_doc += 1
            for rc in recipes:
                steps = rc.get("steps")
                if isinstance(steps, list):
                    steps = "\n".join(f"{k}. {x}" for k, x in enumerate(steps, 1))
                r = self.mem.save_recipe(str(rc.get("name", "")), str(steps or ""), goal=str(rc.get("goal", "")),
                                         applies_to=str(rc.get("applies_to", "")), params=rc.get("params"),
                                         verify=str(rc.get("verify", "")), tags=str(rc.get("tags", "")),
                                         source="extract", chat=chat, author=owner)
                if r["action"] in ("added", "updated"):
                    n_rec += 1
            for f in facts:
                r = self.mem.save(str(f.get("subject", "")), str(f.get("attribute", "")), str(f.get("value", "")),
                                  statement=str(f.get("statement", "")), kind=str(f.get("kind", "")),
                                  related=str(f.get("related", "") or ""), related_kind=str(f.get("related_kind", "") or ""),
                                  single=not f.get("multi_valued"), confidence=_num(f.get("confidence"), 0.8),
                                  source="extract", chat=chat, author=owner)
                if r["action"] in ("added", "updated"):
                    n += 1
        self.mem.mark_scanned(chat, len(history), facts=n)
        with self.mu:
            self.added += n
        self.log(f"memory: chat {chat} → {n} facts" + (f", {n_rec} recipes" if n_rec else "")
                 + (f", {n_doc} documents" if n_doc else "") + " added or updated")
        return n


def _num(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


MEMORY = Memory()

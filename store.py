"""SQLite storage for the login sessions and the audit trail (one file in the data volume).

The audit table is append-only by construction: triggers abort every UPDATE and DELETE, so the
history cannot be rewritten through the application (or by mistake)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

DATA_DIR = Path(os.getenv("INFRACHAT_DATA") or Path(__file__).resolve().parent / "data")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, created REAL NOT NULL, last_seen REAL NOT NULL,
    expires REAL NOT NULL, ip TEXT, ua TEXT);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(username);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, user TEXT, ip TEXT, ua TEXT, session TEXT,
    chat TEXT, category TEXT NOT NULL, action TEXT NOT NULL, target TEXT, status TEXT NOT NULL DEFAULT 'ok',
    detail TEXT, duration_ms INTEGER);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE INDEX IF NOT EXISTS audit_user ON audit(user, ts);
CREATE INDEX IF NOT EXISTS audit_cat ON audit(category, action, ts);
CREATE INDEX IF NOT EXISTS audit_chat ON audit(chat, ts);
CREATE TABLE IF NOT EXISTS prefs (
    user TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY (user, key));
CREATE TABLE IF NOT EXISTS prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL DEFAULT '',
    variables TEXT NOT NULL DEFAULT '[]', scope TEXT NOT NULL DEFAULT 'private', owner TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '', uses INTEGER NOT NULL DEFAULT 0, last_used REAL, created REAL NOT NULL,
    updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prompts_key ON prompts(key, scope, owner);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit trail is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'the audit trail is append-only'); END;
"""

_SECRET_KEY = re.compile(r"pass(word|wd)?|secret|token|api[_-]?key|private|credential|authorization|cookie|sudo", re.I)
_SECRET_TEXT = re.compile(
    r"""(?ix)(?<![\w.-])(?!no(?:passwd|password)\b)   # sudoers NOPASSWD:ALL is a tag, not a password
        ((?:"|')?(?:[\w.-]*(?:pass(?:word|wd)?|secret|token|api[_-]?key|authorization))(?:"|')?\s*[:=]\s*)
        ("[^"]*"|'[^']*'|[^\s,;&}]+)""")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
MASK = "••••••••"
MAX_TEXT = 4000


def mask(value: Any, depth: int = 0) -> Any:
    """Copy of `value` with secret-looking dictionary entries and inline secrets in text hidden."""
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {k: (MASK if _SECRET_KEY.search(str(k)) and v not in (None, "", False) else mask(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v, depth + 1) for v in value]
    if isinstance(value, str):
        return _SECRET_TEXT.sub(lambda m: m.group(1) + MASK, _PRIVATE_KEY.sub(MASK, value))
    return value


def clip(text: str, limit: int = MAX_TEXT) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit], True)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Store:
    def __init__(self) -> None:
        self._db: Optional[sqlite3.Connection] = None
        self._path = ""
        self._lock = threading.RLock()

    def _conn(self) -> sqlite3.Connection:
        path = str(Path(os.getenv("INFRACHAT_DATA") or DATA_DIR) / "infrachat.db")
        if self._db is None or path != self._path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            self._db, self._path = db, path
        return self._db

    def execute(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn().execute(sql, tuple(args)).fetchall()

    # ── sessions ─────────────────────────────────────────────────────────────
    # ── per-user preferences ─────────────────────────────────────────────────
    def get_prefs(self, user: str) -> dict:
        """The preferences a user saved, as {key: value} (values are JSON)."""
        return {r["key"]: json.loads(r["value"]) for r in self.execute("SELECT key, value FROM prefs WHERE user=?", [user])}

    def set_prefs(self, user: str, values: dict) -> None:
        now = time.time()
        with self._lock:
            c = self._conn()
            with c:
                for k, v in values.items():
                    c.execute("INSERT INTO prefs(user, key, value, updated) VALUES (?,?,?,?) ON CONFLICT(user, key) "
                              "DO UPDATE SET value=excluded.value, updated=excluded.updated", (user, k, json.dumps(v), now))

    # ── prompt library (1.15) ────────────────────────────────────────────────
    # Visibility: a prompt is shared (owner '') or private to its owner. As for recipes, everybody who can sign in
    # may edit or delete a shared prompt; a private one is invisible to the others.
    _PROMPT_VISIBLE = "(scope='shared' OR owner=?)"

    @staticmethod
    def _prompt_row(r: sqlite3.Row) -> dict:
        return {"id": r["id"], "name": r["name"], "text": r["text"], "description": r["description"],
                "tags": r["tags"], "mode": r["mode"], "variables": json.loads(r["variables"] or "[]"),
                "private": r["scope"] == "private", "author": r["author"], "uses": r["uses"],
                "last_used": r["last_used"], "created": r["created"], "updated": r["updated"]}

    def prompts(self, user: str) -> list[dict]:
        """The prompts the user can see, most used first."""
        rows = self.execute(f"SELECT * FROM prompts WHERE {self._PROMPT_VISIBLE} "
                            "ORDER BY uses DESC, COALESCE(last_used, 0) DESC, name COLLATE NOCASE", [user or "\0"])
        return [self._prompt_row(r) for r in rows]

    def prompt(self, pid: int, user: str) -> Optional[dict]:
        rows = self.execute(f"SELECT * FROM prompts WHERE id=? AND {self._PROMPT_VISIBLE}", [pid, user or "\0"])
        return self._prompt_row(rows[0]) if rows else None

    def save_prompt(self, p: dict, user: str, pid: Optional[int] = None) -> dict:
        """Add (pid None) or replace a prompt. `p` is already validated: key, name, text, description, tags, mode,
        variables (list), private. A name is unique among the shared prompts and among each user's private ones."""
        scope, owner = ("private", user or "") if p["private"] else ("shared", "")
        now = time.time()
        with self._lock:
            c = self._conn()
            with c:
                if pid is not None and not c.execute(f"SELECT 1 FROM prompts WHERE id=? AND {self._PROMPT_VISIBLE}",
                                                     (pid, user or "\0")).fetchone():
                    raise KeyError("prompt not found")
                clash = c.execute("SELECT id FROM prompts WHERE key=? AND scope=? AND owner=? AND id<>?",
                                  (p["key"], scope, owner, pid or -1)).fetchone()
                if clash:
                    raise ValueError(f"a {'private' if scope == 'private' else 'shared'} prompt named "
                                     f"'{p['name']}' already exists")
                vals = (p["key"], p["name"], p["text"], p["description"], p["tags"], p["mode"],
                        json.dumps(p["variables"], ensure_ascii=False), scope, owner)
                if pid is None:
                    pid = c.execute("INSERT INTO prompts(key, name, text, description, tags, mode, variables, scope, "
                                    "owner, author, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (*vals, user or "", now, now)).lastrowid
                else:
                    c.execute("UPDATE prompts SET key=?, name=?, text=?, description=?, tags=?, mode=?, variables=?, "
                              "scope=?, owner=?, updated=? WHERE id=?", (*vals, now, pid))
        return self.prompt(pid, user)

    def delete_prompt(self, pid: int, user: str) -> dict:
        p = self.prompt(pid, user)
        if p is None:
            raise KeyError("prompt not found")
        self.execute("DELETE FROM prompts WHERE id=?", (pid,))
        return p

    def prompt_used(self, pid: int) -> None:
        self.execute("UPDATE prompts SET uses=uses+1, last_used=? WHERE id=?", (time.time(), pid))

    def create_session(self, token: str, username: str, ttl: float, ip: str, ua: str) -> None:
        now = time.time()
        self.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
                     (hash_token(token), username, now, now, now + ttl, ip, ua[:200]))

    def get_session(self, token: str, ttl: float) -> Optional[dict]:
        """Return the session and slide its expiry; None if unknown or expired."""
        h, now = hash_token(token), time.time()
        rows = self.execute("SELECT * FROM sessions WHERE token_hash=?", (h,))
        if not rows:
            return None
        s = dict(rows[0])
        if s["expires"] < now:
            self.execute("DELETE FROM sessions WHERE token_hash=?", (h,))
            return None
        s["slid"] = False
        if now - s["last_seen"] > 30:  # sliding window, written at most twice a minute
            self.execute("UPDATE sessions SET last_seen=?, expires=? WHERE token_hash=?", (now, now + ttl, h))
            s["slid"] = True
        return s

    def delete_session(self, token: str) -> None:
        self.execute("DELETE FROM sessions WHERE token_hash=?", (hash_token(token),))

    def delete_user_sessions(self, username: str, keep_token: Optional[str] = None) -> int:
        keep = hash_token(keep_token) if keep_token else ""
        n = len(self.execute("SELECT 1 FROM sessions WHERE username=? AND token_hash<>?", (username, keep)))
        self.execute("DELETE FROM sessions WHERE username=? AND token_hash<>?", (username, keep))
        return n

    def last_seen(self) -> dict[str, float]:
        return {r[0]: r[1] for r in self.execute("SELECT username, MAX(last_seen) FROM sessions GROUP BY username")}

    def purge_sessions(self) -> None:
        self.execute("DELETE FROM sessions WHERE expires<?", (time.time(),))

    # ── audit ────────────────────────────────────────────────────────────────
    def audit(self, category: str, action: str, *, user: str = "", ip: str = "", ua: str = "", session: str = "",
              chat: str = "", target: str = "", status: str = "ok", detail: Any = None,
              duration_ms: Optional[int] = None, ts: Optional[float] = None) -> None:
        """Append one event. Never raises: auditing must not break the request being audited."""
        try:
            blob = json.dumps(mask(detail), ensure_ascii=False, default=str) if detail is not None else None
            self.execute(
                "INSERT INTO audit (ts,user,ip,ua,session,chat,category,action,target,status,detail,duration_ms) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts or time.time(), user, ip, ua[:200], session, chat, category, action, target[:300], status, blob, duration_ms))
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] audit write failed: {exc}", flush=True)

    @staticmethod
    def _where(f: dict) -> tuple[str, list]:
        cond, args = [], []
        for col in ("user", "category", "action", "status", "chat", "ip"):
            if f.get(col):
                cond.append(f"{col}=?")
                args.append(f[col])
        if f.get("since"):
            cond.append("ts>=?")
            args.append(float(f["since"]))
        if f.get("until"):
            cond.append("ts<=?")
            args.append(float(f["until"]))
        if f.get("q"):
            like = "%" + str(f["q"]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            cond.append("(user LIKE ? ESCAPE '\\' OR action LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\' "
                        "OR detail LIKE ? ESCAPE '\\' OR chat LIKE ? ESCAPE '\\')")
            args += [like] * 5
        return (" WHERE " + " AND ".join(cond)) if cond else "", args

    def audit_query(self, f: dict, limit: int = 100, before: Optional[int] = None) -> dict:
        where, args = self._where(f)
        total = self.execute(f"SELECT COUNT(*) FROM audit{where}", args)[0][0]
        cur = where + (" AND " if where else " WHERE ") + "id<?" if before else where
        rows = self.execute(f"SELECT * FROM audit{cur} ORDER BY id DESC LIMIT ?",
                            args + ([before] if before else []) + [max(1, min(limit, 500))])
        items = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"]) if d["detail"] else None
            items.append(d)
        return {"total": total, "items": items, "next": items[-1]["id"] if len(items) == limit else None}

    def audit_facets(self) -> dict:
        def distinct(col: str) -> list[str]:
            return [r[0] for r in self.execute(f"SELECT DISTINCT {col} FROM audit WHERE {col}<>'' ORDER BY {col}")]
        return {"users": distinct("user"), "categories": distinct("category"), "actions": distinct("action"),
                "statuses": distinct("status")}

    def audit_export(self, f: dict, fmt: str) -> tuple[str, str]:
        where, args = self._where(f)
        rows = self.execute(f"SELECT * FROM audit{where} ORDER BY id", args)
        if fmt == "json":
            out = [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]
            return json.dumps(out, ensure_ascii=False, indent=1), "application/json"
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "time_utc", "user", "ip", "category", "action", "target", "status", "chat", "duration_ms", "detail"])
        for r in rows:
            iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["ts"]))
            # a leading = + - @ would be executed as a formula by spreadsheet programs
            safe = lambda v: ("'" + v) if isinstance(v, str) and v and v[0] in "=+-@" else v  # noqa: E731
            w.writerow([r["id"], iso, safe(r["user"]), r["ip"], r["category"], r["action"], safe(r["target"]),
                        r["status"], r["chat"], r["duration_ms"], safe(r["detail"] or "")])
        return buf.getvalue(), "text/csv"


STORE = Store()

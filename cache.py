"""Small TTL cache: in memory by default, Redis when INFRACHAT_REDIS_URL is set.

Used for the router's decisions and the model list. Everything fails soft: a Redis outage or a
missing `redis` package never breaks a request, the cache just behaves as empty (and falls back
to memory so the feature keeps working)."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Optional

PREFIX = "infrachat:"
MAX_ENTRIES = 2000
DEFAULT_TTL = 3600


def enabled() -> bool:
    return os.getenv("INFRACHAT_CACHE", "1").strip().lower() not in ("0", "false", "no", "off")


def ttl_seconds() -> int:
    raw = os.getenv("INFRACHAT_CACHE_TTL", "")
    return int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_TTL


def make_key(*parts: object) -> str:
    h = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return h[:32]


class Cache:
    def __init__(self) -> None:
        self._mem: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()
        self._redis = None
        self._redis_url = ""
        self.hits = 0
        self.misses = 0
        self.last_error = ""

    # -- backend ---------------------------------------------------------------
    def _client(self):
        url = os.getenv("INFRACHAT_REDIS_URL", "").strip()
        if url != self._redis_url:
            self._redis_url, self._redis, self.last_error = url, None, ""
            if url:
                try:
                    import redis  # optional dependency, imported lazily
                    self._redis = redis.Redis.from_url(url, socket_connect_timeout=1.5, socket_timeout=1.5,
                                                       decode_responses=True)
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"{type(exc).__name__}: {exc}"
        return self._redis

    @property
    def backend(self) -> str:
        return "redis" if self._client() is not None and not self.last_error else "memory"

    # -- API -------------------------------------------------------------------
    def get(self, key: str) -> Optional[str]:
        if not enabled():
            return None
        key = PREFIX + key
        r = self._client()
        val: Optional[str] = None
        if r is not None:
            try:
                val = r.get(key)
                self.last_error = ""
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
        if val is None:
            with self._lock:
                item = self._mem.get(key)
                if item and item[0] > time.monotonic():
                    val = item[1]
                elif item:
                    del self._mem[key]
        if val is None:
            self.misses += 1
        else:
            self.hits += 1
        return val

    def set(self, key: str, value: str, ttl: Optional[int] = None) -> None:
        if not enabled():
            return
        key, ttl = PREFIX + key, ttl or ttl_seconds()
        r = self._client()
        if r is not None:
            try:
                r.set(key, value, ex=ttl)
                self.last_error = ""
                return
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            if len(self._mem) >= MAX_ENTRIES:
                now = time.monotonic()
                for k in [k for k, (exp, _) in self._mem.items() if exp <= now] or list(self._mem)[:MAX_ENTRIES // 10]:
                    self._mem.pop(k, None)
            self._mem[key] = (time.monotonic() + ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._mem.clear()
        r = self._client()
        if r is not None:
            try:
                for k in r.scan_iter(PREFIX + "*", count=500):
                    r.delete(k)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
        self.hits = self.misses = 0

    def stats(self) -> dict:
        with self._lock:
            entries = len(self._mem)
        return {"enabled": enabled(), "backend": self.backend, "entries": entries, "hits": self.hits,
                "misses": self.misses, "ttl": ttl_seconds(), "error": self.last_error}


CACHE = Cache()

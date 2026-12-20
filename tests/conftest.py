"""Shared fixtures. The environment is isolated *before* `server` is imported, because the module
reads INFRACHAT_DATA / INFRACHAT_ENV_FILE at import time."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="infrachat-tests-"))
(_TMP / "test.env").write_text("FOO=1\n", encoding="utf-8")
os.environ["INFRACHAT_DATA"] = str(_TMP / "data")
os.environ["INFRACHAT_ENV_FILE"] = str(_TMP / "test.env")
for var in ("INFRACHAT_MAX_TOOL_ROUNDS", "INFRACHAT_ALLOWED_ORIGINS", "INFRACHAT_STREAMING", "INFRACHAT_LOG_LEVEL",
            "INFRACHAT_AUTH", "INFRACHAT_ALLOW_REGISTRATION", "INFRACHAT_SESSION_HOURS", "INFRACHAT_SESSION_MINUTES", "INFRACHAT_LDAP_URL", "INFRACHAT_LDAP_BIND_PASSWORD",
            "INFRACHAT_LDAP_BASE_DN", "INFRACHAT_LDAP_USERS_DN", "INFRACHAT_LDAP_BIND_DN", "INFRACHAT_LDAP_FLAVOR", "INFRACHAT_LLDAP_URL",
            "INFRACHAT_ROUTER_HEURISTIC", "INFRACHAT_CACHE", "INFRACHAT_CACHE_TTL", "INFRACHAT_REDIS_URL"):
    os.environ.pop(var, None)
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def sv():
    import server
    return server


@pytest.fixture(scope="session")
def agent(sv):
    return sv.agent


@pytest.fixture(autouse=True)
def reset_state(sv):
    """Every test starts from a clean application state and a pristine env file."""
    import config_store

    config_store.ENV_PATH.write_text("FOO=1\n", encoding="utf-8")
    for var in ("INFRACHAT_MAX_TOOL_ROUNDS", "INFRACHAT_ALLOWED_ORIGINS", "INFRACHAT_STREAMING", "INFRACHAT_LOG_LEVEL",
                "INFRACHAT_ROUTER_HEURISTIC", "INFRACHAT_CACHE", "INFRACHAT_CACHE_TTL", "INFRACHAT_REDIS_URL",
                "INFRACHAT_AUTH", "INFRACHAT_ALLOW_REGISTRATION", "INFRACHAT_SESSION_HOURS", "INFRACHAT_SESSION_MINUTES", "INFRACHAT_LDAP_URL",
                "INFRACHAT_LDAP_BIND_PASSWORD", "INFRACHAT_LDAP_BASE_DN", "INFRACHAT_LDAP_USERS_DN",
                "INFRACHAT_LDAP_BIND_DN", "INFRACHAT_LDAP_FLAVOR", "INFRACHAT_LLDAP_URL"):
        os.environ.pop(var, None)
    sv.S.turns.clear()
    sv.cache.CACHE.clear()
    sv.S.sessions.clear()
    sv.S.events.clear()
    sv.S.cancel.clear()
    sv.S.available = []
    sv.S.turns.clear()
    os.environ["INFRACHAT_MEMORY"] = "0"   # tests that need the memory turn it on and get an empty one
    for var in ("INFRACHAT_MEMORY_PROVIDER", "INFRACHAT_MEMORY_MODEL", "INFRACHAT_VISION_PROVIDER", "INFRACHAT_VISION_MODEL",
                "INFRACHAT_ATTACH_CHARS", "INFRACHAT_MEMORY_FACTS", "INFRACHAT_MEMORY_CHARS"):
        os.environ.pop(var, None)
    sv.memory.MEMORY.reset()
    yield
    sv.S.cancel.clear()


class FakeClient:
    """Stand-in for MCPClient."""

    def __init__(self, n_tools=1, prefix="t"):
        self.n, self.prefix, self.dead, self.closed = n_tools, prefix, False, False

    def initialize(self): pass
    def list_tools(self): return [{"name": f"{self.prefix}{i}"} for i in range(self.n)]
    def call_tool(self, name, args): return f"ok:{name}"
    def close(self): self.closed = True
    def _dead_error(self): return "dead"

import sys
import time

import pytest


def test_process_that_exits_at_startup_fails_fast(agent):
    c = agent.MCPClient("early-exit", ["sh", "-c", "echo boom >&2; exit 3"])
    t = time.time()
    with pytest.raises(RuntimeError, match="not running") as exc:
        c.initialize()
    assert time.time() - t < 5          # the init timeout is 300 s
    assert "boom" in str(exc.value)     # last stderr line is included
    assert c.dead


DIES_IN_CALL = r'''
import sys, json
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}), flush=True)
    elif m.get("method") == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "ping"}]}}), flush=True)
    elif m.get("method") == "tools/call":
        sys.exit(1)
'''


def test_process_dying_during_a_call_fails_fast(agent):
    c = agent.MCPClient("dies", [sys.executable, "-c", DIES_IN_CALL])
    c.initialize()
    assert [t["name"] for t in c.list_tools()] == ["ping"]
    t = time.time()
    with pytest.raises(RuntimeError, match="not running"):
        c.call_tool("ping", {})         # the call timeout is 600 s
    assert time.time() - t < 5
    assert c.dead

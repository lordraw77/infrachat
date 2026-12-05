import threading

from conftest import FakeClient


def test_prefixes_colliding_tool_names(agent):
    r = agent.ToolRegistry()
    r.add("proxmox", FakeClient(2))
    r.add("linux", FakeClient(2))
    names = [t["function"]["name"] for d in ("proxmox", "linux") for t in r.by_domain[d]]
    assert names == ["t0", "t1", "linux__t0", "linux__t1"]
    assert r.domain_of("linux__t0") == "linux"


def test_readers_see_consistent_state_while_an_mcp_is_swapped(agent):
    r = agent.ToolRegistry()
    r.add("proxmox", FakeClient(3))
    r.add("linux", FakeClient(2, prefix="l"))
    errors, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                for tools in r.by_domain.values():
                    len(tools)
                r.tools_for(["proxmox", "linux"])
                r.call("t0", {})
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

    threads = [threading.Thread(target=reader) for _ in range(4)]
    [t.start() for t in threads]
    old = r.clients["linux"]
    for i in range(20):
        r.add("linux", FakeClient(2 + i % 3, prefix="l"))
    r.remove("linux")
    stop.set()
    [t.join() for t in threads]
    assert errors == []
    assert old.closed and "linux" not in r.by_domain


def test_failed_start_closes_the_client(agent):
    class Broken(FakeClient):
        def initialize(self): raise RuntimeError("boom")

    c = Broken()
    r = agent.ToolRegistry()
    try:
        r.add("x", c)
    except RuntimeError:
        pass
    assert c.closed and "x" not in r.by_domain


def test_dead_mcp_is_restarted_on_the_next_call(agent):
    generation = [0]

    def starter():
        generation[0] += 1
        return FakeClient(1)

    r = agent.ToolRegistry()
    r.add("proxmox", starter(), starter)
    r.clients["proxmox"].dead = True
    assert r.call("t0", {}) == "ok:t0" and generation[0] == 2


def test_dead_mcp_without_starter_or_with_failing_starter_reports_a_clear_error(agent):
    r = agent.ToolRegistry()
    r.add("proxmox", FakeClient(1))
    r.clients["proxmox"].dead = True
    assert "stopped" in r.call("t0", {})

    def bad():
        raise RuntimeError("docker unavailable")

    r.add("proxmox", FakeClient(1), bad)
    r.clients["proxmox"].dead = True
    out = r.call("t0", {})
    assert "could not be restarted" in out and "docker unavailable" in out

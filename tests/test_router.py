import types

from conftest import FakeClient

AVAILABLE = ["proxmox", "linux"]


def broken_llm():
    def create(**_):
        raise RuntimeError("llm down")
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def test_single_domain_needs_no_llm(agent):
    assert agent.route_request(broken_llm(), "m", "anything", ["linux"]) == ["linux"]


def test_heuristics_when_the_llm_fails(agent):
    llm = broken_llm()
    assert agent.route_request(llm, "m", "list all VMs", AVAILABLE) == ["proxmox"]
    assert agent.route_request(llm, "m", "show docker logs", AVAILABLE) == ["linux"]


def test_follow_up_without_keywords(agent):
    llm = broken_llm()
    assert agent.route_request(llm, "m", "now restart it", AVAILABLE) == AVAILABLE
    assert agent.route_request(llm, "m", "now restart it", AVAILABLE, [], ["proxmox"]) == ["proxmox"]
    assert agent.route_request(llm, "m", "do it again", AVAILABLE, ["show docker logs"], []) == ["linux"]


def test_recent_context_collects_messages_and_tool_domains(agent):
    reg = agent.ToolRegistry()
    reg.add("proxmox", FakeClient(1))
    history = [
        {"role": "user", "content": "list the vms"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "t0", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "1", "content": "x"},
    ]
    assert agent.recent_context(history, reg) == (["list the vms"], ["proxmox"])


def test_llm_router_receives_the_recent_messages(agent):
    seen = {}

    def create(**kwargs):
        seen.update(kwargs)
        msg = types.SimpleNamespace(content='{"domains": ["proxmox"]}')
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    llm = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    assert agent.route_request(llm, "m", "restart it", AVAILABLE, ["list the vms"], []) == ["proxmox"]
    prompt = seen["messages"][1]["content"]
    assert "list the vms" in prompt and "restart it" in prompt

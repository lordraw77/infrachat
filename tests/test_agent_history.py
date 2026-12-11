"""History compaction: what is sent to the model when a chat gets long (1.13)."""
import mcp_agent as agent


def _turn(i, result_chars=5000):
    return [{"role": "user", "content": f"request {i}"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "execute_command", "arguments": '{"command": "ls"}'}}]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * result_chars},
            {"role": "assistant", "content": f"answer {i}"}]


def test_short_history_is_sent_as_it_is():
    h = _turn(1, 100)
    sent, st = agent.compact_history(h, 100000)
    assert sent == h and st == {"shortened": 0, "dropped": 0}


def test_old_tool_results_are_shortened_current_ones_kept():
    h = _turn(1) + _turn(2)
    sent, st = agent.compact_history(h, 100000)
    assert st["shortened"] == 1 and len(sent[2]["content"]) < 1200 and "left out" in sent[2]["content"]
    assert sent[6]["content"] == "x" * 5000           # the current request keeps its tool output
    assert h[2]["content"] == "x" * 5000               # the saved history is untouched


def test_oldest_requests_are_dropped_whole_with_a_note():
    h = [m for i in range(1, 30) for m in _turn(i)]
    sent, st = agent.compact_history(h, 8000)
    assert st["dropped"] > 0 and sent[0]["role"] == "user" and "request 1" in sent[0]["content"]
    assert sent[-4]["content"] == "request 29" and sent[-2]["content"] == "x" * 5000
    ids = {tc["id"] for m in sent for tc in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in ids for m in sent if m["role"] == "tool")   # every result keeps its call


def test_a_huge_current_request_cuts_its_older_tool_results():
    h = [{"role": "user", "content": "go"}]
    for i in range(6):
        h += [{"role": "assistant", "content": "", "tool_calls": [{"id": f"t{i}", "type": "function",
               "function": {"name": "x", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": f"t{i}", "content": "y" * 20000}]
    sent, st = agent.compact_history(h, 50000)
    assert st["shortened"] == 4 and sent[-1]["content"] == "y" * 20000 and sent[-3]["content"] == "y" * 20000

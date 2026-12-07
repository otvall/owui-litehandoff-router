"""Verify current exports with stock memory and provider-side wire assertions."""

import json
from pathlib import Path

import parallel_acceptance as product
import parallel_gate as gate
from parallel_background_smoke import wait_for_parent_text


def check():
    assert gate.ROOT == Path("/tmp/lhr-parallel-gate")
    assert gate.api("/api/version")["version"] == "0.13.5"
    product.install(agent_test_filters=False)
    valves_path = "/api/v1/functions/id/lhr_parallel_preparation/valves"
    gate.api(valves_path + "/update", {**gate.api(valves_path), "tool_result_history_limit": 0})
    config = gate.api("/api/v1/configs/export")
    permissions = config.get("user.permissions") or {}
    gate.api("/api/v1/configs/import", {"config": {
        "memories.enable": True, "memories.system_context.enable": True,
        "user.permissions": {**permissions, "features": {**(permissions.get("features") or {}), "memories": True}},
    }})
    state = json.loads(gate.STATE.read_text())
    for key in ("user", "user2"):
        token = state[key]["token"]
        gate.api("/api/v1/memories/add", {"content": f"CONTEXT_MEMORY_{key.upper()} is my preferred forecast label."},
                 token=token)
    ordinary = product.finish(product.start("handoff a CONTEXT_GATE with native memory", user_key="user2", features={"memory": True}))
    assert ordinary["message"]["content"].startswith("FORECAST_A:"), ordinary["message"].get("error")

    group = product.start("BACKGROUND_TWO CONTEXT_GATE with native memory retry context",
                          features={"memory": True})
    history = wait_for_parent_text(group, state["user"]["token"], "Presentation ready from both complete forecasts.")
    reply = next(m for m in history if m.get("content") == "Presentation ready from both complete forecasts.")
    assert len(gate.children(group["chat_id"])) == 2
    presentation_id = next(item["call_id"] for item in reply["output"] if item.get("name") == "make_presentation")
    full = next(item["output"] for item in reply["output"]
                if item.get("type") == "function_call_output" and item["call_id"] == presentation_id)
    assert sum(len(part.get("text", "")) for part in full) > 10000

    rows = [json.loads(line) for line in (gate.ROOT / "context-provider-wire.jsonl").read_text().splitlines()]
    normal_a = [row for row in rows if row["model"] == "pgate-a" and ordinary["message_id"] in str(row["messages"])]
    assert normal_a and any("CONTEXT_MEMORY_USER2 " in str(row["messages"]) for row in normal_a)
    assert not any("CONTEXT_MEMORY_USER " in str(row["messages"]) for row in normal_a)
    workers = [row for row in rows if row["model"] in ("pgate-a", "pgate-b") and group["message_id"] in str(row["messages"])]
    assert {row["model"] for row in workers} == {"pgate-a", "pgate-b"}
    assert not any("CONTEXT_MEMORY_" in str(row["messages"]) for row in workers)

    c_replies = [row["messages"] for row in rows if row["model"] == "pgate-c"
                 and any(m.get("tool_call_id") == presentation_id for m in row["messages"])]
    assert len(c_replies) >= 2, len(c_replies)
    contents = []
    for messages in c_replies:
        assistant = next(m for m in messages if any(c["id"] == presentation_id for c in m.get("tool_calls") or []))
        assert assistant["role"] == "assistant" and "content" in assistant and assistant["content"] is None, assistant
        result = next(m for m in messages if m.get("tool_call_id") == presentation_id)
        assert messages.index(assistant) < messages.index(result)
        contents.append(result["content"])
    assert len(contents[0]) > 10000 and "Tool result shortened" in contents[-1]
    print("Current exports through the selected provider: native actor memory, isolated workers, content:null, "
          "matching C Tool ID, overflow retry, and full result in the chat")


if __name__ == "__main__":
    check()

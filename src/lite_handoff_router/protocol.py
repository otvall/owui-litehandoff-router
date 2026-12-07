"""Handoff is a completed, server-witnessed Tool exchange, not text parsing."""

import json
from uuid import uuid4

from .runtime import require
from .parallel_state import control_generation, handoff_barrier
from .resources import check_routing_skill
from .routing_trace import record_routing_event

AGENT_HISTORY_HEADING = "[Conversation history]"
SHARED_SUMMARY_PREFIX = "[Shared conversation summary]\n"


def delegate_tool(adapter, request, user, metadata, state):
    """Build a request-local native Tool; no Workspace Tool upload is needed."""
    async def lite_delegate(agent_id: str) -> str:
        actor = await adapter.user(user.id)
        current = require(request, metadata, actor.id)
        if current is not state:
            raise ValueError("Stale delegate request context")
        target = agent_id if agent_id in state["registry"] else None
        try:
            control_generation(current, "lite_delegate", {"agent_id": agent_id})
            result = await delegate(adapter, request, actor, current, agent_id)
        except Exception:
            await record_routing_event(adapter, state, actor, "handoff", "rejected", target)
            raise
        await record_routing_event(adapter, state, actor, "handoff", "accepted", target)
        return result

    return {
        "spec": {
            "name": "lite_delegate",
            "description": (
                "Hand off this user request and its current chat to an exact advertised Workspace Model ID. "
                "Call alone. Pass only agent_id; do not pass task or rewrite the user's request."
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"agent_id": {
                    "type": "string",
                    "description": "Workspace Model ID from the current routing manifest.",
                    "enum": list(state["registry"]),
                }},
                "required": ["agent_id"],
            },
        },
        "callable": lite_delegate,
    }


def tool_image(message):
    content = message.get("content")
    return (message.get("role") == "user" and isinstance(content, list) and len(content) > 1
            and content[0] == {"type": "text", "text": "Here are the images from the tool results above. Please analyze them."}
            and all(p.get("type") == "image_url" for p in content[1:]))


def actual_user(message):
    return message.get("role") == "user" and not tool_image(message)


def last_user(messages):
    return next((i for i in range(len(messages) - 1, -1, -1)
                 if actual_user(messages[i])), -1)


def object_value(content):
    if isinstance(content, dict):
        return content
    try:
        value = json.loads(content)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def completed_pairs(messages):
    """Pair within one batch only; repeated IDs with conflicting evidence fail closed."""
    pairs, calls, results = [], {}, {}

    def finish():
        for call_id, occurrences in calls.items():
            outputs = results.get(call_id, [])
            if len(occurrences) == 1 and outputs and all(messages[i] == messages[outputs[0]] for i in outputs):
                index, ordinal = occurrences[0]
                pairs.append((index, ordinal, outputs[0]))
        calls.clear()
        results.clear()

    for index, message in enumerate(messages):
        role = message.get("role")
        if role == "assistant" or actual_user(message):
            finish()
        if role == "assistant":
            for ordinal, call in enumerate(message.get("tool_calls") or []):
                if call.get("id"):
                    calls.setdefault(call["id"], []).append((index, ordinal))
        elif role == "tool" and message.get("tool_call_id") in calls:
            results.setdefault(message["tool_call_id"], []).append(index)
    finish()
    return pairs


def check_routing_result_limits(state, messages):
    """A server-observed routing call cannot continue with a truncated receipt."""
    routing_call_ids = {
        call.get("id") for call in state.get("audit", ())
        if call.get("name") in {"lite_delegate", "delegate_task"}
    } - {None}
    for message in messages[state.get("user_boundary", last_user(messages)) + 1:]:
        if message.get("role") != "tool" or message.get("tool_call_id") not in routing_call_ids:
            continue
        content = message.get("content")
        if isinstance(content, str) and "\n\n[Truncated: " in content and not object_value(content):
            raise ValueError("OWUI truncated a routing Tool result (tools.output_max_chars). "
                             "The request cannot continue with an incomplete result.")


async def delegate(adapter, request, user, state, agent_id):
    handoff_barrier(state)
    if state["active_agent"]:
        raise ValueError("Nested delegation is disabled")
    if agent_id not in state["registry"]:
        raise ValueError("agent_id is not in the current permitted registry; use the exact Workspace Model ID")
    await adapter.model(request, agent_id, user)
    await check_routing_skill(adapter, request, user, state["router_id"], state["registry"][agent_id])
    if state["pending"]:
        state["handoff_conflict"] = True
        raise ValueError("Competing handoffs in one request are not supported")
    pending = {"__lite_delegate__": "v2", "agent_id": agent_id, "request_id": state["request_id"], "nonce": uuid4().hex,
               "router_calls": list(state.get("audit") or [])}
    if state.get("parallel", {}).get("source_reply_id"):
        call = next(call for call in state["audit"] if call["generation"] == state["generation"])
        state["background_handoff"] = await adapter.accept_background_handoff(
            state, user, agent_id, call["id"], pending["nonce"])
    state["pending"].append(pending)
    state["phase"] = "pending-handoff"
    return json.dumps(pending, ensure_ascii=False)


def confirmed_target(state, messages):
    if state["active_agent"]:
        return state["active_agent"]
    if state.get("handoff_conflict"):
        raise ValueError("Ambiguous or competing delegate exchange")
    if not state["pending"]:
        return None
    current = messages[state.get("user_boundary", last_user(messages)) + 1:]
    calls = [(i, n, call) for i, m in enumerate(current) for n, call in enumerate(m.get("tool_calls") or [])
             if call.get("function", {}).get("name") == "lite_delegate"]
    if len(state["pending"]) != 1 or len(calls) != 1:
        raise ValueError("Ambiguous or competing delegate exchange")
    expected = state["pending"][0]
    matches = []
    for index, ordinal, result_index in completed_pairs(current):
        call = current[index]["tool_calls"][ordinal]
        if call.get("function", {}).get("name") != "lite_delegate":
            continue
        arguments = object_value(call["function"].get("arguments"))
        result = object_value(current[result_index].get("content"))
        if arguments.get("agent_id") == expected["agent_id"] and result == expected:
            matches.append(call["id"])
    if len(matches) != 1:
        raise ValueError("Incomplete or contradictory delegate Tool exchange")
    state["handoff_call_id"] = matches[0]
    return expected["agent_id"]

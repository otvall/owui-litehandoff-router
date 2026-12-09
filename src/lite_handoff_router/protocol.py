"""Handoff is a completed, server-witnessed Tool exchange, not text parsing."""

import json
import re
from uuid import uuid4

from .runtime import require
from .resources import check_routing_skill
from .routing_trace import record_routing_event

AGENT_HISTORY_HEADING = "[Conversation history]"
SHARED_SUMMARY_PREFIX = "[Shared conversation summary]\n"


def control_generation(state, name, arguments):
    if state.get("active_agent"):
        raise ValueError("Nested delegation is disabled")
    calls = [c for c in state.get("audit", []) if c.get("generation") == state.get("generation")]
    if not calls:
        raise ValueError("Cannot verify " + name + ": no Tool calls were observed in its actual generation")
    if len(calls) != 1:
        raise ValueError(name + " must be the only Tool call in its actual generation")
    if not calls[0].get("id") or calls[0].get("name") != name or calls[0].get("executor") != {"kind": "router"}:
        raise ValueError(name + " does not match the observed Router Tool call")
    observed = calls[0].get("arguments")
    # OWUI strips its display fields and the legacy task argument before invocation.
    # The original user question is always taken from the server-bound conversation.
    if (not isinstance(observed, dict) or
            {key: value for key, value in observed.items() if key not in {"__approval__", "__labels__", "task"}} != arguments):
        raise ValueError(name + " arguments do not match the observed Tool call")
    return calls[0]["id"]


def delegate_tool(adapter, request, user, metadata, state):
    """Build a request-local native Tool; no Workspace Tool upload is needed."""
    async def lite_delegate(agent_id: str) -> str:
        actor = await adapter.user(user.id)
        current = require(request, metadata, actor.id)
        if current is not state:
            raise ValueError("Stale delegate request context")
        target = agent_id if agent_id in state["registry"] else None
        try:
            call_id = control_generation(current, "lite_delegate", {"agent_id": agent_id})
            result = await delegate(adapter, request, actor, current, agent_id, call_id=call_id)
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


async def delegate(adapter, request, user, state, agent_id, *, call_id=None):
    if state["active_agent"]:
        raise ValueError("Nested delegation is disabled")
    if agent_id not in state["registry"]:
        raise ValueError("agent_id is not in the current permitted registry; use the exact Workspace Model ID")
    await adapter.model(request, agent_id, user)
    await check_routing_skill(adapter, request, user, state["router_id"], state["registry"][agent_id])
    pending = {"__lite_delegate__": "v2", "agent_id": agent_id, "request_id": state["request_id"], "nonce": uuid4().hex}
    state["pending_call_id"] = call_id
    state["pending"].append(pending)
    if call_id and state.get("routing_trace") is not None:
        record = {"call_id": call_id, "receipt": pending}
        state["routing_trace"]["handoff"] = record
        state.setdefault("saved_handoffs", []).append(record)
    state["phase"] = "pending-handoff"
    if len(state["pending"]) != 1:
        raise ValueError("Competing handoffs in one request are not supported")
    return json.dumps(pending, ensure_ascii=False)


def matching_receipt(content, expected, call_id):
    if object_value(content) == expected:
        return True
    if not call_id or not isinstance(content, str):
        return False
    # OWUI appends this note after truncating an already executed Tool result.
    raw = json.dumps(expected, ensure_ascii=False)
    prefix, separator, note = content.rpartition("\n\n")
    limit = len(prefix)
    if not separator or not 0 < limit < len(raw) or prefix != raw[:limit]:
        return False
    return re.fullmatch(
        rf"\[Truncated: {len(raw)} characters, limit {limit}(?:, full result saved to [^\r\n]+ on the machine)?\]",
        note,
    ) is not None


def restore_handoff_receipts(messages, records):
    """Expand only a result with its server-witnessed call ID and matching receipt."""
    if not records:
        return
    for i, n, r in completed_pairs(messages):
        call = messages[i]["tool_calls"][n]
        if (call.get("function") or {}).get("name") != "lite_delegate":
            continue
        args = object_value(call["function"].get("arguments"))
        matches = [record["receipt"] for record in records if record["call_id"] == call.get("id")
                   and args.get("agent_id") == record["receipt"]["agent_id"]
                   and matching_receipt(messages[r].get("content"), record["receipt"], record["call_id"])]
        if len(matches) == 1:
            messages[r]["content"] = json.dumps(matches[0], ensure_ascii=False)


def confirmed_target(state, messages):
    if state["active_agent"]:
        return state["active_agent"]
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
        call_id = state.get("pending_call_id")
        if call_id and call.get("id") != call_id:
            continue
        if (arguments.get("agent_id") == expected["agent_id"]
                and matching_receipt(current[result_index].get("content"), expected, call_id)):
            # Use canonical evidence for this request's history projection.
            if isinstance(current[result_index].get("content"), str):
                current[result_index]["content"] = json.dumps(expected, ensure_ascii=False)
            matches.append(expected["agent_id"])
    if len(matches) != 1:
        raise ValueError("Incomplete or contradictory delegate Tool exchange")
    return matches[0]

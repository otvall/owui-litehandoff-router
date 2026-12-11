"""Handoff is a completed, server-witnessed Tool exchange, not text parsing."""

import json
import re
from uuid import uuid4

from .handoff_plan import selected_handoff_step
from .runtime import require
from .resources import check_routing_skill
from .routing_trace import record_routing_event

AGENT_HISTORY_HEADING = "[Conversation history]"
SHARED_SUMMARY_PREFIX = "[Shared conversation summary]\n"


def control_generation(state, name, arguments):
    if state.get("stopped"):
        raise ValueError("Ход остановлен.")
    agent = state.get("active_agent")
    if agent:
        raise ValueError("Nested delegation is disabled")
    calls = [c for c in state.get("audit", []) if c.get("generation") == state.get("generation")]
    if not calls:
        raise ValueError("Cannot verify " + name + ": no Tool calls were observed in its actual generation")
    if len(calls) != 1:
        raise ValueError(name + " must be the only Tool call in its actual generation")
    executor = {"kind": "router"}
    if not calls[0].get("id") or calls[0].get("name") != name or calls[0].get("executor") != executor:
        raise ValueError(name + " does not match the observed Router Tool call")
    observed = calls[0].get("arguments")
    # OWUI strips its display fields before invocation.
    # The original user question is always taken from the server-bound conversation.
    if (not isinstance(observed, dict) or
            {key: value for key, value in observed.items() if key not in {"__approval__", "__labels__"}} != arguments):
        raise ValueError(name + " arguments do not match the observed Tool call")
    return calls[0]["id"]


def delegate_tool(adapter, request, user, metadata, state):
    """Build a request-local native Tool; no Workspace Tool upload is needed."""
    stage_count = len(state.get("stages", []))
    async def lite_delegate(agent_id: str, objective: str) -> str:
        actor = await adapter.user(user.id)
        current = require(request, metadata, actor.id)
        if current is not state or stage_count != len(state.get("stages", [])):
            raise ValueError("Stale delegate request context")
        target = agent_id if agent_id in state["registry"] else None
        try:
            arguments = {"agent_id": agent_id, "objective": objective}
            call_id = control_generation(current, "lite_delegate", arguments)
            if not isinstance(objective, str) or not objective.strip():
                raise ValueError("A nonempty stage objective is required")
            result = await delegate(adapter, request, actor, current, agent_id, call_id=call_id,
                                    arguments=arguments)
        except Exception:
            await record_routing_event(adapter, state, actor, "handoff", "rejected", target)
            raise
        await record_routing_event(adapter, state, actor, "handoff", "accepted", target)
        return result

    return {
        "spec": {
            "name": "lite_delegate",
            "description": (
                "Assign the next ready stage of the user's request to one specialist. "
                "After reading its full routing profile, call this tool alone, with no accompanying text."
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "Workspace Model ID from the current routing manifest.",
                        "enum": list(state["registry"]),
                    },
                    "objective": {
                        "type": "string", "minLength": 1,
                        "description": "One direct instruction: this specialist's action, relevant input, "
                                       "and observable outcome. Leave the Router's rationale, later actions, "
                                       "their conditions and recipients out of this stage's assignment.",
                    },
                },
                "required": ["agent_id", "objective"],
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


async def delegate(adapter, request, user, state, agent_id, *, call_id, arguments=None):
    if state["active_agent"]:
        raise ValueError("Nested delegation is disabled")
    if agent_id not in state["registry"]:
        raise ValueError("agent_id is not in the current permitted registry; use the exact Workspace Model ID")
    selected_handoff_step(state, agent_id)
    await adapter.model(request, agent_id, user)
    await check_routing_skill(adapter, request, user, state["router_id"], state["registry"][agent_id])
    if len(state.get("stages", ())) >= state.get("max_handoffs_per_turn", 1):
        raise ValueError("Handoff limit reached for this turn")
    return reserve_transition(state, "lite_delegate", call_id, arguments or {"agent_id": agent_id})


def reserve_transition(state, name, call_id, arguments):
    existing = state.get("transition")
    if existing:
        if (existing["name"], existing["call_id"], existing["arguments"], existing["generation"]) == (
                name, call_id, arguments, state["generation"]):
            return json.dumps(existing["receipt"], ensure_ascii=False)
        raise ValueError("Competing handoff transition")
    stage = len(state.get("stages", [])) + int(name == "lite_delegate")
    receipt = {"__lite_delegate__": "v3", "request_id": state["request_id"], "stage": stage,
               "agent_id": arguments.get("agent_id", state["active_agent"]), "nonce": uuid4().hex}
    state["transition"] = {"name": name, "call_id": call_id, "arguments": arguments,
                           "generation": state["generation"], "receipt": receipt}
    return json.dumps(receipt, ensure_ascii=False)


def attachment_ids(files):
    return [item["id"] for item in files or () if isinstance(item, dict)
            and item.get("type", "file") == "file" and isinstance(item.get("id"), str)]


def result_attachment_ids(result):
    if isinstance(result, str):
        result = object_value(result)
    if isinstance(result, list):
        return attachment_ids(result)
    if isinstance(result, dict):
        direct = attachment_ids([result]) if result.get("type") == "file" else []
        return direct + attachment_ids(result.get("files"))
    return []


def confirmed_transition(state, messages):
    pending = state.get("transition")
    if not pending:
        return None
    current = messages[state["user_boundary"] + 1:]
    matches = []
    for i, n, r in completed_pairs(current):
        call = current[i]["tool_calls"][n]
        fn = call.get("function") or {}
        args = object_value(fn.get("arguments"))
        args = {k: v for k, v in args.items() if k not in {"__approval__", "__labels__"}}
        if (call.get("id") == pending["call_id"] and fn.get("name") == pending["name"]
                and args == pending["arguments"]
                and matching_receipt(current[r].get("content"), pending["receipt"], pending["call_id"])):
            matches.append(r)
    if len(matches) != 1:
        raise ValueError("Incomplete or contradictory stage transition")
    current[matches[0]]["content"] = json.dumps(pending["receipt"], ensure_ascii=False)
    return pending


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

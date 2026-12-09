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
    if state.get("stopped"):
        raise ValueError("Ход остановлен.")
    agent = state.get("active_agent")
    if agent and name != "return_to_router":
        raise ValueError("Nested delegation is disabled")
    calls = [c for c in state.get("audit", []) if c.get("generation") == state.get("generation")]
    if not calls:
        raise ValueError("Cannot verify " + name + ": no Tool calls were observed in its actual generation")
    if len(calls) != 1:
        raise ValueError(name + " must be the only Tool call in its actual generation")
    executor = {"kind": "agent", "agent_id": agent} if agent else {"kind": "router"}
    if not calls[0].get("id") or calls[0].get("name") != name or calls[0].get("executor") != executor:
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
    stage_count = len(state.get("stages", []))
    async def lite_delegate(agent_id: str, mode=None, objective=None) -> str:
        actor = await adapter.user(user.id)
        current = require(request, metadata, actor.id)
        if current is not state or stage_count != len(state.get("stages", [])):
            raise ValueError("Stale delegate request context")
        target = agent_id if agent_id in state["registry"] else None
        try:
            arguments = {"agent_id": agent_id}
            if mode is not None:
                arguments["mode"] = mode
            if objective is not None:
                arguments["objective"] = objective
            call_id = control_generation(current, "lite_delegate", arguments)
            if mode not in (None, "final", "intermediate") or (
                    mode == "intermediate" and not (isinstance(objective, str) and objective.strip())):
                raise ValueError("An intermediate assignment requires a nonempty objective and valid mode")
            if state.get("max_handoffs_per_turn", 1) == 1 and len(arguments) != 1:
                raise ValueError("Sequential assignments are disabled")
            result = await delegate(adapter, request, actor, current, agent_id, call_id=call_id,
                                    arguments=arguments)
        except Exception:
            await record_routing_event(adapter, state, actor, "handoff", "rejected", target)
            raise
        await record_routing_event(adapter, state, actor, "handoff", "accepted", target)
        return result

    tool = {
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
    if state.get("max_handoffs_per_turn", 1) > 1:
        tool["spec"]["description"] = (
            "Call alone. Choose a final agent for a direct answer, or an intermediate agent "
            "with an objective. Wait for its result before choosing another agent.")
        tool["spec"]["parameters"]["properties"].update(
            mode={"type": "string", "enum": ["intermediate", "final"]},
            objective={"type": "string", "description": "Specific objective of this stage."})
    return tool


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


def return_tool(adapter, request, user, metadata, state, stage):
    async def return_to_router(result: str, file_ids=None):
        actor = await adapter.user(user.id)
        if (require(request, metadata, actor.id) is not state or not state.get("stages")
                or state["stages"][-1] is not stage or stage.get("returned")
                or state["active_agent"] != stage["agent_id"] or stage["mode"] != "intermediate"):
            raise ValueError("Stale intermediate stage")
        arguments = {"result": result}
        if file_ids is not None:
            arguments["file_ids"] = file_ids
        call_id = control_generation(state, "return_to_router", arguments)
        if not isinstance(result, str) or not result.strip():
            raise ValueError("A nonempty stage result is required")
        if file_ids is not None and (not isinstance(file_ids, list) or not all(isinstance(f, str) for f in file_ids)):
            raise ValueError("Invalid stage file IDs")
        for file_id in file_ids or []:
            known = set(state.get("input_file_ids", ()))
            for prior in state["stages"]:
                known.update(prior.get("file_ids", ()))
            if file_id not in known:
                raise ValueError("File is outside this stage")
            await adapter.file(file_id, actor)
        return reserve_transition(state, "return_to_router", call_id, arguments)
    return {"spec": {"name": "return_to_router", "description": "Call alone to return your completed stage result to Router.",
                     "parameters": {"type": "object", "additionalProperties": False, "required": ["result"],
                                    "properties": {"result": {"type": "string"},
                                                   "file_ids": {"type": "array", "items": {"type": "string"}}}}},
            "callable": return_to_router}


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
        args = {k: v for k, v in args.items() if k not in {"task", "__approval__", "__labels__"}}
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

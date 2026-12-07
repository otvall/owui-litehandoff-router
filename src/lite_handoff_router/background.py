"""Trusted binding between an OWUI sub-agent chat and a Lite assignment."""

from copy import deepcopy
import json
from uuid import uuid4

from .resources import check_routing_skill
from .runtime import begin


TICKET = "lite_background_ticket"
BINDING = "lite_background"
READY = "lite_background_ready"
CALLS = "lite_background_calls"
CHILDREN = "lite_background_children"
REJECTED = "lite_background_rejected"


def pending_assignments(request):
    state = request.app.state
    if not hasattr(state, "lite_background_assignments"):
        state.lite_background_assignments = {}
    return state.lite_background_assignments


async def dispatch(adapter, request, user, metadata, state, assignment, call_id):
    agent_id = assignment["agent_id"]
    agent = await adapter.model(request, agent_id, user)
    await check_routing_skill(adapter, request, user, state["router_id"], state["registry"][agent_id])
    model_id = state["router_id"]
    model = await adapter.model(request, model_id, user)
    if not await adapter.has_model_filter(request, model, state["preparation_filter_id"]):
        raise ValueError("Attach the active Router Preparation Filter to Router")
    ticket = uuid4().hex
    entry = {
        "user_id": user.id, "router_id": state["router_id"], "model_id": model_id, "agent_id": agent_id,
        "parent_chat_id": state["chat_id"], "parent_message_id": state["message_id"], "call_id": call_id,
        "registry_entry": deepcopy(state["registry"][agent_id]), "routing_skill_id": state["routing_skill_id"],
        "context_policy": deepcopy(state["context_policy"]),
    }
    pending = pending_assignments(request)
    pending[ticket] = entry
    params = metadata.get("params") or {}
    envelope = {
        "model_id": state["router_id"], "model": model, "session_id": metadata.get("session_id"),
        "files": assignment["files"],
        "chat_context": {TICKET: ticket, "params": {"tool_approval_mode": params.get("tool_approval_mode")}},
    }
    name = agent.get("name") or agent_id
    try:
        result = await adapter.dispatch_background(
            request, user, state, envelope, assignment["task"], assignment.get("context", ""),
            name + " · " + (assignment.get("title") or assignment["task"]),
            [file["id"] for file in assignment["files"]],
        )
    except BaseException:
        pending.pop(ticket, None)
        raise
    if isinstance(result, str) and result.startswith("Error:"):
        pending.pop(ticket, None)
    elif isinstance(result, str):
        receipt = json.loads(result)
        if receipt.get("status") == "dispatched":
            await adapter.record_background_child(state, user, call_id, receipt)
    return result


def native_child(meta):
    return meta.get("internal") is True and meta.get("type") == "subagent"


async def prepare_background_worker(adapter, request, body, metadata, user, model_id, child):
    chat_id = metadata.get("chat_id")
    if not child or child["user_id"] != user.id:
        raise ValueError("The background model requires an authorized Lite sub-agent chat")
    meta = child.get("meta") or {}
    entry = meta.get(BINDING)
    if entry is None:
        context = getattr(request.state, "chat_context", None) or {}
        ticket = context.get(TICKET)
        pending = pending_assignments(request)
        entry = pending.get(ticket) if isinstance(ticket, str) else None
        if not getattr(request.state, "internal", False) or not entry:
            raise ValueError("The background model requires an authorized Lite dispatch")
    if (not native_child(meta) or meta.get("mode") != "background" or not meta.get("delegation_id")
            or entry.get("user_id") != user.id or entry.get("model_id") != model_id
            or model_id not in (child.get("chat", {}).get("models") or [])
            or not entry.get("call_id") or not entry.get("agent_id") or not entry.get("router_id")
            or entry.get("parent_chat_id") != meta.get("parent_chat_id")
            or entry.get("parent_message_id") != meta.get("parent_message_id")):
        raise ValueError("Invalid Lite sub-agent binding")
    parent = await adapter.child(entry["parent_chat_id"], user)
    calls = (((parent or {}).get("meta") or {}).get(CALLS) or {}).get(entry["parent_message_id"], [])
    if (not parent or parent["user_id"] != user.id or not any(
            call["id"] == entry["call_id"] and call["name"] == "delegate_task"
            and (call.get("arguments") or {}).get("agent_id") == entry["agent_id"] for call in calls)):
        raise ValueError("Invalid Lite sub-agent parent assignment")
    first_request = BINDING not in meta
    if first_request:
        if pending.pop(ticket, None) is not entry:
            raise ValueError("Lite sub-agent dispatch is already claimed")
        reply_id = child.get("chat", {}).get("history", {}).get("currentId")
        if not reply_id or reply_id != metadata.get("message_id"):
            raise ValueError("The Lite dispatch does not match the initial assistant reply")
        entry = {**entry, "chat_id": chat_id, "delegation_id": meta["delegation_id"], "reply_id": reply_id}
    elif entry.get("chat_id") != chat_id or entry.get("delegation_id") != meta["delegation_id"]:
        raise ValueError("The Lite dispatch is bound to another chat")
    await adapter.model(request, model_id, user)
    await adapter.model(request, entry["agent_id"], user)
    await check_routing_skill(adapter, request, user, entry["router_id"], entry["registry_entry"])
    if first_request:
        await adapter.bind_background_child(chat_id, user, entry)
    (metadata.get("chat_context") or {}).pop(TICKET, None)
    body.pop("machine_id", None)
    body.pop("terminal_id", None)
    state = begin(request, body, metadata, user.id, {entry["agent_id"]: entry["registry_entry"]}, [], [], [],
                  max_parallel_tasks=0, context_policy=entry["context_policy"], routing_skill_id=entry["routing_skill_id"])
    state.update(worker=True, active_agent=entry["agent_id"], phase="agent",
                 router_id=entry["router_id"], background_worker_model_id=model_id,
                 background_reply_id=entry.get("reply_id"))
    return state


def saved_result_text(reply):
    text = reply.get("content") or ""
    if isinstance(text, list):
        text = "".join(part.get("text", "") for part in text if part.get("type") == "text")
    return text or "".join(
        part.get("text", "") for item in reply.get("output") or [] if item.get("type") == "message"
        for part in item.get("content") or [] if part.get("type") == "output_text"
    )


def child_outcome(reply, evidence):
    error = reply.get("error")
    if isinstance(error, dict):
        error = error.get("content") or error.get("detail") or error.get("message") or "The agent failed."
        error = str(error)
    if error:
        return ("cancelled" if error == "Sub-agent cancelled." else "failed"), error
    output = reply.get("output") or []
    if reply.get("done") is not True:
        waiting = any(item.get("status") in {"pending", "requires_approval"} for item in output)
        return ("waiting" if waiting else "running"), None
    if evidence:
        return evidence.get("status", "completed"), evidence.get("error")
    return "failed", "The original reply ended without a verified completed response."


async def background_results(adapter, user, binding, calls, children):
    parent_id, reply_id = binding["parent_chat_id"], binding["parent_message_id"]
    parent_reply = await adapter.child_message(parent_id, reply_id, user) or {}
    output = parent_reply.get("output") or []
    decisions = {item.get("call_id"): item for item in output if item.get("type") == "function_call"}
    receipts = {item.get("call_id"): item for item in output if item.get("type") == "function_call_output"}
    results = []
    for call in calls:
        call_id = call["id"]
        assignment = call.get("arguments") or {}
        result = {"call_id": call_id, "agent_id": assignment.get("agent_id"), "task": assignment.get("task"),
                  "status": "waiting", "result": "", "files": []}
        results.append(result)
        decision = decisions.get(call_id, {}).get("status")
        if decision in {"rejected", "failed", "incomplete"}:
            error = next((part["text"] for part in receipts.get(call_id, {}).get("output", [])
                          if part.get("text")), None)
            result.update(status="cancelled" if decision == "incomplete" else decision,
                          error=error or "The assignment did not dispatch.")
            continue
        link = children.get(call_id) or {}
        child_id = link.get("chat_id")
        child = await adapter.child(child_id, user) if child_id else None
        if not child or child.get("user_id") != user.id:
            continue
        meta = child.get("meta") or {}
        entry = meta.get(BINDING) or {}
        if (not native_child(meta) or meta.get("parent_chat_id") != parent_id
                or meta.get("parent_message_id") != reply_id or meta.get("delegation_id") != link.get("delegation_id")):
            continue
        result["chat_url"] = "/c/" + child_id
        if (any(entry.get(key) != binding.get(key) for key in ("user_id", "parent_chat_id", "parent_message_id", "router_id"))
                or entry.get("call_id") != call_id or entry.get("agent_id") != assignment.get("agent_id")
                or entry.get("chat_id") != child_id or entry.get("delegation_id") != link.get("delegation_id")
                or not entry.get("reply_id")):
            result.update(status="failed", error="The child chat has no verified assignment binding.")
            continue
        reply = await adapter.child_message(child_id, entry["reply_id"], user)
        if not reply:
            result.update(status="failed", error="The original child reply is unavailable.")
            continue
        status, error = child_outcome(reply, entry.get("outcome"))
        result.update(status=status, result=saved_result_text(reply), files=deepcopy(reply.get("files") or []))
        if error:
            result["error"] = error
    return results

"""Trusted binding between an OWUI sub-agent chat and a Lite assignment."""

from copy import deepcopy
from uuid import uuid4

from .registry import pipe_dispatcher
from .resources import check_routing_skill
from .runtime import begin


TICKET = "lite_background_ticket"
BINDING = "lite_background"
READY = "lite_background_ready"


def pending_assignments(request):
    state = request.app.state
    if not hasattr(state, "lite_background_assignments"):
        state.lite_background_assignments = {}
    return state.lite_background_assignments


async def service_model(adapter, request, user, router_id, model_id, filter_id):
    models = request.app.state.MODELS
    model = await adapter.model(request, model_id, user)
    info = model["info"]
    if (model_id == router_id or not info.get("base_model_id")
            or not model.get("pipe") or pipe_dispatcher(model, models) != pipe_dispatcher(models[router_id], models)):
        raise ValueError("The background model must be a separate Workspace Model on the Lite Pipe")
    if not await adapter.has_model_filter(request, model, filter_id):
        raise ValueError("Attach the active Router Preparation Filter to the background model")
    return model


async def dispatch(adapter, request, user, metadata, state, assignment, call_id):
    agent_id = assignment["agent_id"]
    agent = await adapter.model(request, agent_id, user)
    await check_routing_skill(adapter, request, user, state["router_id"], state["registry"][agent_id])
    model_id = state["background_model_id"]
    await service_model(adapter, request, user, state["router_id"], model_id, state["preparation_filter_id"])
    ticket = uuid4().hex
    entry = {
        "user_id": user.id, "router_id": state["router_id"], "model_id": model_id, "agent_id": agent_id,
        "parent_chat_id": state["chat_id"], "parent_message_id": state["message_id"], "call_id": call_id,
        "registry_entry": deepcopy(state["registry"][agent_id]), "routing_skill_id": state["routing_skill_id"],
        "context_policy": deepcopy(state["context_policy"]),
        "call_ids": state["parallel"]["background_call_ids"], "task": assignment["task"],
    }
    pending = pending_assignments(request)
    pending[ticket] = entry
    model = deepcopy(metadata["model"])
    model.setdefault("info", {}).setdefault("meta", {})["subagents"] = {"model_ids": [model_id]}
    params = metadata.get("params") or {}
    envelope = {
        "model_id": state["router_id"], "model": model, "session_id": metadata.get("session_id"),
        "files": assignment["files"],
        "chat_context": {TICKET: ticket, "params": {"tool_approval_mode": params.get("tool_approval_mode")}},
    }
    name = agent.get("name") or agent_id
    try:
        result = await adapter.dispatch_background(
            request, user, state, model_id, envelope, assignment["task"], assignment.get("context", ""),
            name + " · " + (assignment.get("title") or assignment["task"]),
            [file["id"] for file in assignment["files"]],
        )
    except BaseException:
        pending.pop(ticket, None)
        raise
    if isinstance(result, str) and result.startswith("Error:"):
        pending.pop(ticket, None)
    return result


async def prepare_background_worker(adapter, request, body, metadata, user, model_id):
    chat_id = metadata.get("chat_id")
    child = await adapter.child(chat_id, user) if chat_id else None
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
    if (meta.get("internal") is not True or meta.get("type") != "subagent"
            or meta.get("mode") != "background" or not meta.get("delegation_id")
            or entry["user_id"] != user.id or entry["model_id"] != model_id
            or entry["parent_chat_id"] != meta.get("parent_chat_id")
            or entry["parent_message_id"] != meta.get("parent_message_id")):
        raise ValueError("Invalid Lite sub-agent binding")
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


async def background_results(adapter, user, binding):
    ordered = binding.get("call_ids") or []
    results = {}
    for child_id in await adapter.children(binding["parent_chat_id"], user):
        child = await adapter.child(child_id, user)
        entry = ((child or {}).get("meta") or {}).get(BINDING) or {}
        if any(entry.get(key) != binding.get(key) for key in (
                "user_id", "parent_message_id", "parent_chat_id", "router_id", "model_id", "call_ids")):
            continue
        call_id = entry.get("call_id")
        if call_id not in ordered:
            continue
        if call_id in results or not entry.get("outcome"):
            return None
        results[call_id] = {
            "status": "completed", "agent_id": entry["agent_id"], "task": entry["task"],
            "result": entry["outcome"]["text"], "files": entry["outcome"]["files"],
            "chat_url": "/c/" + child_id,
        }
    return [results[call_id] for call_id in ordered] if ordered and len(results) == len(ordered) else None

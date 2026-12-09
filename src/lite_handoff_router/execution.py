"""Prepare and publish the same effective executor for inference and approved tools."""

from .capabilities import close_mcp_sessions
from .completion_context import CompletionContext
from .context_policy import summary_model_id
from .model_execution import prepare_model
from .native_context import capture_native_context
from .routing_trace import record_routing_event
from .runtime import metadata_draft, publish


async def prepare_execution(adapter, request, body, user, metadata, state, events, target, *, final_instruction=None):
    existing = set(request.scope.get("lite_handoff_mcp", {}))
    try:
        if state.get("native_context") is None:
            converted = (adapter.native_context_messages(request, metadata, state)
                         if request.scope["lite_handoff_metadata"].get("initial_output") else [])
            if not converted and (state.get("verified_approval") or getattr(
                    getattr(request, "state", None), "tool_approval_resume", None)):
                converted = await adapter.native_resume_context(request, metadata, state, user)
                state["source"].extend(converted)
            capture_native_context(request, metadata, state, converted)
        if target and summary_model_id(state) and state.get("historical_handoff_statuses") is None:
            state["historical_handoff_statuses"] = await adapter.historical_handoff_statuses(request, metadata, state, user)
        draft, tools = await prepare_model(adapter, request, body, user, metadata_draft(metadata), state,
                                           state["router_llm"], events, target=target)
        if final_instruction is not None:
            if target and state.get("stages") and state["stages"][-1]["mode"] == "intermediate":
                raise ValueError("Лимит итераций OWUI исчерпан до возврата промежуточного результата.")
            draft["tool_choice"] = "none"
            draft["messages"].append(final_instruction)
        completion = CompletionContext(adapter, request, user, state, draft, target, emitter=events["__event_emitter__"])
        await completion.prepare()
        for name, tool_id in (state.get("approved_tools") or {}).items():
            if name not in tools or tools[name].get("tool_id") != tool_id:
                raise ValueError("Approved Tool is no longer available: " + name)
        publish(request, metadata, draft["metadata"], tools)
        return completion
    except BaseException:
        sessions = request.scope.get("lite_handoff_mcp", {})
        await close_mcp_sessions(sessions.pop(key) for key in list(sessions) if key not in existing)
        await record_routing_event(adapter, state, user, "prepare_execution", "failed", target)
        raise

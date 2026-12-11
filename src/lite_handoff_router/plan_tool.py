"""Publish the Router's current plan using Open WebUI's saved-chat checklist."""
import json

from .handoff_plan import replace_handoff_plan
from .protocol import control_generation
from .routing_trace import record_routing_event


def handoff_plan_tool(native, adapter, request, state, user):
    properties = {
        "id": {"type": "string"}, "agent_id": {"type": "string", "enum": list(state["registry"])},
        "action": {"type": "string"}, "expected_result": {"type": "string"},
        "condition": {"type": "string"}, "depends_on": {"type": "array", "items": {"type": "string"}},
        "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "cancelled"]},
        "note": {"type": "string"},
    }
    spec = {"name": "write_todos", "description": (
        "Write the complete visible handoff checklist before a complex assignment and after each result. "
        "Set next_step to a ready step id. Omit next_step when no assignment remains. Only mark completed with actual evidence."
    ), "parameters": {"type": "object", "properties": {
        "steps": {"type": "array", "items": {"type": "object", "properties": properties,
                  "required": ["id", "agent_id", "action", "expected_result", "status"], "additionalProperties": False}},
        "next_step": {"type": "string", "description": "A ready step id. Omit when done."}}, "required": ["steps"], "additionalProperties": False}}

    omitted = object()

    async def write_todos(steps, next_step=omitted):
        arguments = {"steps": steps}
        if next_step is not omitted:
            arguments["next_step"] = next_step
        call_id = control_generation(state, "write_todos", arguments)
        if (state.get("routing_trace") or {}).get("revision"):
            await adapter.check_resumed_turn(state)
        if state.get("published_plan_call") == (state["generation"], call_id):
            return "Plan recorded."
        plan = replace_handoff_plan(state, steps, None if next_step is omitted else next_step)
        if state["stages"] and state["stages"][-1].get("result"):
            state["stages"][-1]["plan_reviewed"] = True
        await record_routing_event(adapter, state, user, "plan", "updated")
        prefix = "lite-" + state["request_id"] + "/"
        rows = []
        for step in plan["steps"]:
            agent = state["registry"][step["agent_id"]].get("agent_name") or step["agent_id"]
            content = f"{agent} — {step['action']}. {step['expected_result']}"
            for field in ("condition", "note"):
                if step.get(field):
                    content += " · " + step[field]
            rows.append({"id": prefix + step["id"], "content": content, "status": step["status"]})
        chat_id = state["chat_id"]
        try:
            async with adapter.plan_publication_lock(request, chat_id):
                existing = await adapter.chat_todos(chat_id, user)
                if (state.get("routing_trace") or {}).get("revision"):
                    await adapter.check_resumed_turn(state)
                if state.get("stopped") or state.get("handoff_plan") is not plan:
                    raise ValueError("Stale checklist update")
                foreign = [row for row in existing if not row["id"].startswith(prefix)]
                result = json.loads(await native["callable"](todos=foreign + rows))
                if "error" in result:
                    raise ValueError("Checklist unavailable")
        except Exception:
            if state.get("stopped"):
                raise
            return "Plan recorded. The checklist could not be displayed. Continue the assignment."
        state["published_plan_call"] = (state["generation"], call_id)
        return "Plan recorded."

    return {"spec": spec, "callable": write_todos}

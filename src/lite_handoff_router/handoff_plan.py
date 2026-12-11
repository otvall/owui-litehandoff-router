"""Validated, attempt-local plan for sequential specialist assignments."""
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter


def replace_handoff_plan(state, steps, next_step):
    if state.get("active_agent") or state.get("stopped") or state.get("phase") == "finished":
        raise ValueError("Only the active Router can revise this plan")
    if not isinstance(steps, list) or not steps:
        raise ValueError("A handoff plan needs steps")
    by_id = {}
    for step in steps:
        if not isinstance(step, dict) or not all(isinstance(step.get(key), str) and step[key].strip()
                                                 for key in ("id", "agent_id", "action", "expected_result")):
            raise ValueError("Each step needs an id, agent, action and expected result")
        key = step["id"]
        if key in by_id or step["agent_id"] not in state["registry"]:
            raise ValueError("Duplicate step or unavailable specialist")
        if step.get("status", "pending") not in ("pending", "in_progress", "completed", "cancelled"):
            raise ValueError("Invalid plan step status")
        if any(not isinstance(step.get(field, ""), str) for field in ("condition", "note")):
            raise ValueError("Conditions and notes must be text")
        status = step.get("status", "pending")
        note = step.get("note", "").strip()
        if status == "cancelled" and not note:
            raise ValueError("Explain why the step is no longer required")
        if status == "completed" and not any(
            stage.get("plan_step_id") == key and stage.get("result") for stage in state["stages"]
        ) and not note:
            raise ValueError("Identify the existing result that fulfilled this step")
        deps = step.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
            raise ValueError("Step dependencies must be a list of ids")
        by_id[key] = step
    graph = {key: step.get("depends_on", []) for key, step in by_id.items()}
    if any(dep not in by_id for deps in graph.values() for dep in deps):
        raise ValueError("Unknown prerequisite")
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError("Cyclic plan dependencies") from error
    # Some providers serialize a terminal JSON null as the string "null".
    if next_step == "null" and next_step not in by_id and all(
        step.get("status") in ("completed", "cancelled") for step in steps
    ):
        next_step = None
    if next_step is not None and next_step not in by_id:
        raise ValueError("Unknown next step")
    if next_step is not None:
        if by_id[next_step].get("status") in ("completed", "cancelled"):
            raise ValueError("The selected step is already closed")
        if any(by_id[key].get("status") != "completed" for key in graph[next_step]):
            raise ValueError("The selected step has an open prerequisite")
    plan = {"steps": deepcopy(steps), "next_step": next_step}
    previous = state.get("handoff_plan")
    if previous:
        if any(step["id"] not in by_id for step in previous["steps"]):
            raise ValueError("Retain previous steps and explain any cancellation")
        for stage in state["stages"]:
            key = stage.get("plan_step_id")
            if key and (key not in by_id or by_id[key]["agent_id"] != stage["agent_id"]):
                raise ValueError("A dispatched step must retain its identity")
    if plan != previous:
        state["handoff_plan"] = plan
    return state["handoff_plan"]


def selected_handoff_step(state, agent_id):
    plan = state.get("handoff_plan")
    if not plan:
        return None
    for step in plan["steps"]:
        if step["id"] == plan["next_step"] and step["agent_id"] == agent_id:
            if any(stage.get("plan_step_id") == step["id"] for stage in state["stages"]):
                raise ValueError("This plan step already has an assignment")
            return step["id"]
    raise ValueError("The assignment must match the selected plan step")

"""Persist signed routing evidence alongside the assistant message."""

from copy import deepcopy
import hashlib
import hmac
import json

ROUTING_TRACE = "lite_routing_trace"


def routing_trace_signature(trace, chat_id, message_id, secret):
    value = json.dumps([ROUTING_TRACE, chat_id, message_id, trace], sort_keys=True, separators=(",", ":"))
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def trusted_routing_trace(message, chat_id, message_id, secret):
    meta = message.get("meta")
    record = meta.get(ROUTING_TRACE) if isinstance(meta, dict) else None
    if isinstance(record, dict) and isinstance(record.get("trace"), dict) and isinstance(record.get("signature"), str):
        if record["trace"].get("version") != 3:
            return None
        signature = routing_trace_signature(record["trace"], chat_id, message_id, secret)
        if hmac.compare_digest(signature, record["signature"]):
            return record["trace"]
    return None


def argument_digest(arguments):
    encoded = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def checkpoint_calls(state, llm_id, tools):
    observed = [c for c in state["audit"] if c["generation"] == state["generation"]]
    return {"user_id": state["user_id"], "user_message_id": state.get("user_message_id"),
            "agent_id": state["active_agent"], "generation": state["generation"],
            "router_llm": llm_id, "chat_machine": state.get("chat_terminal_id"),
            "chat_skills": state.get("chat_skill_ids", []),
            "prior_audit": [c for c in state["audit"] if c["generation"] < state["generation"]],
            "calls": [{"id": c["id"], "name": c["name"], "digest": argument_digest(c["arguments"]),
                       "tool_id": (tools.get(c["name"]) or {}).get("tool_id")} for c in observed]}


async def record_routing_event(adapter, state, user, stage=None, status=None, agent_id=None):
    trace = state.get("routing_trace")
    if trace is None:
        return
    if state.get("handoff_plan") is not None:
        trace["handoff_plan"] = deepcopy(state["handoff_plan"])
    if stage:
        trace.update(call_ids=state.get("stage_call_ids", {}), stages=state["stages"],
                     limit=state["max_handoffs_per_turn"], input_file_ids=state.get("input_file_ids", []),
                     active_agent=state["active_agent"])
        if len(trace["events"]) < 256:
            trace["events"].append({"stage": stage, "status": status, "agent_id": agent_id,
                                    "generation": state["generation"], "assignment": len(state["stages"])})
        else:
            trace["events_truncated"] = True
    if state.get("chat_id") and state.get("message_id"):
        await adapter.save_routing_trace(state, user)

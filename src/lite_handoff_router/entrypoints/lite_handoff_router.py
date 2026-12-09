"""Public pipe; continuations remain in OWUI's native tool loop."""

import asyncio

from pydantic import BaseModel, Field

from ..execution import prepare_execution
from ..owui_adapter import OWUIAdapter
from ..protocol import confirmed_transition
from ..runtime import require
from ..history import refresh_source
from ..routing_trace import record_routing_event


class Pipe:
    class Valves(BaseModel):
        orchestrator_model_id: str = Field(default="", description="Real Router LLM ID")

    def __init__(self):
        self.valves = self.Valves()

    async def pipe(self, body: dict, __request__, __user__: dict, __metadata__: dict,
                   __event_emitter__=None, __event_call__=None, __oauth_token__=None):
        adapter = OWUIAdapter()
        user = await adapter.user(__user__["id"])
        state = require(__request__, __metadata__, user.id)
        state["router_llm"] = self.valves.orchestrator_model_id
        messages = body.get("messages", [])
        final_instruction = None
        if body.get("tool_choice") == "none" and messages and state.get("generation"):
            from open_webui.utils.tool_calling import FINAL_ANSWER_PROMPT
            if messages[-1] == {"role": "user", "content": FINAL_ANSWER_PROMPT}:
                final_instruction = messages[-1]
        refresh_source(state, messages, final_answer=final_instruction is not None)
        target = state["active_agent"]
        transition = confirmed_transition(state, state["source"])
        stages = state.get("stages", [])
        if transition:
            args = transition["arguments"]
            if transition["name"] == "lite_delegate":
                target = args["agent_id"]
                state["stages"] = [*stages, {"agent_id": target, "stage": len(stages) + 1,
                    "mode": args.get("mode", "final"), "objective": args.get("objective"),
                    "assignment": transition, "file_ids": []}]
            else:
                target = None
                state["stages"] = [*stages[:-1], {**stages[-1], "returned": transition}]
        events = {"__event_emitter__": __event_emitter__, "__event_call__": __event_call__,
                  "__oauth_token__": __oauth_token__}
        try:
            completion = await prepare_execution(adapter, __request__, body, user, __metadata__, state,
                                                 events, target, final_instruction=final_instruction)
        except BaseException:
            if transition:
                state["stages"] = stages
                state.pop("transition", None)
            raise
        if transition:
            state.pop("transition")
            state["active_agent"] = target
            state["phase"] = "agent" if target else "router"
            if state.get("routing_trace") is not None:
                state["routing_trace"]["stages"] = state["stages"]
            await record_routing_event(adapter, state, user, transition["name"], "committed", target)
            if __event_emitter__:
                label = ("Передача: " + state["registry"][target].get("agent_name", target)
                         if target else "Результат этапа возвращён Router")
                await __event_emitter__({"type": "status", "data": {"action": "handoff", "description": label, "done": True}})
        try:
            return await completion.complete()
        except asyncio.CancelledError:
            state["stopped"] = True
            if state.get("routing_trace") is not None:
                state["routing_trace"]["stopped"] = True
                state["routing_trace"].pop("approval", None)
                await record_routing_event(adapter, state, user, "execution", "cancelled", target)
            raise
        except BaseException:
            await record_routing_event(adapter, state, user, "execution", "failed", target)
            raise

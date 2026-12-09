"""Public pipe; continuations remain in OWUI's native tool loop."""

from pydantic import BaseModel, Field

from ..execution import prepare_execution
from ..owui_adapter import OWUIAdapter
from ..protocol import confirmed_target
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
        target = confirmed_target(state, state["source"])
        events = {"__event_emitter__": __event_emitter__, "__event_call__": __event_call__,
                  "__oauth_token__": __oauth_token__}
        completion = await prepare_execution(adapter, __request__, body, user, __metadata__, state,
                                             events, target, final_instruction=final_instruction)
        if target:
            was_active = state["active_agent"]
            state["active_agent"] = target
            state["phase"] = "agent"
            if not was_active and __event_emitter__:
                await __event_emitter__({"type": "status", "data": {
                    "action": "handoff", "description": "Передача: " + state["registry"][target].get("agent_name", target),
                    "done": True,
                }})
        try:
            return await completion.complete()
        except BaseException:
            await record_routing_event(adapter, state, user, "execution", "failed", target)
            raise

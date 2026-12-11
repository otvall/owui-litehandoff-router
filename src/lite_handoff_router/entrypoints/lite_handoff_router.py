"""Public pipe; continuations remain in OWUI's native tool loop."""

import asyncio

from pydantic import BaseModel, Field

from ..handoff_plan import selected_handoff_step
from ..execution import prepare_execution
from ..owui_adapter import OWUIAdapter
from ..protocol import confirmed_transition
from ..stage_response import published_stage_result, stage_stream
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
        if state.get("phase") == "finished" or state.get("stopped"):
            raise ValueError("Этот запрос уже завершён.")
        if state.get("phase") == "preparing":
            raise ValueError("Передача уже выполняется.")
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
            plan_step = selected_handoff_step(state, args["agent_id"])
            state["phase"] = "preparing"
            target = args["agent_id"]
            state["stages"] = [*stages, {"agent_id": target, "stage": len(stages) + 1,
                "objective": args.get("objective"), "assignment": transition, "file_ids": [],
                **({"plan_step_id": plan_step} if plan_step else {})}]
        events = {"__event_emitter__": __event_emitter__, "__event_call__": __event_call__,
                  "__oauth_token__": __oauth_token__}
        try:
            completion = await prepare_execution(adapter, __request__, body, user, __metadata__, state,
                                                 events, target, final_instruction=final_instruction)
        except BaseException:
            if transition:
                state["phase"] = "router"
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
            response = await completion.complete()
            if not body.get("stream") or not state.get("stages"):
                return response

            stage = state["stages"][-1]

            async def close(decision):
                if state["stages"][-1] is not stage or state.get("stopped") or stage.get("decision"):
                    raise ValueError("Этот запрос уже завершён.")
                stage["decision"] = decision
                state["phase"] = "finished"
                await record_routing_event(adapter, state, user, "decision", decision["decision"])

            async def review():
                if state["active_agent"] != target or state.get("stopped") or stage.get("result") or state["stages"][-1] is not stage:
                    raise ValueError("Этот этап уже закрыт.")
                inputs = list(state.get("input_file_ids", ()))
                for earlier in state["stages"][:-1]:
                    inputs.extend(earlier.get("result", {}).get("file_ids", ()))
                state["active_agent"] = None
                artifacts = await adapter.stage_artifacts(__request__, state, __metadata__, stage)
                result = published_stage_result(stage, inputs, artifacts)
                for file_id in result["file_ids"]:
                    await adapter.file(file_id, user)
                stage["result"] = result
                stage.pop("public_text", None)
                stage.pop("public_artifacts", None)
                state["review_tools_disabled"] = body.get("tool_choice") == "none"
                state["phase"] = "router"
                await record_routing_event(adapter, state, user, "stage", "completed", target)
                router = await prepare_execution(adapter, __request__, body, user, __metadata__, state,
                                                 events, None, final_instruction=final_instruction)
                return stage_stream(await router.complete(), state, review=None, private=True, on_decision=close)

            async def abort(status):
                if state.get("phase") == "finished" or state.get("stopped"):
                    return
                state["stopped"] = True
                if state.get("routing_trace") is not None:
                    state["routing_trace"]["stopped"] = True
                    state["routing_trace"].pop("approval", None)
                await record_routing_event(adapter, state, user, "execution", status, state["active_agent"])

            return stage_stream(response, state, review=review, private=target is None,
                                on_decision=close, on_abort=abort)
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

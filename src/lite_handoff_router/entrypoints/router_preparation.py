"""Mandatory request preparation for the public Router Workspace Model."""

from pydantic import ConfigDict, Field, field_validator

from ..owui_adapter import OWUIAdapter
from ..registry import discover, ids
from ..runtime import SCOPE_KEY, begin, metadata_draft, publish
from ..parallel import background_tool
from ..background import BINDING, native_child, prepare_background_worker
from ..model_execution import prepare_model
from ..context_policy import ContextPolicy
from ..routing_trace import record_routing_event

AGENTS: dict[str, str] = {}


class Filter:
    class Valves(ContextPolicy):
        # OWUI posts text inputs; use Pydantic's standard numeric conversion
        # here. The runtime policy validates the converted value strictly.
        model_config = ConfigDict(strict=False)

        priority: int = 0
        base_tool_ids: list[str] = Field(default_factory=list)
        base_skill_ids: list[str] = Field(default_factory=list)
        routing_skill_id: str = Field(default="", description="Workspace Skill containing agents.json and profiles/.")
        background_model_id: str = Field(default="", description="Legacy background Workspace Model ID, if retained.")
        max_parallel_tasks: int = Field(default=4, ge=0,
                                        description="Maximum parallel tasks; 0 disables delegate_task and keeps ordinary handoff.")

        @field_validator(
            "priority", "max_parallel_tasks",
            "tool_result_history_limit", "shared_summary_trigger_percent",
            "shared_summary_context_percent", "context_window_tokens",
            mode="before")
        @classmethod
        def reject_boolean_number(cls, value):
            if isinstance(value, bool):
                raise ValueError("Boolean is not a numeric setting")
            return value

    def __init__(self):
        self.valves = self.Valves()

    async def inspect_routing_catalog(self, request, user, router_id, valves):
        source = {}
        registry, diagnostics = await discover(
            OWUIAdapter(), request, user, AGENTS, router_id,
            routing_skill_id=valves.routing_skill_id.strip().lower(), source=source)
        return registry, diagnostics, source

    async def inlet(self, body: dict, __request__, __user__: dict, __metadata__: dict = None, __id__: str = ""):
        if __request__.scope.get("lite_handoff_preparing"):
            return body
        adapter = OWUIAdapter()
        user = await adapter.user(__user__["id"])
        metadata = __metadata__ if __metadata__ is not None else body.setdefault("metadata", {})
        service_id = self.valves.background_model_id.strip()
        chat_id = metadata.get("chat_id")
        child = await adapter.child(chat_id, user) if chat_id else None
        chat_meta = (child or {}).get("meta") or {}
        if native_child(chat_meta) or BINDING in chat_meta or body["model"] == service_id:
            await prepare_background_worker(adapter, __request__, body, metadata, user, body["model"], child)
            return body
        registry, diagnostics, source = await self.inspect_routing_catalog(
            __request__, user, body["model"], self.valves)
        chat_skill_ids = await adapter.chat_skill_ids(body)
        state = begin(__request__, body, metadata, user.id, registry, diagnostics,
              ids(self.valves.base_tool_ids), ids(self.valves.base_skill_ids),
              max_parallel_tasks=self.valves.max_parallel_tasks,
              context_policy=self.valves.model_dump(include=set(ContextPolicy.model_fields)),
              chat_skill_ids=chat_skill_ids, routing_skill_id=source.get("skill_id") or "")
        if __id__:
            state["preparation_filter_id"] = __id__
            message = metadata.get("user_message") or {}
            incoming = message.get("meta") or {}
            native_report = __request__.scope.get("path") == "/api/v1/subagents/internal" and native_child(incoming)
            replay = metadata.get("regeneration_message_id")
            if native_report or replay:
                report = await adapter.background_report(user, state, message, incoming, replay=None if native_report else replay)
            else:
                report = None
            if native_report or report:
                # A native report alone does not attest the original group's outcome.
                state["parallel"].update(status="awaiting_verified_results", max_tasks=0)
                if report:
                    reply_id, original, results, ready, rejected = report
                    successful = all(result["status"] == "completed" for result in results)
                    status = "completed" if successful else "partial"
                    if ready.get("accepted") or ready.get("consumed"):
                        status = "delivered"
                    state["parallel"].update(status=status, results=results, source_reply_id=reply_id,
                                             rejected_followup=bool(rejected))
                    state["background_question"] = original
        state["routing_only_skill_ids"] = ([source["skill_id"]] if source.get("skill_id")
                                           else [sid.lower() for sid in AGENTS.values()])
        state["routing_trace"] = {
            "router_id": body["model"], "request_id": state["request_id"], "source": source,
            "candidates": [{key: entry[key] for key in ("agent_id", "skill_id", "path", "skill_version_id")
                            if key in entry} for entry in registry.values()],
            "events": [],
        }
        await record_routing_event(adapter, state, user)
        return body

    async def request(self, body: dict, __request__, __user__: dict, __metadata__: dict,
                      __event_emitter__=None, __event_call__=None, __oauth_token__=None):
        state = __request__.scope.get(SCOPE_KEY) or {}
        if state and not state.get("worker") and __metadata__.get("tool_approval_resume") == "tools":
            adapter = OWUIAdapter()
            user = await adapter.user(__user__["id"])
            approval = await adapter.background_approval_calls(state, user)
            if approval:
                if not state.get("preparation_filter_id") or not state["parallel"]["max_tasks"]:
                    raise ValueError("Background delegation is disabled")
                call_id, calls = approval
                state["audit"].extend(calls)
                __metadata__.setdefault("tools", {})["delegate_task"] = background_tool(
                    adapter, __request__, user, __metadata__, state, approved_call_id=call_id)
        if (not state.get("background_worker_model_id") or state.get("background_registry_prepared")
                or __metadata__.get("tool_approval_resume") != "tools"):
            return body
        adapter = OWUIAdapter()
        user = await adapter.user(__user__["id"])
        draft, tools = await prepare_model(
            adapter, __request__, body, user, metadata_draft(__metadata__), state, "",
            {"__event_emitter__": __event_emitter__, "__event_call__": __event_call__,
             "__oauth_token__": __oauth_token__}, target=state["active_agent"], approval_registry=True,
        )
        publish(__request__, __metadata__, draft["metadata"], tools)
        state["background_registry_prepared"] = True
        return body

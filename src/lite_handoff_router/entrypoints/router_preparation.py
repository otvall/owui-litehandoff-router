"""Mandatory request preparation for the public Router Workspace Model."""

from pydantic import ConfigDict, Field, field_validator

from ..protocol import attachment_ids
from ..owui_adapter import OWUIAdapter
from ..registry import discover, ids
from ..runtime import begin, require
from ..execution import prepare_execution
from ..context_policy import ContextPolicy
from ..routing_trace import record_routing_event

AGENTS: dict[str, str] = {}


class Filter:
    class Valves(ContextPolicy):
        # OWUI posts text inputs; use Pydantic's standard numeric conversion
        # here. The runtime policy validates the converted value strictly.
        model_config = ConfigDict(strict=False)

        priority: int = 0
        max_handoffs_per_turn: int = Field(default=1, ge=1, description="Maximum accepted agent assignments per user turn")
        base_tool_ids: list[str] = Field(default_factory=list)
        base_skill_ids: list[str] = Field(default_factory=list)
        routing_skill_id: str = Field(default="", description="Workspace Skill containing agents.json and profiles/.")
        @field_validator(
            "priority", "max_handoffs_per_turn",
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

    async def inlet(self, body: dict, __request__, __user__: dict, __metadata__: dict = None):
        if __request__.scope.get("lite_handoff_preparing"):
            return body
        adapter = OWUIAdapter()
        user = await adapter.user(__user__["id"])
        metadata = __metadata__ if __metadata__ is not None else body.setdefault("metadata", {})
        registry, diagnostics, source = await self.inspect_routing_catalog(
            __request__, user, body["model"], self.valves)
        chat_skill_ids = await adapter.chat_skill_ids(body)
        state = begin(__request__, body, metadata, user.id, registry, diagnostics,
              ids(self.valves.base_tool_ids), ids(self.valves.base_skill_ids),
              max_handoffs_per_turn=self.valves.max_handoffs_per_turn,
              context_policy=self.valves.model_dump(include=set(ContextPolicy.model_fields)),
              chat_skill_ids=chat_skill_ids, routing_skill_id=source.get("skill_id") or "")
        question = state["source"][state["user_boundary"]] if state["user_boundary"] >= 0 else {}
        state["input_file_ids"] = list(dict.fromkeys(
            attachment_ids(question.get("files")) + attachment_ids(metadata.get("files"))))
        state["routing_only_skill_ids"] = ([source["skill_id"]] if source.get("skill_id")
                                           else [sid.lower() for sid in AGENTS.values()])
        if any(c.get("function", {}).get("name") == "lite_delegate"
               for m in state["source"][:state["user_boundary"]] for c in m.get("tool_calls") or []):
            state["saved_handoffs"] = await adapter.saved_handoff_receipts(state, user)
        if __metadata__ is not None and metadata.get("tool_approval_resume") in {"model", "tools"}:
            await adapter.restore_approval(__request__, metadata, state, user)
            return body
        state["routing_trace"] = {
            "version": 3,
            "router_id": body["model"], "request_id": state["request_id"], "source": source,
            "candidates": [{key: entry[key] for key in ("agent_id", "skill_id", "path", "skill_version_id")
                            if key in entry} for entry in registry.values()],
            "events": [],
        }
        await record_routing_event(adapter, state, user)
        return body

    async def request(self, body: dict, __request__, __user__: dict, __metadata__: dict,
                      __event_emitter__=None, __event_call__=None, __oauth_token__=None):
        state = __request__.scope.get("lite_handoff_router") or {}
        if "approved_tools" not in state:
            return body
        adapter = OWUIAdapter()
        user = await adapter.user(__user__["id"])
        require(__request__, __metadata__, user.id)
        events = {"__event_emitter__": __event_emitter__, "__event_call__": __event_call__,
                  "__oauth_token__": __oauth_token__}
        await prepare_execution(adapter, __request__, body, user, __metadata__, state, events, state["active_agent"])
        state.pop("approved_tools")
        return body

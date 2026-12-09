"""Drive the installed Functions through the 0.13.5 streaming Tool loop."""

import json
from unittest.mock import patch
from uuid import uuid4

from route_fixture import NativeRouteFixture


class SequentialHandoffsTest(NativeRouteFixture):
    async def test_returned_lookup_selects_next_specialist(self):
        from fastapi.responses import StreamingResponse
        from open_webui.models.models import ModelForm, Models
        from open_webui.utils import chat

        self.preparation.valves.max_handoffs_per_turn = 5
        destinations = {}
        for value in ("731", "512"):
            identifier = "final-" + uuid4().hex[:8]
            row = await Models.insert_new_model(ModelForm(id=identifier, name=identifier,
                base_model_id=self.agent_base, params={"system": "Final specialist"}, meta={}), self.user.id)
            self.app.state.MODELS[identifier] = {"id": identifier, "owned_by": "openai", "info": row.model_dump()}
            self.preparation_source.AGENTS[identifier] = self.route
            destinations[value] = identifier

        for value, destination in destinations.items():
            body, metadata = await self.parent("Retrieve the series and choose a specialist.")
            self.app.state.lookup_result = value
            seen = []

            async def provider(request, form_data, user):
                name, args, text = None, {}, ""
                model = form_data["model"]
                messages = form_data["messages"]
                packet = next((message["content"] for message in messages
                               if str(message.get("content")).startswith("[Current handoff stage data]")), "")
                results = json.loads(packet.split("\n", 1)[1])["results"] if packet else []
                seen.append((model, form_data["metadata"]["chat_id"], form_data["metadata"]["message_id"]))
                if model == self.router_llm:
                    name = "lite_delegate"
                    args = ({"agent_id": destinations[results[0]["result"]]} if results else
                            {"agent_id": self.agent, "mode": "intermediate", "objective": "Retrieve the series"})
                elif model == self.agent:
                    text = "INTERNAL_STAGE_PROSE"
                    lookup = next((m["content"] for m in messages if m["role"] == "tool"
                                   and m.get("content") in destinations), None)
                    if lookup is None:
                        name = "agent_lookup"
                    else:
                        name, args = "return_to_router", {"result": lookup}
                else:
                    self.assertEqual(model, destination)
                    self.assertEqual(results[0]["result"], value)
                    self.assertEqual(results[0]["agent_id"], self.agent)
                    text = "FINAL " + value

                delta = {"role": "assistant", "content": text}
                if name:
                    delta["tool_calls"] = [{"index": 0, "id": "provider-repeated", "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args)}}]

                async def stream():
                    for part, finish in ((delta, None), ({}, "tool_calls" if name else "stop")):
                        yield "data: " + json.dumps({"model": model, "choices": [{
                            "index": 0, "delta": part, "finish_reason": finish}]}) + "\n\n"
                    yield "data: [DONE]\n\n"

                return StreamingResponse(stream(), media_type="text/event-stream")

            with patch.object(chat, "generate_openai_chat_completion", provider):
                ctx = await self.run_loop(self.request, body, self.user, metadata)
            output = ctx["assistant_message"]["output"]
            self.assertEqual([model for model, _, _ in seen],
                             [self.router_llm, self.agent, self.agent, self.router_llm, destination], output)
            self.assertEqual({(cid, mid) for _, cid, mid in seen}, {(metadata["chat_id"], metadata["message_id"])})
            self.assertIn("FINAL " + value, str(output))
            self.assertNotIn("INTERNAL_STAGE_PROSE", str(output))

            ids = [item["call_id"] for item in output if item["type"] == "function_call"]
            self.assertEqual(len(ids), 4)
            self.assertEqual(len(set(ids)), 4)
            self.assertEqual(ids[0], "provider-repeated")
            trace = self.request.scope["lite_handoff_router"]["routing_trace"]
            self.assertEqual([trace["call_ids"][key]["provider_id"] for key in ids], ["provider-repeated"] * 4)
            self.assertEqual([trace["call_ids"][key]["stage"] for key in ids], [0, 1, 1, 1])

            from copy import deepcopy
            from open_webui.models.chats import ChatForm, Chats
            from open_webui.utils.tool_approval import ResolveToolCallForm, resolve_tool_call_output

            # Replay the native output up to the second assignment awaiting approval.
            pending = []
            for item in deepcopy(output):
                pending.append(item)
                if item.get("type") == "function_call" and item["call_id"] == ids[-1]:
                    item.update(status="requires_approval")
                    item.pop("approved", None)
                    break
            cid, mid = uuid4().hex, uuid4().hex
            await Chats.insert_new_chat(cid, self.user.id, ChatForm(chat={"history": {
                "currentId": mid, "messages": {mid: {"id": mid, "role": "assistant", "content": "",
                                                     "done": False, "output": pending}}}}))
            resolution = await resolve_tool_call_output(cid, mid, ResolveToolCallForm(
                call_id=ids[-1], action="approve"), self.user)
            self.assertEqual(resolution["resume"], "tools")

    async def test_checkpoint_retains_previous_work_and_native_stop_blocks_late_approval(self):
        from copy import deepcopy
        from fastapi import HTTPException
        from starlette.requests import Request
        from open_webui.main import stop_tasks_by_chat_id_endpoint
        from open_webui.models.chats import Chats
        from open_webui.utils.tool_approval import ResolveToolCallForm, resolve_tool_call_output

        from lite_handoff_router.history import agent_projection
        from lite_handoff_router.owui_adapter import OWUIAdapter
        from lite_handoff_router.routing_trace import checkpoint_calls

        _, metadata = await self.parent("resume this turn")
        state = self.request.scope["lite_handoff_router"]
        cid, mid = state["chat_id"], state["message_id"]
        saved = await Chats.get_message_by_id_and_message_id(cid, mid)
        state.update(user_message_id=saved["parentId"], active_agent=self.agent, generation=3)
        executor = {"kind": "agent", "agent_id": self.agent}
        calls = [{"id": key, "generation": gen, "executor": executor, "arguments": {}, "name": name}
                 for key, gen, name in (("old", 2, "lookup"), ("pending", 3, "check"))]
        state["audit"] = calls
        state["stages"] = [{"stage": 1, "agent_id": self.agent, "mode": "intermediate",
                            "assignment": {"generation": 1, "call_id": "delegate", "receipt": {}}}]
        trace = state["routing_trace"]
        trace.update(active_agent=self.agent, stages=state["stages"], limit=5,
                     approval=checkpoint_calls(state, self.router_llm, {}))
        adapter = OWUIAdapter()
        await adapter.save_routing_trace(state, self.user)
        items = [{"type": "function_call", "name": c["name"], "arguments": "{}", "call_id": c["id"],
                  "status": "requires_approval" if c["id"] == "pending" else "completed"} for c in calls]
        await Chats.upsert_message_to_chat_by_id_and_message_id(cid, mid, {"done": False, "output": items})
        decision = await resolve_tool_call_output(cid, mid, ResolveToolCallForm(call_id="pending", action="approve"), self.user)
        self.assertEqual(decision["resume"], "tools")
        request = Request({**self.request.scope, "path": f"/api/v1/chats/{cid}/messages/{mid}/resolve"})
        resumed = deepcopy({k: state[k] for k in ("chat_id", "message_id", "user_message_id", "registry", "router_id")})
        resumed.update(source=[{"role": "user", "content": "resume"},
                               {"role": "assistant", "tool_calls": [{"id": "old", "function": {
                                   "name": "lookup", "arguments": "{}"}}]},
                               {"role": "tool", "tool_call_id": "old", "content": "PRIOR_LOOKUP_VALUE"}],
                       user_boundary=0)
        metadata.update(assistant_message_id=mid, tool_approval_resume="tools")
        await adapter.restore_approval(request, metadata, resumed, self.user)
        await adapter.check_resumed_turn(resumed)
        self.assertIn("PRIOR_LOOKUP_VALUE", str(agent_projection(resumed, self.agent, {"lookup"}, set())))

        stale_writer = deepcopy(resumed)
        await adapter.save_routing_trace(resumed, self.user)
        await adapter.save_routing_trace(stale_writer, self.user)
        self.assertTrue(stale_writer["stopped"])
        await adapter.check_resumed_turn(resumed)

        await stop_tasks_by_chat_id_endpoint(self.request, cid, self.user)
        with self.assertRaises(HTTPException) as rejection:
            await resolve_tool_call_output(cid, mid, ResolveToolCallForm(call_id="pending", action="approve"), self.user)
        self.assertEqual(rejection.exception.status_code, 409)
        with self.assertRaisesRegex(ValueError, "stale"):
            await adapter.restore_approval(request, metadata, resumed, self.user)
        with self.assertRaisesRegex(ValueError, "Остановленный"):
            await adapter.check_resumed_turn(resumed)

        from unittest.mock import AsyncMock
        from lite_handoff_router.completion_context import CompletionContext
        from types import SimpleNamespace
        with patch.object(adapter, "complete", new_callable=AsyncMock) as provider:
            context = SimpleNamespace(state=resumed, adapter=adapter)
            with self.assertRaisesRegex(ValueError, "остановлен"):
                await CompletionContext.send(context)
            provider.assert_not_awaited()

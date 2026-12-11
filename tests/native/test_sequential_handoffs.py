"""Drive the installed Functions through the 0.14.0 streaming Tool loop."""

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
                    if len(results) == 2:
                        text = '{"decision":"finish"}'
                    else:
                        name = "lite_delegate"
                        args = ({"agent_id": destinations[results[0]["result"]], "objective": "Publish the result"}
                                if results else {"agent_id": self.agent, "objective": "Retrieve the series"})
                elif model == self.agent:
                    text = ""
                    lookup = next((m["content"] for m in messages if m["role"] == "tool"
                                   and m.get("content") in destinations), None)
                    if lookup is None:
                        name = "agent_lookup"
                    else:
                        text = lookup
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
                             [self.router_llm, self.agent, self.agent, self.router_llm, destination, self.router_llm], output)
            self.assertEqual({(cid, mid) for _, cid, mid in seen}, {(metadata["chat_id"], metadata["message_id"])})
            self.assertIn("FINAL " + value, str(output))
            self.assertNotIn('{"decision":"finish"}', str(output))

            ids = [item["call_id"] for item in output if item["type"] == "function_call"]
            self.assertEqual(len(ids), 3)
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(ids[0], "provider-repeated")
            trace = self.request.scope["lite_handoff_router"]["routing_trace"]
            self.assertEqual([trace["call_ids"][key]["provider_id"] for key in ids], ["provider-repeated"] * 3)
            self.assertEqual([trace["call_ids"][key]["stage"] for key in ids], [0, 1, 1])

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
            import asyncio
            from fastapi import HTTPException
            form = ResolveToolCallForm(call_id=ids[-1], action="approve")
            attempts = await asyncio.gather(*(resolve_tool_call_output(cid, mid, form, self.user)
                                              for _ in range(2)), return_exceptions=True)
            self.assertEqual([r["resume"] for r in attempts if isinstance(r, dict)], ["tools"])
            self.assertEqual([r.status_code for r in attempts if isinstance(r, HTTPException)], [409])

    async def test_forecast_and_mail_share_one_visible_answer(self):
        from fastapi.responses import StreamingResponse
        from open_webui.models.models import ModelForm, Models
        from open_webui.models.tools import Tools, ToolForm
        from open_webui.utils import chat
        from open_webui.utils.plugin import load_tool_module_by_id, set_tool_module_in_cache
        from open_webui.utils.tools import get_tool_specs

        tool_id = "mail_" + uuid4().hex[:8]
        source = """class Tools:
    async def send_test_mail(self, body: str, __request__) -> str:
        __request__.app.state.sent.append(body)
        return 'mail accepted'
"""
        module, _, code = await load_tool_module_by_id(tool_id, source)
        await Tools.insert_new_tool(self.user.id, ToolForm(id=tool_id, name=tool_id, content=source, meta={}),
                                    get_tool_specs(module), module=module)
        set_tool_module_in_cache(self.request, tool_id, source, module, code)
        mailbox = "mail-" + uuid4().hex[:8]
        row = await Models.insert_new_model(ModelForm(id=mailbox, name=mailbox, base_model_id=self.agent_base,
            params={}, meta={"toolIds": [tool_id]}), self.user.id)
        self.app.state.MODELS[mailbox] = {"id": mailbox, "owned_by": "openai", "info": row.model_dump()}
        self.preparation_source.AGENTS[mailbox] = self.route
        for limit, send, temporary in ((5, True, False), (5, False, False), (1, True, False),
                                       (1, False, False), (5, True, True)):
            self.app.state.sent = []
            self.preparation.valves.max_handoffs_per_turn = limit
            question = "forecast then email" if send else "forecast only"
            body, metadata = await self.parent(question, temporary=temporary)
            owners = []

            async def provider(request, form_data, user):
                owner = form_data["model"]
                owners.append(owner)
                packet = next((json.loads(m["content"].split("\n", 1)[1]) for m in form_data["messages"]
                               if str(m.get("content")).startswith("[Current handoff stage data]")), {})
                results = packet.get("results", [])
                text = ""
                name = None
                systems = "\n".join(m["content"] for m in form_data["messages"] if m["role"] == "system")
                schemas = {tool["function"]["name"]: tool["function"] for tool in form_data.get("tools", [])}
                self.assertTrue({"create_tasks", "update_task"}.isdisjoint(schemas))
                if owner == self.router_llm:
                    self.assertIn("Follow next_offset", systems)
                    delegate = schemas["lite_delegate"]["parameters"]
                    self.assertEqual(delegate["required"], ["agent_id", "objective"])
                    self.assertIn("outcome", delegate["properties"]["objective"]["description"])
                    if results:
                        self.assertIn("published evidence", systems)
                        self.assertNotIn("objective", packet)
                        self.assertTrue(form_data["messages"][-2]["content"].startswith("[Current handoff stage data]"))
                        self.assertIn("Private Router decision", form_data["messages"][-1]["content"])
                        if len(results) == limit:
                            self.assertEqual(form_data["response_format"], {"type": "json_object"})
                        self.assertIn('{"decision":"finish"}', systems)
                        self.assertIn('{"decision":"blocked"', systems)
                    if not results:
                        name, args = "lite_delegate", {"agent_id": self.agent, "objective": "forecast"}
                    elif send and len(results) == 1 and limit > 1:
                        name, args = "lite_delegate", {"agent_id": mailbox, "objective": "send forecast"}
                    elif send and limit == 1:
                        text = '{"decision":"blocked","message":"mail outstanding: limit reached"}'
                    else:
                        text = '{"decision":"finish"}'
                elif owner == self.agent:
                    self.assertEqual(packet["objective"], "forecast")
                    latest_user = next(m for m in reversed(form_data["messages"]) if m["role"] == "user")
                    self.assertTrue(latest_user["content"].startswith("[Current handoff stage data]"))
                    self.assertIn("Your assignment is the objective", systems)
                    self.assertNotIn("PRIVATE ROUTER CONTROL", systems)
                    text = "forecast marker 731"
                elif not self.app.state.sent:
                    self.assertEqual(results[0]["result"], "forecast marker 731")
                    self.assertEqual(str(form_data["messages"]).count("forecast marker 731"), 1)
                    name, args = "send_test_mail", {"body": results[0]["result"]}
                else:
                    text = "mail accepted"
                delta = {"content": text}
                if name:
                    delta["tool_calls"] = [{"id": uuid4().hex, "index": 0, "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args)}}]
                async def stream():
                    yield "data: " + json.dumps({"choices": [{"index": 0, "delta": delta,
                                                       "finish_reason": "tool_calls" if name else "stop"}]}) + "\n\n"
                    yield "data: [DONE]\n\n"
                return StreamingResponse(stream(), media_type="text/event-stream")

            with patch.object(chat, "generate_openai_chat_completion", provider):
                ctx = await self.run_loop(self.request, body, self.user, metadata)
            output = ctx["assistant_message"]["output"]
            public = "".join(p.get("text", "") for item in output if item["type"] == "message"
                             for p in item["content"])
            self.assertEqual(public.count("forecast marker 731"), 1)
            self.assertNotIn("decision", public)
            self.assertNotIn("chat:message:tasks", [event.get("type") for event in self.events])
            self.assertEqual(self.app.state.sent, ["forecast marker 731"] if send and limit > 1 else [])
            self.assertEqual("limit reached" in public, send and limit == 1)
            self.assertEqual(owners[-1], self.router_llm)
            self.assertEqual(self.request.scope["lite_handoff_router"]["phase"], "finished")

    async def test_exact_table_and_file_survive_review_and_reselection(self):
        from fastapi.responses import StreamingResponse
        from open_webui.utils import chat
        from open_webui.models.models import ModelForm, Models

        second = "second-" + uuid4().hex[:8]
        row = await Models.insert_new_model(ModelForm(id=second, name=second, base_model_id=self.agent_base,
            params={}, meta={}), self.user.id)
        self.app.state.MODELS[second] = {"id": second, "owned_by": "openai", "info": row.model_dump()}
        self.preparation_source.AGENTS[second] = self.route
        self.preparation.valves.tool_result_history_limit = 0
        self.preparation.valves.max_handoffs_per_turn = 5
        table = "| FTP | Reserve |\n|---|---|\n| 731 | 12 |"
        report = table + "\n[Source](/api/v1/files/" + self.file_id + "/content)"
        for overflow_at in (None, "review", "recipient"):
            body, meta = await self.parent("Calculate, check and publish.")
            state = self.request.scope["lite_handoff_router"]
            actors = []
            async def provider(request, form_data, user):
                owner = form_data["model"]
                actors.append(owner)
                packet = next((json.loads(m["content"].split("\n", 1)[1]) for m in form_data["messages"]
                               if str(m.get("content")).startswith("[Current handoff stage data]")), {})
                results = packet.get("results", [])
                if results:
                    self.assertEqual(results[0]["result"], report)
                    self.assertEqual(results[0]["file_ids"], [self.file_id])
                    self.assertEqual(str(form_data["messages"]).count("| 731 | 12 |"), 1)
                call = None
                if owner == self.router_llm and len(results) < 3:
                    destination = (self.agent, second, self.agent)[len(results)]
                    call = {"index": 0, "type": "function", "id": "reused", "function": {
                        "name": "lite_delegate", "arguments": json.dumps({"agent_id": destination, "objective": "check"})}}
                    if overflow_at == "recipient" and results:
                        state["context_policy"]["context_window_tokens"] = 2050
                elif owner == self.router_llm:
                    text = '{"decision":"finish"}'
                elif not results:
                    text = report
                    if overflow_at == "review":
                        state["context_policy"]["context_window_tokens"] = 2050
                else:
                    text = "Reviewed " + str(len(results))
                delta = {"tool_calls": [call]} if call else {"content": text}
                async def stream():
                    yield "data: " + json.dumps({"choices": [{"index": 0, "delta": delta,
                        "finish_reason": "tool_calls" if call else "stop"}]}) + "\n\n"
                return StreamingResponse(stream(), media_type="text/event-stream")
            with patch.object(chat, "generate_openai_chat_completion", provider):
                ctx = await self.run_loop(self.request, body, self.user, meta)
            route = [self.router_llm, self.agent, self.router_llm, second, self.router_llm, self.agent, self.router_llm]
            count = {"review": 2, "recipient": 3}.get(overflow_at, len(route))
            self.assertEqual(actors, route[:count], str(self.events)[-1800:])
            self.assertIn(table, str(ctx["assistant_message"]["output"]).replace("\\n", "\n"))
            if overflow_at:
                self.assertIn("бюджет", str(self.events))
            else:
                self.assertEqual(state["phase"], "finished")

    async def test_next_recipient_rechecks_acl_of_a_published_upload(self):
        from open_webui.models.access_grants import AccessGrants
        from open_webui.models.knowledge import Knowledges, KnowledgeForm
        from open_webui.models.auths import Auths
        from lite_handoff_router.owui_adapter import OWUIAdapter
        from lite_handoff_router.model_execution import prepare_model

        actor = await Auths.insert_new_auth(uuid4().hex + "@route.test", "fixture", "Reader", role="user")
        from open_webui.models.models import ModelForm, Models
        pipe = self.app.state.MODELS[self.router]["info"]["base_model_id"]
        for base in (pipe, self.agent_base, self.router_llm):
            await Models.insert_new_model(ModelForm(id=base, name=base, params={}, meta={}), self.user.id)
        for model in (self.router, self.agent, self.router_llm, self.agent_base, pipe):
            await AccessGrants.grant_access("model", model, "user", actor.id, "read")
        await AccessGrants.grant_access("skill", self.route, "user", actor.id, "read")
        grant = {"principal_type": "user", "principal_id": actor.id, "permission": "read"}
        shared = await Knowledges.insert_new_knowledge(self.user.id, KnowledgeForm(
            name="Stage files", description="", access_grants=[grant]))
        await Knowledges.add_file_to_knowledge_by_id(shared.id, self.file_id, self.user.id)
        body, metadata = await self.parent("Review the published file", actor=actor)
        state = self.request.scope["lite_handoff_router"]
        earlier = {"stage": 1, "agent_id": "first", "objective": "Publish", "assignment": {"generation": 1, "call_id": "first-delegate"},
                   "result": {"result": "Published", "file_ids": [self.file_id]}}
        state["stages"] = [earlier, {"stage": 2, "agent_id": self.agent, "objective": "Review",
                                     "assignment": {"generation": 3, "call_id": "next-delegate"}, "file_ids": []}]
        adapter = OWUIAdapter()
        async def prepare():
            return await prepare_model(adapter, self.request, body, actor, dict(metadata), state,
                                       self.router_llm, {}, target=self.agent)
        draft, _ = await prepare()
        self.assertIn(self.file_id, [f["id"] for f in draft["metadata"]["files"]])
        await AccessGrants.revoke_access("knowledge", shared.id, "user", actor.id, "read")
        with self.assertRaisesRegex(ValueError, "OWUI file unavailable or denied"):
            await prepare()

    async def test_regeneration_keeps_specialist_artifacts_in_the_observed_attempt(self):
        from types import SimpleNamespace
        from open_webui import runs
        from open_webui.models.chats import Chats
        from unittest.mock import AsyncMock
        from lite_handoff_router.observation import observe_response
        from lite_handoff_router.owui_adapter import OWUIAdapter

        _, metadata = await self.parent("Regenerate the specialist answer")
        chat_id, mid = metadata["chat_id"], metadata["message_id"]
        stage = {"stage": 1, "agent_id": self.agent}
        executor = {"kind": "agent", "agent_id": self.agent}
        def attempt():
            state = {"chat_id": chat_id, "message_id": mid, "stages": [stage], "max_handoffs_per_turn": 2}
            item = {"type": "function_call", "name": "lookup", "call_id": "same-provider-id", "arguments": "{}"}
            output = observe_response({"output": [item]}, state, executor)
            return state, output["output"][0]["call_id"]
        _, old = attempt()
        state, new = attempt()
        self.assertNotEqual(old, new)
        def output(cid, text):
            return {"type": "function_call_output", "status": "completed", "call_id": cid, "embeds": [text]}
        snapshots = [{"chat_id": chat_id, "message_id": mid, "output": [output(old, "old")]},
                     {"chat_id": chat_id, "message_id": "branch", "output": [output(new, "branch")]}]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=object())))
        with patch.object(runs, "get_response_streams_by_chat_id", AsyncMock(return_value=snapshots)), \
                patch.object(Chats, "get_message_by_id_and_message_id", AsyncMock(return_value={
                    "output": [output(old, "old"), output(new, "current")]})):
            self.assertEqual(await OWUIAdapter().stage_artifacts(request, state, {"run_id": "approval"}, stage),
                             [{"type": "embed", "content": "current"}])

    async def test_checkpoint_retains_previous_work_and_native_stop_blocks_late_approval(self):
        from copy import deepcopy
        from fastapi import HTTPException
        from starlette.requests import Request
        from open_webui.main import cancel_runs_by_chat_id_endpoint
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
        state["stages"] = [{"stage": 1, "agent_id": self.agent, "objective": "lookup",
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

        await cancel_runs_by_chat_id_endpoint(self.request, cid, self.user)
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

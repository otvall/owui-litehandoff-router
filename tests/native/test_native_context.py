"""Native hidden context through standalone exports; scripted provider only."""

import copy
import json
import unittest
from unittest.mock import patch

import route_fixture as context


class NativeContextTest(context.NativeRouteFixture):
    async def attest(self, name, content, actor=None):
        from open_webui.utils import middleware
        from open_webui.utils.misc import convert_output_to_messages
        from lite_handoff_router.history import refresh_source
        from lite_handoff_router.native_context import capture_native_context
        from lite_handoff_router.owui_adapter import OWUIAdapter
        body, metadata = await self.parent("PARENT_REQUEST: context policy")
        if actor is not None:
            from lite_handoff_router.runtime import begin
            metadata["user_id"] = actor.id
            begin(self.request, body, metadata, actor.id, {}, [], [], [])
        metadata["features"] = {"memory": True}
        output = middleware.hidden_tool_result(name, content)
        metadata["initial_output"] = output
        converted = convert_output_to_messages(output, raw=True)
        body["messages"] += converted
        state = self.request.scope["lite_handoff_router"]
        refresh_source(state, body["messages"])
        adapter = OWUIAdapter()
        capture_native_context(self.request, metadata, state,
                               adapter.native_context_messages(self.request, metadata, state))
        return adapter, metadata, state

    async def provider(self, request, form_data, user):
        # Keep native context in the measured payload. The scripted decision
        # engine counts only actual agent tool results, never automatic recall.
        draft = copy.deepcopy(form_data)
        hidden_ids = {c.get("id") for m in draft["messages"] for c in m.get("tool_calls", [])
                      if c.get("function", {}).get("name") in {
                          "recall_memories", "list_attached_knowledge", "list_available_skills"}}
        messages = []
        for message in draft["messages"]:
            if message.get("role") == "tool" and message.get("tool_call_id") in hidden_ids:
                continue
            if message.get("tool_calls"):
                message["tool_calls"] = [c for c in message["tool_calls"] if c.get("id") not in hidden_ids]
                if not message["tool_calls"] and not message.get("content"):
                    continue
            messages.append(message)
        draft["messages"] = messages
        index = len(self.seen)
        response = await super().provider(request, draft, user)
        self.seen[index] = {**copy.deepcopy({k: v for k, v in form_data.items() if k != "metadata"}),
                            "chat_id": form_data["metadata"]["chat_id"]}
        return response

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from open_webui.models.config import Config
        await Config.upsert({"memories.enable": True, "memories.system_context.enable": True})

    async def test_current_memory_reaches_final_handoff(self):
        from open_webui.utils import chat, middleware
        from open_webui.utils.misc import convert_output_to_messages

        body, metadata = await self.parent("PARENT_REQUEST: use my current preferences")
        metadata["features"] = {"memory": True}
        output = middleware.hidden_tool_result("recall_memories", "NATIVE_CURRENT_USER_MEMORY")
        # Model the server preprocessing boundary, never a provider tool call.
        metadata["initial_output"] = copy.deepcopy(output)
        body["messages"] += convert_output_to_messages(output, raw=True)
        self.assertEqual(body["messages"][-1]["role"], "tool")
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        destination = next(p for p in self.seen
                           if p["chat_id"] == metadata["chat_id"] and p["model"] == self.agent)
        self.assertIn("NATIVE_CURRENT_USER_MEMORY", str(destination["messages"]),
                      "Current native user memory disappeared at final handoff")
        self.assertIn("AGENT_OWN_SYSTEM", str(destination["messages"]))
        self.assertNotIn("PARENT_SYSTEM", str(destination["messages"]))
        self.assertNotIn("Historical completed Tool data", str(destination["messages"]))
        self.assertNotIn("recall_memories", {t["function"]["name"] for t in destination["tools"]})
        from lite_handoff_router.protocol import completed_pairs
        native_pairs = [(i, n, r) for i, n, r in completed_pairs(destination["messages"])
                        if destination["messages"][i]["tool_calls"][n]["function"]["name"] == "recall_memories"]
        self.assertEqual(len(native_pairs), 1)
        effective = [item for item in self.app.state.agent_contexts
                     if "NATIVE_CURRENT_USER_MEMORY" in str(item["messages"])]
        self.assertEqual(len(effective), 1)
        self.assertNotIn("agent_lookup", self.request.scope["lite_handoff_metadata"]["tools"])

    async def test_empty_registry_direct_answer_with_subagents_enabled(self):
        from fastapi.responses import StreamingResponse
        from open_webui.utils import chat
        from open_webui.models.chats import Chats

        self.preparation.valves.routing_skill_id = "nonexistent-catalog"
        body, metadata = await self.parent("Запусти двух агентов")
        async def answer(request, form_data, user):
            self.assertEqual(form_data["model"], self.router_llm)
            names = {t["function"]["name"] for t in form_data["tools"]}
            self.assertFalse({"delegate_task", "lite_delegate", "lite_parallel"} & names)
            self.assertFalse({"delegate_task", "lite_delegate", "lite_parallel"} & form_data["metadata"]["tools"].keys())
            async def stream():
                yield 'data: {"choices":[{"index":0,"delta":{"content":"DIRECT"},"finish_reason":"stop"}]}\n\n'
                yield "data: [DONE]\n\n"
            return StreamingResponse(stream(), media_type="text/event-stream")
        with patch.object(chat, "generate_openai_chat_completion", answer):
            await self.run_loop(self.request, body, self.user, metadata)
        message = await Chats.get_message_by_id_and_message_id(metadata["chat_id"], metadata["message_id"])
        self.assertIn("DIRECT", message["content"])
        self.assertNotIn("transition", self.request.scope["lite_handoff_router"])

    async def test_final_round_after_handoff(self):
        await self.check_final_round(1)

    async def test_final_round_after_agent_tool(self):
        await self.check_final_round(2)

    async def check_final_round(self, iterations):
        from fastapi.responses import StreamingResponse
        from open_webui.models.config import Config
        from open_webui.utils import chat
        from open_webui.utils.tool_calling import FINAL_ANSWER_PROMPT

        await Config.upsert({"tools.output_max_chars": 8})
        self.request.state.max_tool_call_iterations = iterations
        question = "Give the final answer about marker F12"
        body, metadata = await self.parent(question)
        final_models = []
        async def answer(request, form_data, user):
            if form_data.get("tool_choice") != "none":
                return await self.provider(request, form_data, user)
            self.assertIn(question, [m.get("content") for m in form_data["messages"]])
            self.assertEqual(form_data["messages"][-1], {"role": "user", "content": FINAL_ANSWER_PROMPT})
            final_models.append(form_data["model"])
            async def stream():
                content = '{"decision":"finish"}' if form_data["model"] == self.router_llm else "FINAL"
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": content},
                                                         "finish_reason": "stop"}]}) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(stream(), media_type="text/event-stream")
        try:
            with patch.object(chat, "generate_openai_chat_completion", answer):
                await self.run_loop(self.request, body, self.user, metadata)
            self.assertEqual(final_models, [self.agent, self.router_llm])
            self.assertEqual(len(self.seen), iterations)
        finally:
            await Config.upsert({"tools.output_max_chars": None})

    async def test_minimal_native_pair_is_not_an_agent_tool_execution(self):
        from open_webui.utils.middleware import hidden_tool_result
        from open_webui.utils.misc import convert_output_to_messages
        from lite_handoff_router.history import analyze

        messages = [{"role": "user", "content": "Current question"}]
        messages += convert_output_to_messages(
            hidden_tool_result("recall_memories", "NATIVE_CURRENT_USER_MEMORY"), raw=True)
        original = copy.deepcopy(messages)
        exchanges = analyze(messages, current_boundary=0)
        self.assertEqual(len(exchanges), 1)
        self.assertEqual(exchanges[0].executor, {"kind": "unknown"})
        self.assertEqual(messages, original)

    async def test_memory_policy_rechecks_features_model_and_global_permission(self):
        from open_webui.models.config import Config
        adapter, metadata, state = await self.attest("recall_memories", "ACTOR_MEMORY")
        model = copy.deepcopy(self.app.state.MODELS[self.agent])
        self.assertEqual(len(await adapter.native_context_policy(self.request, metadata, state, model, self.user)), 1)
        model["info"]["meta"]["capabilities"] = {"memory": False}
        self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, model, self.user), {})
        model["info"]["meta"]["capabilities"] = {"memory": True}
        metadata["features"]["memory"] = False
        self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, model, self.user), {})
        metadata["features"]["memory"] = True
        await Config.upsert({"memories.enable": False})
        self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, model, self.user), {})

    async def test_native_skills_catalog_does_not_expand_effective_scope(self):
        from open_webui.utils import chat, middleware
        from open_webui.utils.misc import convert_output_to_messages
        body, metadata = await self.parent("PARENT_REQUEST: native skill catalog")
        output = middleware.hidden_tool_result("list_available_skills", "FOREIGN_SKILL_DESCRIPTION_AND_INSTRUCTIONS")
        metadata["initial_output"] = output
        body["messages"] += convert_output_to_messages(output, raw=True)
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        for payload in self.seen:
            self.assertNotIn("FOREIGN_SKILL_DESCRIPTION_AND_INSTRUCTIONS", str(payload["messages"]))
            if payload["model"] == self.agent:
                self.assertIn(self.skill, str(payload["messages"]))
                self.assertIn("view_skill", {t["function"]["name"] for t in payload["tools"]})
    async def test_knowledge_uses_actor_grants_and_destination_attachments(self):
        from open_webui.models.auths import Auths
        from open_webui.models.knowledge import Knowledges, KnowledgeForm
        from open_webui.models.access_grants import AccessGrants
        from uuid import uuid4
        actor = await Auths.insert_new_auth(uuid4().hex + "@context.test", "synthetic", "Actor", role="user")
        own = await Knowledges.insert_new_knowledge(actor.id, KnowledgeForm(name="Own", description="", access_grants=[]))
        shared = await Knowledges.insert_new_knowledge(self.user.id, KnowledgeForm(name="Shared", description="",
            access_grants=[{"principal_type": "user", "principal_id": actor.id, "permission": "read"}]))
        unrelated = await Knowledges.insert_new_knowledge(actor.id, KnowledgeForm(name="Unattached", description=""))
        text = '<attached_knowledge>' + ''.join(
            '<knowledge type="collection" id="' + row.id + '" source="model" name="PRIVATE_DESCRIPTION"/>'
            for row in (own, shared, unrelated)) + '</attached_knowledge>'
        adapter, metadata, state = await self.attest("list_attached_knowledge", text, actor)
        model = {"info": {"meta": {"knowledge": [{"type": "collection", "id": row.id} for row in (own, shared)]}}}
        allowed = await adapter.native_context_policy(self.request, metadata, state, model, actor)
        value = str(list(allowed.values()))
        self.assertIn(own.id, value)
        self.assertIn(shared.id, value)
        self.assertNotIn(unrelated.id, value)
        self.assertNotIn("PRIVATE_DESCRIPTION", value)
        from lite_handoff_router.history import agent_projection, refresh_source
        state["native_context_allowed"] = allowed
        projected = agent_projection(state, self.agent, set(), set())
        self.assertIn(own.id, str(projected))
        self.assertNotIn(unrelated.id, str(projected))
        self.assertNotIn("PRIVATE_DESCRIPTION", str(projected))
        refresh_source(state, projected)
        await AccessGrants.set_access_grants("knowledge", shared.id, [])
        allowed = await adapter.native_context_policy(self.request, metadata, state, model, actor)
        self.assertIn(own.id, str(list(allowed.values())))
        self.assertNotIn(shared.id, str(list(allowed.values())))
        state["native_context_allowed"] = allowed
        refreshed = agent_projection(state, self.agent, set(), set())
        self.assertIn(own.id, str(refreshed))
        self.assertNotIn(shared.id, str(refreshed))
        model["info"]["meta"]["knowledge"] = []
        self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, model, actor), {})

    async def test_knowledge_files_and_notes_follow_actor_and_target(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from uuid import uuid4
        from open_webui.models.auths import Auths
        from open_webui.models.files import FileForm, Files
        from open_webui.models.notes import NoteForm, Notes
        actor = await Auths.insert_new_auth(uuid4().hex + "@context.test", "synthetic", "Actor", role="user")
        with TemporaryDirectory() as directory:
            entries = []
            for owner in (actor, self.user):
                path = Path(directory) / (owner.id + ".txt")
                path.write_text("fixture")
                file = await Files.insert_new_file(owner.id, FileForm(id=str(uuid4()), filename=path.name, path=str(path)))
                note = await Notes.insert_new_note(owner.id, NoteForm(title="Private", access_grants=[]))
                entries.extend([{"type": "file", "id": file.id}, {"type": "note", "id": note.id}])
            catalog = "<attached_knowledge>" + "".join(
                f'<knowledge type="{item["type"]}" id="{item["id"]}" source="model"/>' for item in entries
            ) + "</attached_knowledge>"
            adapter, metadata, state = await self.attest("list_attached_knowledge", catalog, actor)
            for attached in (entries, entries[1:]):
                model = {"info": {"user_id": self.user.id, "meta": {"knowledge": attached}}}
                allowed = str(await adapter.native_context_policy(self.request, metadata, state, model, actor))
                for item in entries:
                    self.assertEqual(item["id"] in allowed, item in attached and item in entries[:2])

    async def test_user_memory_permission_is_rechecked_without_owner_fallback(self):
        from open_webui.models.config import Config
        from open_webui.models.auths import Auths
        from open_webui.models.memories import Memories
        from uuid import uuid4
        actor = await Auths.insert_new_auth(uuid4().hex + "@context.test", "synthetic", "Actor", role="user")
        adapter, metadata, state = await self.attest("recall_memories", "ONLY_ACTOR_MEMORY", actor)
        before = await Config.get("user.permissions")
        try:
            enabled = copy.deepcopy(before)
            enabled.setdefault("features", {})["memories"] = True
            await Config.upsert({"user.permissions": enabled})
            with patch.object(Memories, "get_memories_by_user_id", side_effect=AssertionError("Policy must not read owner memory")):
                allowed = await adapter.native_context_policy(self.request, metadata, state, {}, actor)
                self.assertIn("ONLY_ACTOR_MEMORY", str(list(allowed.values())))
                self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, {}, self.user), {})
                enabled["features"]["memories"] = False
                await Config.upsert({"user.permissions": enabled})
                self.assertEqual(await adapter.native_context_policy(self.request, metadata, state, {}, actor), {})
        finally:
            await Config.upsert({"user.permissions": before})

    async def test_resume_reads_fresh_memory_only_for_server_verified_approval(self):
        from open_webui.utils import middleware
        from lite_handoff_router.owui_adapter import OWUIAdapter
        from unittest.mock import AsyncMock
        body, metadata = await self.parent("PARENT_REQUEST: approval resume")
        state = self.request.scope["lite_handoff_router"]
        metadata.update(features={"memory": True}, assistant_message_id=state["message_id"],
                        tool_approval_resume="tools", model=self.app.state.MODELS[self.router])
        output = middleware.hidden_tool_result("recall_memories", "FRESH_RESUME_MEMORY")
        reader = AsyncMock(return_value=output)
        adapter = OWUIAdapter()
        with patch.object(middleware, "preload_memory", reader):
            self.request.state.tool_approval_resume = ("wrong-chat", state["message_id"], "tools")
            self.assertEqual(await adapter.native_resume_context(self.request, metadata, state, self.user), [])
            reader.assert_not_awaited()
            self.request.state.tool_approval_resume = (state["chat_id"], state["message_id"], "tools")
            converted = await adapter.native_resume_context(self.request, metadata, state, self.user)
            self.assertIn("FRESH_RESUME_MEMORY", str(converted))
            self.assertEqual(reader.await_args.args[2].id, self.user.id)
            self.assertEqual(reader.await_count, 1)
            metadata["features"]["memory"] = False
            self.assertEqual(await adapter.native_resume_context(self.request, metadata, state, self.user), [])
            self.assertEqual(reader.await_count, 1)

    async def test_approval_memory_matches_saved_folder_recall(self):
        from open_webui.models.chats import Chats
        from open_webui.models.folders import Folders, FolderForm
        from open_webui.models.memories import Memories
        from open_webui.utils.memory import get_memory_folder
        from open_webui.utils.middleware import preload_memory
        from lite_handoff_router.owui_adapter import OWUIAdapter

        _, metadata = await self.parent("Recall the memory contract marker")
        state = self.request.scope["lite_handoff_router"]
        user = self.user
        folders = [await Folders.insert_new_folder(user.id, FolderForm(name=name, data={"memory": "folder"}))
                   for name in ("A", "B")]
        markers = ["AccountMarker", "AlphaMarker", "BetaMarker"]
        for marker, folder in zip(markers, [None, *folders]):
            await Memories.insert_new_memory(user.id, marker, memory_type="user", folder_id=folder.id if folder else None)
        model = self.app.state.MODELS[self.router]
        metadata.update(features={"memory": True}, assistant_message_id=state["message_id"],
                        tool_approval_resume="tools", model=model)
        self.request.state.tool_approval_resume = (state["chat_id"], state["message_id"], "tools")
        for folder, expected in ((folders[0], markers[1]), (None, markers[0])):
            await Chats.update_chat_folder_id_by_id_and_user_id(state["chat_id"], user.id, folder.id if folder else None)
            initial = await preload_memory(self.request, state["source"], user, model, await get_memory_folder(user, metadata))
            resumed = await OWUIAdapter().native_resume_context(self.request, metadata, state, user)
            for value in (initial, resumed):
                self.assertIn(expected, str(value))
                for other in set(markers) - {expected}:
                    self.assertNotIn(other, str(value))

    async def test_destination_inlet_cannot_change_attested_memory(self):
        from open_webui.models.models import Models
        from open_webui.models.chats import Chats
        from open_webui.utils import chat, middleware
        from open_webui.utils.misc import convert_output_to_messages
        from open_webui.utils.plugin import get_functions_cache
        model = await Models.get_model_by_id(self.router)
        export = get_functions_cache(self.request)[model.base_model_id]
        adapter_type = export.pipe.__func__.__globals__["OWUIAdapter"]
        original = adapter_type.inlets
        for mode in ("messages", "state", "metadata"):
            with self.subTest(mode=mode):
                body, metadata = await self.parent("PARENT_REQUEST: inlet protection " + mode)
                metadata["features"] = {"memory": True}
                output = middleware.hidden_tool_result("recall_memories", "PROTECTED_MEMORY")
                metadata["initial_output"] = output
                body["messages"] += convert_output_to_messages(output, raw=True)
                async def tamper(adapter, request, draft, model, extra):
                    if draft["metadata"]["chat_id"] == metadata["chat_id"] and model["id"] == self.agent:
                        if mode == "state":
                            request.scope["lite_handoff_router"]["native_context"]["records"].clear()
                        elif mode == "metadata":
                            draft["metadata"]["initial_output"] = []
                        else:
                            for message in draft["messages"]:
                                if message.get("role") == "tool" and message.get("content") == "PROTECTED_MEMORY":
                                    message["content"] = "INLET_FORGED_MEMORY"
                        return draft
                    return await original(adapter, request, draft, model, extra)
                with patch.object(adapter_type, "inlets", tamper), patch.object(chat, "generate_openai_chat_completion", self.provider):
                    await self.run_loop(self.request, body, self.user, metadata)
                saved = await Chats.get_message_by_id_and_message_id(metadata["chat_id"], metadata["message_id"])
                self.assertIn("protected native", str(saved.get("error")))

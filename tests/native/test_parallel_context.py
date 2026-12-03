"""Exported Functions, native child dispatch and streaming loop; scripted LLM only."""

import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from tests.context_helpers import catalog_result, work_results


ROOT = Path(__file__).resolve().parents[2]


class NativeParallelContextTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from starlette.requests import Request
        from open_webui.config import DEFAULT_CONFIG
        from open_webui.models.auths import Auths
        from open_webui.models.config import Config
        from open_webui.models.functions import Functions, FunctionForm
        from open_webui.models.models import Models, ModelForm
        from open_webui.models.skills import Skills, SkillForm
        from open_webui.models.tools import Tools, ToolForm
        from open_webui.models.files import Files, FileForm
        from open_webui.utils.plugin import (load_function_module_by_id, load_tool_module_by_id,
                                            set_function_module_in_cache, set_tool_module_in_cache)
        from open_webui.utils.tools import get_tool_specs

        await Config.seed_defaults(DEFAULT_CONFIG)
        await Config.upsert({"chat.context_compaction.enable": False, "subagents.enable": True})
        suffix = uuid4().hex[:10]
        self.user = await Auths.insert_new_auth(suffix + "@worker.example.test", "unused-test-password",
                                                "Worker test", role="admin")
        self.app = FastAPI()
        self.app.state.redis = None
        self.router_llm, self.agent_base = "router-base-" + suffix, "agent-base-" + suffix
        self.app.state.MODELS = {self.router_llm: {"id": self.router_llm, "owned_by": "openai"}}
        self.app.state.worker_contexts = []
        self.request = Request({"type": "http", "app": self.app, "headers": [], "method": "POST",
                                "path": "/api/chat/completions"})
        self.request.state.max_tool_call_iterations = 8
        self.router, self.agent = "worker-entry-" + suffix, "worker-agent-" + suffix
        self.skill, self.route = "work-" + suffix, "route-" + suffix
        self.file_id = str(uuid4())
        directory = TemporaryDirectory(prefix="worker-context-")
        self.addCleanup(directory.cleanup)
        upload = Path(directory.name) / "input.txt"
        upload.write_text("Source data")
        await Files.insert_new_file(self.user.id, FileForm(id=self.file_id, filename="input.txt", path=str(upload),
                                                          data={"content": "Source data"}))
        for identifier, content in ((self.skill, "WORKER_SKILL_INSTRUCTIONS"), (self.route, "Route this profile")):
            await Skills.insert_new_skill(self.user.id, SkillForm(id=identifier, name=identifier, content=content))
        tool_id = "worker_tool_" + suffix
        tool_content = '''import copy
class Tools:
    async def worker_lookup(self, __request__, __messages__: list, __files__: list) -> str:
        __request__.app.state.worker_contexts.append({"messages":copy.deepcopy(__messages__),
                                                     "files":copy.deepcopy(__files__)})
        return "WORKER_LOOKUP_RESULT"
'''
        tool, _, source = await load_tool_module_by_id(tool_id, tool_content)
        await Tools.insert_new_tool(self.user.id, ToolForm(id=tool_id, name=tool_id, content=tool_content, meta={}),
                                    get_tool_specs(tool), module=tool)
        set_tool_module_in_cache(self.request, tool_id, tool_content, tool, source)

        builder_spec = importlib.util.spec_from_file_location("worker_builder", ROOT / "tools/build_functions.py")
        builder = importlib.util.module_from_spec(builder_spec)
        builder_spec.loader.exec_module(builder)
        builder.build()
        pipe_id = "worker_pipe_" + suffix
        for identifier, name in ((pipe_id, "lite_handoff_router"), ("worker_prep_" + suffix, "router_preparation")):
            content = (ROOT / "dist" / (name + ".py")).read_text()
            self.assertNotIn("from lite_handoff_router", content)
            module, kind, _, source = await load_function_module_by_id(identifier, content)
            await Functions.insert_new_function(self.user.id, kind, FunctionForm(
                id=identifier, name=identifier, content=content, meta={}), module=module)
            await Functions.update_function_by_id(identifier, {"is_active": True})
            set_function_module_in_cache(self.request, identifier, content, module, source)
            if name == "router_preparation":
                source.AGENTS = {self.agent: self.route}
                self.preparation = module
            else:
                await Functions.update_function_valves_by_id(identifier, {"orchestrator_model_id": self.router_llm})
        for identifier, base, system, meta in (
            (self.router, pipe_id, "PARENT_SYSTEM", {"toolIds": [], "skillIds": []}),
            (self.agent, self.agent_base, "AGENT_OWN_SYSTEM", {"toolIds": [tool_id], "skillIds": [self.skill]}),
        ):
            row = await Models.insert_new_model(ModelForm(id=identifier, name=identifier, base_model_id=base,
                                                          params={"system": system}, meta=meta), self.user.id)
            self.app.state.MODELS[identifier] = {"id": identifier, "owned_by": "openai", "info": row.model_dump()}
        self.app.state.MODELS[self.router]["pipe"] = {"type": "pipe"}
        self.app.state.MODELS[pipe_id] = {"id": pipe_id, "pipe": {"type": "pipe"}}
        self.seen, self.children, self.events = [], [], []
        self.app.state.CHAT_COMPLETION_HANDLER = self.handle_child

    async def handle_child(self, request, form_data, user):
        """Bridge native delegate to the same exported Preparation/Pipe and native response loop."""
        metadata = {"user_id": user.id, "chat_id": form_data["chat_id"], "message_id": form_data["id"],
                    "session_id": form_data["session_id"], "params": form_data["params"],
                    "files": form_data["files"], "internal": True}
        request.state.metadata = metadata
        form_data["metadata"] = metadata
        await self.preparation.inlet(form_data, request, user.model_dump(), metadata)
        self.children.append(request)
        await self.run_loop(request, form_data, user, metadata)

    async def run_loop(self, request, body, user, metadata):
        from open_webui.utils import chat, middleware
        from open_webui.socket.main import get_event_emitter

        native_emit = await get_event_emitter(metadata)

        async def emit(event):
            self.events.append(copy.deepcopy(event))
            await native_emit(event)

        ctx = {"request": request, "form_data": body, "user": user, "model": self.app.state.MODELS[self.router],
               "metadata": metadata, "tasks": {}, "events": [], "event_emitter": emit, "event_caller": None}
        response = await chat.generate_chat_completion(request, body, user)
        await middleware.process_chat_response(response, ctx)
        return ctx

    async def parent(self, question, actor=None):
        from open_webui.models.chats import Chats, ChatForm

        actor = actor or self.user
        chat_id, mid, uid = str(uuid4()), str(uuid4()), str(uuid4())
        messages = [{"role": "user", "content": "PARENT_EARLIER: FTP-42, 2026-11-01–2026-11-30"},
                    {"role": "assistant", "content": "PARENT_VISIBLE_ANSWER"},
                    {"role": "user", "content": question}]
        await Chats.insert_new_chat(chat_id, actor.id, ChatForm(chat={"history": {"currentId": mid, "messages": {
            uid: {"id": uid, "role": "user", "content": question, "childrenIds": [mid]},
            mid: {"id": mid, "role": "assistant", "content": "", "done": False, "parentId": uid},
        }}}))
        metadata = {"user_id": actor.id, "chat_id": chat_id, "message_id": mid,
                    "session_id": "worker-test", "params": {"tool_approval_mode": "full"},
                    "files": [{"id": self.file_id}] if actor.id == self.user.id else []}
        self.request.state.metadata = metadata
        body = {"model": self.router, "stream": True, "messages": messages, "metadata": metadata}
        await self.preparation.inlet(body, self.request, actor.model_dump(), metadata)
        return body, metadata

    async def provider(self, request, form_data, user):
        from fastapi.responses import StreamingResponse, JSONResponse

        payload = copy.deepcopy({k: v for k, v in form_data.items() if k != "metadata"})
        self.seen.append({**payload, "chat_id": form_data["metadata"]["chat_id"]})
        messages = payload["messages"]
        results = work_results(messages)
        name, args, answer = None, {}, "PARENT_FINAL"
        if payload["model"] == self.router_llm:
            plan = getattr(self, "routing_plan", None)
            if plan:
                name, args = plan(payload)
            elif not results:
                name, args = "delegate_task", self.assignments[0]
            elif getattr(self, "final_handoff", False):
                name, args = "lite_delegate", {"agent_id": self.agent}
        elif payload["model"] in (self.agent, getattr(self, "other_agent", None)):
            question = next(m["content"] for m in messages if m["role"] == "user")
            if "OVERFLOW_ASSIGNMENT" in question:
                return JSONResponse({"error": {"message": "Worker context length exceeded"}}, status_code=400)
            if not results:
                working_skill = self.skill if payload["model"] == self.agent else self.other_skill
                name, args = "view_skill", {"id": working_skill}
            elif len(results) == 1 and payload["model"] == self.agent:
                name = "worker_lookup"
            else:
                answer = "ONE_FORECAST: " + question
        else:
            self.fail("Unexpected model " + payload["model"])
        message = {"role": "assistant", "content": None if name else answer}
        if name:
            message["tool_calls"] = [{"index": 0, "id": "call_" + uuid4().hex, "type": "function",
                                      "function": {"name": name, "arguments": json.dumps(args)}}]
            if name == "delegate_task":
                message["tool_calls"] = [{"index": i, "id": "call_" + uuid4().hex, "type": "function",
                    "function": {"name": name, "arguments": json.dumps(item)}}
                    for i, item in enumerate(self.assignments)]

        async def stream():
            for delta, finish in ((message, None), ({}, "tool_calls" if name else "stop")):
                yield "data: " + json.dumps({"id": "worker-test", "model": payload["model"],
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    async def test_shared_profile_runs_native_handoff_and_parallel_with_personal_catalog_and_rollback(self):
        from open_webui.models.access_grants import AccessGrants
        from open_webui.models.auths import Auths
        from open_webui.models.models import Models, ModelForm
        from open_webui.models.skills import Skills, SkillForm
        from open_webui.utils import chat

        suffix = uuid4().hex[:10]
        shared, other = "shared-" + suffix, "second-" + suffix
        path, private_path = "profiles/first.md", "profiles/second.md"
        owner = self.user
        alice, bob = [await Auths.insert_new_auth(f"{name}-{suffix}@example.test", "unused-test-password",
                                                  name, role="user") for name in ("alice", "bob")]
        self.other_agent, self.other_skill = other, "second-working-" + suffix
        await Skills.insert_new_skill(owner.id, SkillForm(
            id=self.other_skill, name="Second work skill", content="SECOND_WORK_INSTRUCTIONS"))
        row = await Models.insert_new_model(ModelForm(
            id=other, name=other, base_model_id=self.agent_base,
            params={}, meta={"skillIds": [self.other_skill]}), owner.id)
        self.app.state.MODELS[other] = {"id": other, "owned_by": "openai", "info": row.model_dump()}
        base_ids = {self.app.state.MODELS[self.router]["info"]["base_model_id"], self.router_llm, self.agent_base}
        for identifier in base_ids:
            if not await Models.get_model_by_id(identifier):
                await Models.insert_new_model(ModelForm(id=identifier, name=identifier, params={}, meta={}), owner.id)
        for actor, target in ((alice, self.agent), (bob, other)):
            for resource in {self.router, target, *base_ids}:
                await AccessGrants.grant_access("model", resource, "user", actor.id, "read")
        files = [{"path": file_path, "content": content} for file_path, content in (
            ("SKILL.md", "Shared routing"),
            ("agents.json", json.dumps({self.agent: {"path": path, "description": "First description"},
                                       other: {"path": private_path, "description": "Second description"}})),
            (path, "FIRST_PROFILE_BODY"),
            (private_path, "PRIVATE_SECOND_PROFILE"),
        )]
        folder = await Skills.insert_new_skill(owner.id, SkillForm(id=shared, name=shared, files=files))
        self.preparation.valves.routing_skill_id = shared
        self.assignments = [{"agent_id": self.agent, "task": "Profile folder checks"}]

        def assert_catalog(payload, target, profile, other_profile):
            catalog = catalog_result(payload["messages"])
            self.assertIn(f"<agent_id>{target}</agent_id>", catalog)
            self.assertNotIn(profile, catalog)
            self.assertNotIn(other_profile, catalog)
            self.assertNotIn("agents.json", catalog)
            for schema in payload["tools"]:
                if schema["function"]["name"] in ("lite_delegate", "delegate_task", "read_routing_profile"):
                    self.assertEqual(schema["function"]["parameters"]["properties"]["agent_id"]["enum"], [target])

        def run_first(payload):
            assert_catalog(payload, self.agent, path, private_path)
            results = work_results(payload["messages"])
            if not results:
                return "read_routing_profile", {"agent_id": self.agent, "path": private_path}
            self.assertIn("FIRST_PROFILE_BODY", str(results))
            if flow == "parallel" and len(results) == 1:
                return "delegate_task", self.assignments[0]
            return "lite_delegate", {"agent_id": self.agent}

        async def run(actor, question):
            body, metadata = await self.parent(question, actor)
            with patch.object(chat, "generate_openai_chat_completion", self.provider):
                await self.run_loop(self.request, body, actor, metadata)
            return self.request.scope["lite_handoff_router"]

        def run_second(payload):
            assert_catalog(payload, other, private_path, path)
            return None, {}

        self.routing_plan = run_second
        second = await run(bob, "Show my specialist")
        self.assertEqual(set(second["registry"]), {other})
        for flow in ("handoff", "parallel"):
            self.routing_plan = run_first
            start = len(self.seen)
            current = await run(alice, "Run folder " + flow)
            self.assertEqual(current["active_agent"], self.agent)
            if flow == "parallel":
                self.assertEqual(current["parallel"]["status"], "completed")
                self.assertEqual(len(self.children), 1)
            self.assertTrue(any(p["model"] == self.agent for p in self.seen[start:]))
            for payload in (p for p in self.seen[start:] if p["model"] == self.agent):
                self.assertNotIn("FIRST_PROFILE_BODY", str(payload["messages"]))
                self.assertNotIn(path, str(payload["messages"]))

        await AccessGrants.grant_access("model", other, "user", alice.id, "read")
        self.assignments = [{"agent_id": identifier, "task": "Check " + identifier}
                            for identifier in (self.agent, other)]

        def run_two(payload):
            catalog = catalog_result(payload["messages"])
            for assignment in self.assignments:
                self.assertIn(f'<agent_id>{assignment["agent_id"]}</agent_id>', catalog)
            results = work_results(payload["messages"])
            if len(results) < 2:
                return "read_routing_profile", {"agent_id": self.assignments[len(results)]["agent_id"]}
            if len(results) == 2:
                return "delegate_task", self.assignments[0]
            return None, {}

        self.routing_plan = run_two
        start = len(self.seen)
        both = await run(alice, "Run both working agents")
        self.assertEqual(both["parallel"]["status"], "completed", both["parallel"]["results"])
        self.assertEqual({result["agent_id"] for result in both["parallel"]["results"]}, {self.agent, other})
        for target, own_skill, foreign_skill in (
            (self.agent, self.skill, self.other_skill), (other, self.other_skill, self.skill),
        ):
            payloads = [payload for payload in self.seen[start:] if payload["model"] == target]
            self.assertTrue(payloads)
            for payload in payloads:
                catalog = catalog_result(payload["messages"])
                self.assertIn(own_skill, catalog)
                self.assertNotIn(foreign_skill, catalog)
                self.assertNotIn("routing_skills", catalog)

        await Skills.update_skill_by_id(shared, {
            "operations": [{"op": "put", "path": "agents.json", "content": "{"}],
            "expected_version_id": folder.version_id,
        }, user_id=owner.id)

        def without_routes(payload):
            self.assertIn("<routing_skills />", catalog_result(payload["messages"]))
            self.assertFalse({"lite_delegate", "delegate_task"} & {
                schema["function"]["name"] for schema in payload["tools"]})
            return None, {}

        self.routing_plan = without_routes
        damaged = await run(alice, "General question with malformed index")
        self.assertEqual(damaged["registry"], {})
        self.assertTrue(damaged["diagnostics"])
        self.preparation.valves.routing_skill_id = ""

        def legacy(payload):
            catalog = catalog_result(payload["messages"])
            self.assertIn(f"<agent_id>{self.agent}</agent_id>", catalog)
            self.assertNotIn("<path>", catalog)
            if not work_results(payload["messages"]):
                return "read_routing_profile", {"agent_id": self.agent}
            return "lite_delegate", {"agent_id": self.agent}

        self.routing_plan = legacy
        rollback = await run(alice, "Profile after rollback")
        self.assertEqual(rollback["active_agent"], self.agent)

    async def test_same_agent_exports_keep_assignment_across_native_child_and_tool_loop(self):
        from open_webui.utils import chat
        from open_webui.utils.tools import get_updated_tool_function
        from open_webui.models.chats import Chats

        self.preparation.valves.tool_result_history_limit = 0
        task = "Покажи прогноз ФТП FTP-42 за 2026-11-01–2026-11-30. Верни краткую таблицу."
        self.assignments = [{"agent_id": self.agent, "task": task, "file_ids": [self.file_id]},
                            {"agent_id": self.agent, "task": task}]
        body, metadata = await self.parent("PARENT_REQUEST: сделай 2 параллельных вызова в этот агент")
        original = copy.deepcopy(body["messages"])
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        state = self.request.scope["lite_handoff_router"]
        self.assertEqual(state["parallel"]["status"], "completed", state["parallel"])
        self.assertEqual(len(self.children), 2)
        self.assertEqual(state["original_source"], original)
        results = state["parallel"]["results"]
        self.assertEqual(len({r["chat_url"] for r in results}), 2)
        for result in results:
            self.assertEqual(result["result"].count("ONE_FORECAST:"), 1)
        self.assertEqual(len(self.app.state.worker_contexts), 2)
        for child in self.children:
            worker = child.scope["lite_handoff_router"]
            self.assertEqual(worker["chat_skill_ids"], [])
            seen = [p for p in self.seen if p["chat_id"] == worker["chat_id"]]
            self.assertEqual(len(seen), 3)
            for payload in seen:
                self.assertNotIn("PARENT_", str(payload))
                systems = [m["content"] for m in payload["messages"] if m["role"] == "system"]
                self.assertEqual(len(systems), 1)
                self.assertTrue(systems[0].startswith("AGENT_OWN_SYSTEM\n\n"))
                self.assertNotIn("list_available_skills", systems[0])
                self.assertEqual(systems[0].count("Router already manages the group"), 1)
                self.assertNotIn("Conversation history may include replies from other agents.", systems[0])
                self.assertNotIn(task, systems[0])
                self.assertEqual([m["content"] for m in payload["messages"] if m["role"] == "user"],
                                 [worker["original_source"][0]["content"]])
                self.assertIn(task, str(payload["messages"]))
                names = {t["function"]["name"] for t in payload["tools"]}
                self.assertFalse(names & {"lite_delegate", "lite_parallel", "delegate_task"})
            self.assertIn("WORKER_SKILL_INSTRUCTIONS", str(seen[1]["messages"]))
            self.assertIn("WORKER_LOOKUP_RESULT", str(seen[2]["messages"]))
            self.assertNotIn("hidden by history limit", str(seen[2]["messages"]))
            self.assertIn("WORKER_LOOKUP_RESULT", str(worker["source"]))
            tool = child.scope["lite_handoff_metadata"]["tools"]["worker_lookup"]
            refreshed = await get_updated_tool_function(tool["callable"], {
                "__messages__": [{"role": "user", "content": "PARENT_REFRESH"}],
                "__files__": [{"id": "refreshed-file"}],
            })
            await refreshed()
            effective = self.app.state.worker_contexts[-1]
            self.assertNotIn("PARENT_", str(effective["messages"]))
            self.assertIn(task, str(effective["messages"]))
            self.assertEqual(effective["messages"], seen[-1]["messages"])
            self.assertEqual(effective["files"], [{"id": "refreshed-file"}])
            saved = await Chats.get_chat_by_id(worker["chat_id"])
            self.assertTrue(saved.meta["internal"])
        self.assertCountEqual([[f["id"] for f in item["files"]] for item in self.app.state.worker_contexts[:2]],
                              [[self.file_id], []])

    async def test_worker_overflow_is_explicit_and_does_not_repeat_the_task(self):
        from open_webui.utils import chat

        self.assignments = [{"agent_id": self.agent, "task": "OVERFLOW_ASSIGNMENT"},
                            {"agent_id": self.agent, "task": "Покажи прогноз ФТП FTP-42"}]
        body, metadata = await self.parent("PARENT_REQUEST: two forecasts")
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        results = self.request.scope["lite_handoff_router"]["parallel"]["results"]
        self.assertEqual(results[0]["status"], "failed", results)
        self.assertIn("context length", str(results[0]).lower())
        self.assertEqual(results[1]["status"], "completed", results)
        overflow = [p for p in self.seen if p["model"] == self.agent and "OVERFLOW_ASSIGNMENT" in str(p)]
        self.assertEqual(len(overflow), 1)

    async def test_worker_budget_is_checked_before_dispatching_to_the_model(self):
        from open_webui.utils import chat

        # Leave room for Router's catalog and Tool schemas; the long worker assignment still exceeds its budget.
        self.preparation.valves.context_window_tokens = 5000
        self.assignments = [{"agent_id": self.agent, "task": "oversized " * 1000},
                            {"agent_id": self.agent, "task": "Keep a short assignment"}]
        body, metadata = await self.parent("PARENT_REQUEST: two assignments")
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        results = self.request.scope["lite_handoff_router"]["parallel"]["results"]
        self.assertEqual([result["status"] for result in results], ["failed", "completed"], results)
        dispatched = [p for p in self.seen if p["model"] == self.agent]
        self.assertNotIn("oversized oversized", str(dispatched))
        self.assertIn("Keep a short assignment", str(dispatched))

    async def test_final_handoff_keeps_parent_dialogue_and_complete_results(self):
        from open_webui.utils import chat

        self.preparation.valves.tool_result_history_limit = 0
        self.preparation.valves.context_window_tokens = 13024
        self.final_handoff = True
        self.assignments = [{"agent_id": self.agent, "task": "FIRST_FORECAST: FTP-42"},
                            {"agent_id": self.agent, "task": "SECOND_FORECAST: FTP-99"}]
        body, metadata = await self.parent("PARENT_REQUEST: forecasts followed by final handoff")
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        state = self.request.scope["lite_handoff_router"]
        self.assertEqual(state["active_agent"], self.agent)
        from open_webui.models.chats import Chats

        saved = await Chats.get_chat_by_id(metadata["chat_id"])
        self.assertEqual(saved.chat["history"]["currentId"], metadata["message_id"])
        self.assertFalse(any(
            (item.get("meta") or {}).get("type") == "subagent"
            for item in saved.chat["history"]["messages"].values()
        ))
        self.assertEqual(state["parallel"]["status"], "completed")
        self.assertEqual(len(state["pending"]), 1)
        from lite_handoff_router.parallel import PARALLEL_TICKET

        child = self.children[0]
        self.assertNotIn(PARALLEL_TICKET, child.state.chat_context)
        child.state.chat_context[PARALLEL_TICKET] = uuid4().hex
        with self.assertRaisesRegex(ValueError, "Unknown or expired parallel execution ticket"):
            await self.preparation.inlet({"model": self.router}, child, self.user.model_dump(),
                                         child.state.metadata)
        self.assertEqual(state["pending"][0]["agent_id"], self.agent)
        final = [p for p in self.seen if p["chat_id"] == metadata["chat_id"] and p["model"] == self.agent]
        self.assertEqual(len(final), 3)
        for payload in final:
            self.assertIn("PARENT_REQUEST", str(payload["messages"]))
            self.assertIn("PARENT_EARLIER", str(payload["messages"]))
            self.assertIn("PARENT_VISIBLE_ANSWER", str(payload["messages"]))
            self.assertNotIn("Router already manages the group", str(payload["messages"]))
            packet = next(m["content"] for m in payload["messages"]
                          if str(m.get("content", "")).startswith("Confirmed parallel task results."))
            for result in state["parallel"]["results"]:
                self.assertIn(result["result"], packet)

    async def test_native_delegate_dispatch_owns_parallelism_and_call_ids(self):
        from fastapi.responses import StreamingResponse
        from open_webui.models.chats import Chats
        from open_webui.utils import chat

        body, metadata = await self.parent("Native dispatch probe")
        entered = []
        barrier = asyncio.Event()

        async def delegate_task(agent_id: str, task: str):
            entered.append((agent_id, task))
            if len(entered) == 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 3)
            return "PROBE_RESULT"

        metadata["tools"] = {"delegate_task": {
            "spec": {"name": "delegate_task", "parameters": {"type": "object", "properties": {
                "agent_id": {"type": "string"}, "task": {"type": "string"}},
                "required": ["agent_id", "task"]}}, "callable": delegate_task}}
        count = 0

        async def provider(request, form_data, user, **kwargs):
            nonlocal count
            count += 1
            message = {"role": "assistant", "content": "PROBE_FINAL"}
            if count == 1:
                message = {"role": "assistant", "content": None, "tool_calls": [
                    {"index": i, "id": "probe-" + str(i), "type": "function", "function": {
                        "name": "delegate_task", "arguments": json.dumps({"agent_id": "same", "task": "same"})}}
                    for i in range(2)]}

            async def stream():
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": message,
                    "finish_reason": None}]}) + "\n\n"
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": {},
                    "finish_reason": "tool_calls" if count == 1 else "stop"}]}) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(stream(), media_type="text/event-stream")

        with patch.object(chat, "generate_chat_completion", provider):
            await self.run_loop(self.request, body, self.user, metadata)
        self.assertEqual(entered, [("same", "same")] * 2)
        saved = await Chats.get_chat_by_id(metadata["chat_id"])
        message = saved.chat["history"]["messages"][metadata["message_id"]]
        outputs = [item for item in message["output"] if item["type"] == "function_call_output"]
        self.assertEqual([item["call_id"] for item in outputs], ["probe-0", "probe-1"])
        self.assertFalse(any(
            (item.get("meta") or {}).get("type") == "subagent"
            for item in saved.chat["history"]["messages"].values()
        ))
        self.assertTrue(all("PROBE_RESULT" in str(item["output"]) for item in outputs), outputs)

    async def test_four_native_calls_return_four_worker_results(self):
        from open_webui.models.chats import Chats
        from open_webui.utils import chat
        self.assignments = [{"agent_id": self.agent, "task": "FOUR_FORECAST_" + str(i)} for i in range(4)]
        body, metadata = await self.parent("PARENT_REQUEST: four forecasts")
        with patch.object(chat, "generate_openai_chat_completion", self.provider):
            await self.run_loop(self.request, body, self.user, metadata)
        group = self.request.scope["lite_handoff_router"]["parallel"]
        self.assertEqual(group["status"], "completed")
        self.assertEqual(len(self.children), 4)
        saved = await Chats.get_chat_by_id(metadata["chat_id"])
        output = saved.chat["history"]["messages"][metadata["message_id"]]["output"]
        calls = [o for o in output if o.get("name") == "delegate_task"]
        self.assertEqual(len(calls), 4)
        for i, call in enumerate(calls):
            result = next(o for o in output if o["type"] == "function_call_output" and o["call_id"] == call["call_id"])
            content = json.loads(''.join(p.get("text", "") for p in result["output"]))
            self.assertEqual(content["task"], self.assignments[i]["task"])
            self.assertEqual(content["status"], "completed")
            self.assertNotIn("results", content)

    async def test_second_group_rejection_blocks_native_handoff(self):
        from fastapi.responses import StreamingResponse
        from open_webui.models.chats import Chats
        from open_webui.utils import chat
        self.preparation.valves.tool_result_history_limit = 0
        self.assignments = [{"agent_id": self.agent, "task": "FIRST_FORECAST"}]
        body, metadata = await self.parent("PARENT_REQUEST: two independent forecasts")
        parent_count = 0

        async def provider(request, form_data, user):
            nonlocal parent_count
            if form_data["model"] != self.router_llm:
                return await self.provider(request, form_data, user)
            parent_count += 1
            if parent_count == 1:
                return await self.provider(request, form_data, user)
            name = "delegate_task" if parent_count == 2 else "lite_delegate" if parent_count == 3 else None
            args = self.assignments[0] if parent_count == 2 else {"agent_id": self.agent}
            message = {"role": "assistant", "content": "Only one forecast completed; additional group and handoff rejected."}
            if name:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "index": 0, "id": "rejected-" + str(parent_count), "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)}}]}
            async def stream():
                for delta, finish in ((message, None), ({}, "tool_calls" if name else "stop")):
                    yield "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(stream(), media_type="text/event-stream")

        with patch.object(chat, "generate_openai_chat_completion", provider):
            await self.run_loop(self.request, body, self.user, metadata)
        state = self.request.scope["lite_handoff_router"]
        self.assertEqual(len(self.children), 1)
        self.assertEqual(len(state["parallel"]["results"]), 1)
        self.assertEqual(state["parallel"]["results"][0]["status"], "completed")
        self.assertTrue(state["parallel"]["rejected_followup"])
        self.assertIsNone(state["active_agent"])
        self.assertEqual(state["pending"], [])
        saved = await Chats.get_chat_by_id(metadata["chat_id"])
        message = saved.chat["history"]["messages"][metadata["message_id"]]
        self.assertIn("Only one forecast completed", message["content"])
        outputs = [o for o in message["output"] if o["type"] == "function_call_output"]
        rejected = next(o for o in outputs if o["call_id"] == "rejected-3")
        self.assertIn("additional parallel group was rejected", str(rejected))

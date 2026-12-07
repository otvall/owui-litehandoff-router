"""Exported Functions, native child dispatch and streaming loop; scripted LLM only."""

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
    async def test_native_visualization_follows_router_agent_and_worker_card(self):
        from open_webui.env import VERSION
        from lite_handoff_router.model_execution import prepare_model
        from lite_handoff_router.owui_adapter import OWUIAdapter
        from lite_handoff_router.runtime import require, metadata_draft

        if VERSION != "0.13.5":
            return
        adapter = OWUIAdapter()
        original_model = adapter.model
        enabled = {self.router: False, self.agent: True}
        builtin_capability = True
        calls = []
        original_builtins = adapter.builtins

        async def model(request, identifier, user):
            value = await original_model(request, identifier, user)
            value["info"]["meta"].update(builtinTools={"visualizations": enabled[identifier]},
                                         capabilities={"builtin_tools": builtin_capability})
            return value

        async def builtins(request, model, extra):
            calls.append((model["id"], extra["__user__"]["id"], extra["__chat_id__"], extra["__message_id__"]))
            return await original_builtins(request, model, extra)

        adapter.model = model
        adapter.builtins = builtins
        body, metadata = await self.parent("Draw a chart")
        state = require(self.request, metadata, self.user.id)
        for target, worker, expected in ((None, False, False), (self.agent, False, True),
                                         (self.agent, True, True), (None, False, True),
                                         (self.agent, False, False)):
            if target is None and expected:
                enabled[self.router] = True
            if target is not None and not expected:
                builtin_capability = False
            state["worker"] = worker
            draft, tools = await prepare_model(adapter, self.request, body, self.user, metadata_draft(metadata),
                                                state, self.router_llm, {}, target=target)
            self.assertEqual("render_visualization" in tools, expected)
            self.assertNotIn("get_current_timestamp", tools)
            if expected:
                native = tools["render_visualization"]
                self.assertEqual((native["tool_id"], native["type"]), ("builtin:render_visualization", "builtin"))
                self.assertEqual(calls[-1], (target or self.router, self.user.id, metadata["chat_id"],
                                             metadata["message_id"]))
                self.assertEqual(await native["callable"](title="Sample", html="<svg></svg>"),
                                 {"status": "accepted"})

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
        from fastapi.responses import StreamingResponse

        payload = copy.deepcopy({k: v for k, v in form_data.items() if k != "metadata"})
        self.seen.append({**payload, "chat_id": form_data["metadata"]["chat_id"]})
        messages = payload["messages"]
        results = work_results(messages)
        name, args, answer = None, {}, "PARENT_FINAL"
        if payload["model"] == self.router_llm:
            plan = getattr(self, "routing_plan", None)
            if plan:
                name, args = plan(payload)
        elif payload["model"] in (self.agent, getattr(self, "other_agent", None)):
            question = next(m["content"] for m in messages if m["role"] == "user")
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
        async def stream():
            for delta, finish in ((message, None), ({}, "tool_calls" if name else "stop")):
                yield "data: " + json.dumps({"id": "worker-test", "model": payload["model"],
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

    async def test_shared_profile_runs_native_handoff_with_personal_catalog_and_rollback(self):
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
        self.routing_plan = run_first
        start = len(self.seen)
        current = await run(alice, "Run folder handoff")
        self.assertEqual(current["active_agent"], self.agent)
        payloads = [payload for payload in self.seen[start:] if payload["model"] == self.agent]
        self.assertTrue(payloads)
        for payload in payloads:
            self.assertNotIn("FIRST_PROFILE_BODY", str(payload["messages"]))
            self.assertNotIn(path, str(payload["messages"]))
            catalog = catalog_result(payload["messages"])
            self.assertIn(self.skill, catalog)
            self.assertNotIn(self.other_skill, catalog)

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

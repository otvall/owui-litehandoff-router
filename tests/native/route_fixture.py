"""Exported Functions, same-chat handoff and streaming loop; scripted LLM only."""

import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from tests.context_helpers import work_results


ROOT = Path(__file__).resolve().parents[2]


class NativeRouteFixture(unittest.IsolatedAsyncioTestCase):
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
        self.user = await Auths.insert_new_auth(suffix + "@route.example.test", "unused-test-password",
                                                "Route test", role="admin")
        self.app = FastAPI()
        self.app.state.redis = None
        self.router_llm, self.agent_base = "router-base-" + suffix, "agent-base-" + suffix
        self.app.state.MODELS = {self.router_llm: {"id": self.router_llm, "owned_by": "openai"}}
        self.app.state.agent_contexts = []
        self.request = Request({"type": "http", "app": self.app, "headers": [], "method": "POST",
                                "path": "/api/chat/completions"})
        self.request.state.max_tool_call_iterations = 8
        self.router, self.agent = "route-entry-" + suffix, "route-agent-" + suffix
        self.skill, self.route = "work-" + suffix, "route-" + suffix
        self.file_id = str(uuid4())
        directory = TemporaryDirectory(prefix="route-context-")
        self.addCleanup(directory.cleanup)
        upload = Path(directory.name) / "input.txt"
        upload.write_text("Source data")
        await Files.insert_new_file(self.user.id, FileForm(id=self.file_id, filename="input.txt", path=str(upload),
                                                          data={"content": "Source data"}))
        for identifier, content in ((self.skill, "AGENT_SKILL_INSTRUCTIONS"), (self.route, "Route this profile")):
            await Skills.insert_new_skill(self.user.id, SkillForm(id=identifier, name=identifier, content=content))
        tool_id = "agent_tool_" + suffix
        tool_content = '''import copy
class Tools:
    async def agent_lookup(self, __request__, __messages__: list, __files__: list) -> str:
        __request__.app.state.agent_contexts.append({"messages":copy.deepcopy(__messages__),
                                                     "files":copy.deepcopy(__files__)})
        return getattr(__request__.app.state, "lookup_result", "AGENT_LOOKUP_RESULT")
'''
        tool, _, source = await load_tool_module_by_id(tool_id, tool_content)
        await Tools.insert_new_tool(self.user.id, ToolForm(id=tool_id, name=tool_id, content=tool_content, meta={}),
                                    get_tool_specs(tool), module=tool)
        set_tool_module_in_cache(self.request, tool_id, tool_content, tool, source)

        builder_spec = importlib.util.spec_from_file_location("agent_builder", ROOT / "tools/build_functions.py")
        builder = importlib.util.module_from_spec(builder_spec)
        builder_spec.loader.exec_module(builder)
        builder.build()
        pipe_id = "agent_pipe_" + suffix
        for identifier, name in ((pipe_id, "lite_handoff_router"), ("agent_prep_" + suffix, "router_preparation")):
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
                self.preparation_source = source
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
        self.seen, self.events = [], []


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

    async def parent(self, question, actor=None, *, temporary=False):
        from open_webui.models.chats import Chats, ChatForm

        actor = actor or self.user
        chat_id, mid, uid = str(uuid4()), str(uuid4()), str(uuid4())
        messages = [{"role": "user", "content": "PARENT_EARLIER: FTP-42, 2026-11-01–2026-11-30"},
                    {"role": "assistant", "content": "PARENT_VISIBLE_ANSWER"},
                    {"role": "user", "content": question}]
        if temporary:
            chat_id = "temporary:route-test:" + chat_id
        else:
            await Chats.insert_new_chat(chat_id, actor.id, ChatForm(chat={"history": {"currentId": mid, "messages": {
                uid: {"id": uid, "role": "user", "content": question, "childrenIds": [mid]},
                mid: {"id": mid, "role": "assistant", "content": "", "done": False, "parentId": uid},
            }}}))
        metadata = {"user_id": actor.id, "chat_id": chat_id, "message_id": mid,
                    "session_id": "route-test", "params": {"tool_approval_mode": "full"},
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
            if any(str(m.get("content")).startswith("[Current handoff stage data]") for m in messages):
                answer = '{"decision":"finish"}'
            else:
                name, args = "lite_delegate", {"agent_id": self.agent, "objective": "Answer the question"}
        elif payload["model"] in (self.agent, getattr(self, "other_agent", None)):
            question = next(m["content"] for m in reversed(messages) if m["role"] == "user"
                            and not str(m["content"]).startswith("[Current handoff stage data]"))
            if "OVERFLOW_ASSIGNMENT" in question:
                return JSONResponse({"error": {"message": "Agent context length exceeded"}}, status_code=400)
            if not results:
                working_skill = self.skill if payload["model"] == self.agent else self.other_skill
                name, args = "view_skill", {"id": working_skill}
            elif len(results) == 1 and payload["model"] == self.agent:
                name = "agent_lookup"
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
                yield "data: " + json.dumps({"id": "route-test", "model": payload["model"],
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream")

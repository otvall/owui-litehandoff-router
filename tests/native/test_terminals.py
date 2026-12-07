"""Native terminal integration contracts on unchanged OWUI 0.13.3."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from lite_handoff_router.owui_adapter import OWUIAdapter


class NativeTerminalMetadataTest(unittest.TestCase):
    def test_native_card_roundtrip_selects_terminal_without_custom_metadata(self):
        from open_webui.models.models import ModelMeta
        from lite_handoff_router.terminals import terminal_binding

        from open_webui.utils import tools

        key = "machineId" if hasattr(tools, "get_machines") else "terminalId"
        meta = ModelMeta(**{key: "internal-analysis"}, capabilities={"terminal": True})
        saved = ModelMeta(**meta.model_dump()).model_dump()
        self.assertEqual(terminal_binding({"info": {"meta": saved}}), "internal-analysis")
        saved["capabilities"]["terminal"] = False
        self.assertIsNone(terminal_binding({"info": {"meta": saved}}))

    def test_workspace_model_roundtrip_preserves_optional_binding(self):
        from open_webui.models.models import ModelMeta

        value = {"toolIds": ["lookup"], "skillIds": ["guide"],
                 "capabilities": {"terminal": True},
                 "lite_handoff": {"terminal_id": "internal-analysis"}}
        meta = ModelMeta(**value)
        self.assertEqual(ModelMeta(**meta.model_dump()).model_dump()["lite_handoff"], value["lite_handoff"])
        self.assertEqual(meta.model_dump()["toolIds"], ["lookup"])


class NativeTerminalAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from starlette.requests import Request
        from open_webui.models.config import Config
        from open_webui.models.users import Users
        from open_webui.utils import tools

        suffix=uuid4().hex[:10]
        self.owner,self.one,self.two=[await Users.insert_new_user(n+suffix,n,n+suffix+"@terminal.test",role="user")
                                      for n in ("owner","one","two")]
        self.adapter=OWUIAdapter()
        self.app=FastAPI()
        self.app.state.redis=None
        self.request=Request({"type":"http","app":self.app,"headers":[(b"cookie",b"fixture=one")]})
        self.request.state.token=SimpleNamespace(credentials="session-one")
        self.identifier="terminal-"+suffix
        self.connection={"id":self.identifier,"url":"http://127.0.0.1/unused","enabled":True,
            "auth_type":"bearer","key":"server-key","config":{"access_grants":[{
                "principal_type":"user","principal_id":self.owner.id,"permission":"read"}]}}
        self.data={"id":self.identifier,"url":self.connection["url"],"specs":[
            {"name":n,"description":"Terminal operation","parameters":{"type":"object","properties":{}}}
            for n in ("run_command","read_file","display_file","read_user_terminal","send_user_terminal_input")]}
        self.data["openapi"] = {"paths": {"/command": {"post": {"operationId": "run_command",
                                                                "summary": "Run a terminal command"}}}}
        modern = hasattr(tools, "get_machines")
        self.servers_api = "get_machines" if modern else "get_terminal_servers"
        self.config_key = "machines.connections" if modern else "terminal_server.connections"
        prefix = "machine" if modern else "terminal"
        self.previous=await Config.get(self.config_key,[])
        await Config.upsert({self.config_key:[self.connection]})
        self.patches=[patch("open_webui.utils.tools." + self.servers_api,AsyncMock(side_effect=lambda r:[self.data])),
                      patch(f"open_webui.utils.tools.get_{prefix}_cwd",AsyncMock(return_value="/workspace")),
                      patch(f"open_webui.utils.tools.get_{prefix}_system_prompt",AsyncMock(return_value="TERMINAL_GUIDE"))]
        for p in self.patches: p.start()

    async def asyncTearDown(self):
        from open_webui.models.config import Config
        for p in reversed(self.patches): p.stop()
        await Config.upsert({self.config_key:self.previous})

    async def save(self):
        from open_webui.models.config import Config
        await Config.upsert({self.config_key:[self.connection]})

    async def load(self,actor=None,request=None,chat_id=None):
        actor=actor or self.one
        return await self.adapter.terminal_tools(request or self.request,self.identifier,self.owner,{
            "__user__":actor.model_dump(),"__metadata__":{"chat_id":chat_id or str(uuid4()),"message_id":"message"}})

    async def test_owner_acl_groups_and_server_only_specs(self):
        from open_webui.models.groups import Groups,GroupForm
        from open_webui.utils import tools

        for actor in (self.one,self.two):
            with self.assertRaisesRegex(ValueError,"denied"):
                await self.adapter.terminal_access(self.request,self.identifier,actor)
        group=await Groups.insert_new_group(self.owner.id,GroupForm(name="terminal-owners-"+self.identifier,description="fixture"))
        await Groups.add_users_to_group(group.id,[self.owner.id])
        self.connection["config"]["access_grants"]=[{"principal_type":"group","principal_id":group.id,"permission":"read"}]
        await self.save()
        loaded,prompt=await self.load()
        self.assertEqual(set(loaded),{"run_command","read_file","display_file"})
        self.assertEqual(prompt,"TERMINAL_GUIDE")
        self.assertIn("/workspace",loaded["run_command"]["spec"]["description"])
        prefix = "machine:" if hasattr(tools, "get_machines") else "terminal:"
        self.assertEqual(loaded["run_command"]["tool_id"], prefix + self.identifier)
        self.assertEqual(loaded["run_command"]["type"],"terminal")
        self.assertEqual(loaded["run_command"]["tool_labels"], {"name": "Run a terminal command"})
        self.assertNotIn("tool_labels", loaded["read_file"])
        self.assertEqual(set(loaded["display_file"]["spec"]["parameters"]["properties"]),
                         {"path", "page", "inline"})
        with patch.object(tools,"ENABLE_TOOL_SERVERS",False):
            with self.assertRaisesRegex(ValueError,"unavailable"):
                await self.load()
        self.connection["enabled"]=False
        await self.save()
        with self.assertRaisesRegex(ValueError,"unavailable"):
            await self.load()

    async def test_bound_terminal_tool_uses_native_http_transport(self):
        from aiohttp import web

        received = []

        async def run_command(request):
            received.append((request.headers["X-User-Id"], request.headers["X-Session-Id"],
                             await request.json()))
            return web.json_response({"output": "Fixture marker"})

        app = web.Application()
        app.router.add_post("/command", run_command)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            host, port = runner.addresses[0]
            self.connection["url"] = f"http://{host}:{port}"
            self.data["openapi"] = {"paths": {"/command": {"post": {
                "operationId": "run_command",
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object", "properties": {"command": {"type": "string"}},
                }}}},
            }}}}
            await self.save()
            chat_id = str(uuid4())
            loaded, _ = await self.load(chat_id=chat_id)
            result = await loaded["run_command"]["callable"](command="fixture")
            self.assertEqual(result[0], {"output": "Fixture marker"})
            self.assertEqual(received, [(self.one.id, chat_id, {"command": "fixture"})])
        finally:
            await runner.cleanup()

    async def test_template_machine_scope_uses_actor_child_chat_and_destination_model(self):
        from open_webui.utils import tools

        if not hasattr(tools, "get_machines"):
            self.assertEqual(self.config_key, "terminal_server.connections")
            return
        from open_webui.utils import machines

        identifier = machines.template_machine_id(self.identifier, "fixture")
        schema = {"paths": {"/command": {"post": {"operationId": "run_command", "summary": "Command"}}}}
        discover = AsyncMock(return_value=schema)
        execute = AsyncMock(return_value=({"stdout": "done"}, {}))
        for scope in ("chat", "model"):
            connection = AsyncMock(return_value=(self.connection, {"data": {"scope": scope}}))
            with (
                patch.object(machines, "template_connection", connection),
                patch.object(tools, "get_tool_server_data", discover),
                patch.object(tools, "execute_tool_server", execute),
            ):
                async def run(actor, model_id, chat_id):
                    loaded, _ = await self.adapter.terminal_tools(self.request, identifier, self.owner, {
                        "__user__": actor.model_dump(), "__model__": {"id": model_id},
                        "__metadata__": {"chat_id": chat_id, "model_id": "untrusted"},
                    })
                    await loaded["run_command"]["callable"]()

                first, second = str(uuid4()), str(uuid4())
                await asyncio.gather(run(self.one, "agent-a", first), run(self.two, "agent-b", second))
                actual = {call.kwargs["headers"]["X-User-Id"]: call.kwargs["headers"]
                          for call in execute.call_args_list[-2:]}
                for actor, model_id, chat_id in ((self.one, "agent-a", first), (self.two, "agent-b", second)):
                    self.assertEqual(actual[actor.id]["X-Terminal-Chat-Id"], chat_id)
                    self.assertEqual(actual[actor.id].get("X-Terminal-Model-Id"), model_id if scope == "model" else None)
                self.assertTrue(all(call.args == (self.owner, identifier) for call in connection.call_args_list))

    async def test_missing_specs_context_and_empty_permitted_set_fail(self):
        from open_webui.models.config import Config
        from open_webui.utils import tools

        with patch.object(tools,self.servers_api,AsyncMock(return_value=[])):
            with self.assertRaisesRegex(ValueError,"no available"):
                await self.load()
        self.data["specs"]=[s for s in self.data["specs"] if s["name"].endswith("user_terminal")]
        with self.assertRaisesRegex(ValueError,"no permitted"):
            await self.load()
        self.connection.update(server_type="orchestrator",policy_id="fixture")
        self.connection["config"]["contexts"]={"chat":False}
        await self.save()
        with self.assertRaisesRegex(ValueError,"chat context"):
            await self.load()
        self.connection["config"]["contexts"]={"chat":{"context_id":"chat_id"}}
        await self.save()
        with self.assertRaisesRegex(ValueError,"saved chat"):
            await self.load(chat_id="local:temporary")
        await Config.upsert({self.config_key:[]})
        with self.assertRaisesRegex(ValueError,"unavailable"):
            await self.load()

    async def test_actor_credentials_context_and_native_file_result(self):
        from starlette.requests import Request
        from open_webui.utils import tools
        from open_webui.utils import middleware

        modern = hasattr(middleware, "build_machine_file_tool_result")
        build_file_result = (middleware.build_machine_file_tool_result if modern
                             else middleware.build_terminal_file_tool_result)

        self.connection.update(server_type="orchestrator",policy_id="fixture")
        self.connection["config"]["contexts"]={"chat":{"context_id":"chat_id"}}
        self.connection["forward_cookies"]=True
        self.connection["headers"]={"x-user-id":"forged","X-Session-Id":"forged","X-Terminal-Context-Id":"forged"}
        seen=[]
        async def transport(**kwargs):
            seen.append(kwargs)
            return {"path":"/workspace/result.txt","exists":True},{}
        for auth in ("bearer","session","system_oauth","none"):
            self.connection["auth_type"]=auth
            await self.save()
            async def run(actor):
                request=Request({"type":"http","app":self.app,"headers":[(b"cookie",("fixture="+actor.id).encode())]})
                request.state.token=SimpleNamespace(credentials="session-"+actor.id)
                chat_id=str(uuid4())
                loaded,_=await self.load(actor,request,chat_id)
                await loaded["run_command"]["callable"](command="marker")
                result=await loaded["display_file"]["callable"](path="/workspace/result.txt",page=2)
                native_file=build_file_result("display_file",{},result,loaded["display_file"],{"chat_id":chat_id})
                self.assertEqual(native_file["machine_id" if modern else "terminal_id"],self.identifier)
                self.assertEqual(native_file["source"],"open_terminal")
                calls=[c for c in seen if c["headers"]["X-User-Id"]==actor.id][-2:]
                for call in calls:
                    self.assertEqual(call["headers"]["X-Session-Id"],chat_id)
                    self.assertEqual(call["headers"]["X-Terminal-Context-Id"],"chat:"+chat_id)
                    self.assertEqual(call["cookies"],{"fixture":actor.id})
                    expected={"bearer":"Bearer server-key","session":"Bearer session-"+actor.id,
                              "system_oauth":"Bearer oauth-"+actor.id,"none":None}[auth]
                    self.assertEqual(call["headers"].get("Authorization"),expected)
                self.assertNotIn("page",calls[-1]["params"])
            oauth=AsyncMock(side_effect=lambda r,u:{"access_token":"oauth-"+u.id})
            with patch.object(tools,"execute_tool_server",side_effect=transport), patch.object(tools,"get_system_oauth_token",oauth):
                await asyncio.gather(run(self.one),run(self.two))
                self.assertTrue(all(args.args[1].id in {self.one.id,self.two.id} for args in oauth.call_args_list))
        for actor in (self.one,self.two):
            with self.assertRaisesRegex(ValueError,"denied"):
                await self.adapter.terminal_access(self.request,self.identifier,actor)

    async def test_missing_auth_revocation_and_removed_operation_block_transport(self):
        from open_webui.utils import tools

        self.connection["auth_type"]="session"
        await self.save()
        del self.request.state.token
        with self.assertRaisesRegex(ValueError,"session authorization"):
            await self.load()
        self.connection["auth_type"]="system_oauth"
        await self.save()
        with patch.object(tools,"get_system_oauth_token",AsyncMock(return_value=None)):
            with self.assertRaisesRegex(ValueError,"OAuth authorization"):
                await self.load()
        self.connection["auth_type"]="none"
        await self.save()
        loaded,_=await self.load()
        transport=AsyncMock()
        with patch.object(tools,"execute_tool_server",transport):
            self.data["specs"]=[s for s in self.data["specs"] if s["name"]!="run_command"]
            with self.assertRaisesRegex(ValueError,"no longer available"):
                await loaded["run_command"]["callable"]()
            self.connection["config"]["access_grants"]=[]
            await self.save()
            with self.assertRaisesRegex(ValueError,"denied"):
                await loaded["read_file"]["callable"]()
            transport.assert_not_awaited()

    async def prepare_agent(self,identifier=None,chat_id=None):
        from open_webui.models.models import Models,ModelForm
        from open_webui.models.access_grants import AccessGrants
        from lite_handoff_router.model_execution import prepare_model
        from lite_handoff_router.runtime import begin

        identifier=identifier or "agent-"+uuid4().hex[:12]
        form=ModelForm(id=identifier,name=identifier,params={"system":"AGENT_PROMPT"},
                       meta={"lite_handoff":{"terminal_id":self.identifier}})
        row=await Models.insert_new_model(form,self.owner.id)
        await AccessGrants.grant_access("model",identifier,"user",self.one.id,"read")
        self.app.state.MODELS={identifier:{"id":identifier,"owned_by":"openai","info":row.model_dump()}}
        metadata={"chat_id":chat_id or str(uuid4()),"message_id":"message"}
        body={"model":"router","messages":[{"role":"user","content":"test"}]}
        state=begin(self.request,body,metadata,self.one.id,{},[],[],[])
        result=await prepare_model(self.adapter,self.request,body,self.one,metadata,state,"llm",{},target=identifier)
        return identifier,form,result

    async def test_native_refresh_preserves_terminal_scope_and_actor(self):
        from open_webui.models.models import Models
        from open_webui.utils import tools

        identifier,form,(draft,loaded)=await self.prepare_agent()
        refreshed=await self.adapter.refresh(loaded["run_command"]["callable"],{
            "__user__":self.owner.model_dump(),"__metadata__":{"chat_id":"foreign","terminal_id":"other"}})
        transport=AsyncMock(return_value=({"stdout":"done"},{}))
        with patch.object(tools,"execute_tool_server",transport):
            await refreshed(command="marker")
            self.assertEqual(transport.call_args.kwargs["headers"]["X-User-Id"],self.one.id)
            self.assertEqual(transport.call_args.kwargs["headers"]["X-Session-Id"],draft["metadata"]["chat_id"])
            form.meta.lite_handoff={"terminal_id":"other"}
            await Models.update_model_by_id(identifier,form,user_id=self.owner.id)
            with self.assertRaisesRegex(ValueError,"detached"):
                await refreshed(command="must-not-execute")
            self.assertEqual(transport.await_count,1)

    async def test_cancel_terminal_wait_does_not_retry_or_stop_shared_backend(self):
        from open_webui.utils import tools

        _,_,(_,loaded)=await self.prepare_agent()
        started,waiting,cancelled=asyncio.Event(),asyncio.Event(),asyncio.Event()
        async def transport(**kwargs):
            started.set()
            try:
                await waiting.wait()
                return ({"stdout":"late"},{})
            finally:
                cancelled.set()
        transport_mock=AsyncMock(side_effect=transport)
        with patch.object(tools,"execute_tool_server",transport_mock):
            task=asyncio.create_task(loaded["run_command"]["callable"](command="pending"))
            await asyncio.wait_for(started.wait(),2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
            self.assertTrue(cancelled.is_set())
            waiting.set()
            await asyncio.sleep(0)
            self.assertEqual(transport_mock.await_count,1)
            self.assertEqual(await self.adapter.terminal_access(self.request,self.identifier,self.owner),self.connection)

    async def test_native_worker_binding_uses_child_chat_and_own_model(self):
        from starlette.requests import Request
        from open_webui.models.chats import Chats,ChatForm
        from open_webui.models.models import Models,ModelForm
        from open_webui.models.skills import Skills,SkillForm
        from open_webui.models.access_grants import AccessGrants
        from open_webui.models.config import Config
        from open_webui.utils import tools
        from lite_handoff_router.background import TICKET, pending_assignments, prepare_background_worker
        from lite_handoff_router.model_execution import prepare_model
        from lite_handoff_router.runtime import begin,SCOPE_KEY

        router,a,b,c=["terminal-"+uuid4().hex[:12] for _ in range(4)]
        other=deepcopy(self.connection)
        other["id"]+="-other"
        await Config.upsert({self.config_key:[self.connection,other]})
        async def model(identifier,binding=None):
            meta={"lite_handoff":{"terminal_id":binding}} if binding else {}
            row=await Models.insert_new_model(ModelForm(id=identifier,name=identifier,
                params={"system":"MODEL_"+identifier},meta=meta),self.owner.id)
            await AccessGrants.grant_access("model",identifier,"user",self.one.id,"read")
            self.app.state.MODELS[identifier]={"id":identifier,"owned_by":"openai","info":row.model_dump()}
        self.app.state.MODELS={}
        await model(router)
        await model(a,self.identifier)
        await model(b,other["id"])
        await model(c)
        skill_id="terminal-route-"+uuid4().hex[:12]
        await Skills.insert_new_skill(self.owner.id,SkillForm(id=skill_id,name=skill_id,
            files=[{"path":"SKILL.md","content":"# Terminal agent routing"}]))
        parent,message=str(uuid4()),str(uuid4())
        assignments = [(uuid4().hex, agent) for agent in (a, b, c, a)]
        calls = [{"id": call_id, "name": "delegate_task", "arguments": {"agent_id": agent}}
                 for call_id, agent in assignments]
        await Chats.insert_new_chat(parent, self.one.id, ChatForm(chat={"title": "Terminal native parent"}),
                                    internal_meta={"lite_background_calls": {message: self.adapter.seal_background(
                                        "lite_background_calls", self.one.id, parent, message, calls)}})
        seen=[]
        async def transport(**kwargs):
            seen.append(kwargs)
            return ({"stdout":"done"},{})
        async def worker(call_id, agent):
            child,mid,ticket=str(uuid4()),str(uuid4()),uuid4().hex
            await Chats.insert_new_chat(child,self.one.id,ChatForm(chat={"title":"Terminal child", "models": [router],
                "history":{"currentId":mid,"messages":{}}}),internal_meta={"internal":True,"type":"subagent",
                "mode":"background","delegation_id":ticket,"parent_chat_id":parent,"parent_message_id":message})
            request=Request({"type":"http","app":self.app,"headers":[]})
            request.state.internal=True
            request.state.chat_context={TICKET:ticket}
            pending_assignments(request)[ticket]={"user_id":self.one.id,"parent_chat_id":parent,"parent_message_id":message,
                "router_id":router,"agent_id":agent,"registry_entry":{"skill_id":skill_id},
                "model_id":router,"call_id":call_id,"context_policy":{},"routing_skill_id":""}
            metadata={"chat_id":child,"message_id":mid,"terminal_id":"parent-selection"}
            body={"model":router,"messages":[{"role":"user","content":"Own task"}]}
            try:
                saved = await self.adapter.child(child, self.one)
                self.assertTrue(await prepare_background_worker(self.adapter, request, body, metadata,
                                                                self.one, router, saved))
                draft,loaded=await prepare_model(self.adapter,request,body,self.one,metadata,
                    request.scope[SCOPE_KEY],"unused",{},target=agent)
                if agent==c:
                    self.assertNotIn("run_command",loaded)
                    self.assertNotIn("terminal_id",draft["metadata"])
                else:
                    await loaded["run_command"]["callable"](command=agent)
                return child
            finally:
                pending_assignments(request).pop(ticket,None)
        servers=AsyncMock(return_value=[self.data,{**self.data,"id":other["id"]}])
        with patch.object(tools,self.servers_api,servers),patch.object(tools,"execute_tool_server",side_effect=transport):
            children=await asyncio.gather(*(worker(call_id, agent) for call_id, agent in assignments))
            self.assertEqual({s["headers"]["X-Session-Id"] for s in seen},{children[0],children[1],children[3]})
            self.assertEqual(len(set(children)),4)
            # Final handoff uses its own binding and the parent chat, independent of workers.
            request=Request({"type":"http","app":self.app,"headers":[]})
            metadata={"chat_id":parent,"message_id":message}
            body={"model":router,"messages":[{"role":"user","content":"Finish"}]}
            state=begin(request,body,metadata,self.one.id,{},[],[],[])
            _,loaded=await prepare_model(self.adapter,request,body,self.one,metadata,state,"unused",{},target=b)
            await loaded["run_command"]["callable"](command="final")
            self.assertEqual(seen[-1]["headers"]["X-Session-Id"],parent)

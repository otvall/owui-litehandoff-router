"""Native boundary checks; full execution is covered by Docker acceptance."""

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4

from lite_handoff_router.owui_adapter import OWUIAdapter


class NativeParallelTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_contracts_and_no_other_runtime_native_imports(self):
        from open_webui.utils.subagents import delegate
        from open_webui.models.chats import Chats
        from open_webui.tasks import stop_task

        for operation in (delegate, Chats.get_internal_chat_ids_by_parent_id,
                          Chats.get_message_by_id_and_message_id, stop_task):
            self.assertTrue(inspect.iscoroutinefunction(operation))
        from open_webui.env import VERSION

        if VERSION == '0.13.3':
            self.assertIn('background', inspect.signature(delegate).parameters)
        elif VERSION == '0.13.5':
            self.assertNotIn('background', inspect.signature(delegate).parameters)
        root=Path(__file__).resolve().parents[2]/'src/lite_handoff_router'
        for path in root.rglob('*.py'):
            # authoring.py belongs to the separate Skill-author Tool, not the
            # Router/Preparation runtime and its adapter boundary.
            if path.name in {'owui_adapter.py', 'authoring.py'}:
                continue
            tree=ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node,ast.ImportFrom):
                    self.assertFalse((node.module or '').startswith('open_webui'),str(path))

    async def test_saved_chat_and_subagent_capability_are_checked_natively(self):
        from open_webui.models.chats import Chats, ChatForm
        from open_webui.models.users import Users
        from open_webui.models.config import Config

        adapter=OWUIAdapter()
        suffix=uuid4().hex
        user=await Users.insert_new_user('parallel-'+suffix,'Parallel native',suffix+'@example.test',role='user')
        cid,mid=str(uuid4()),str(uuid4())
        await Chats.insert_new_chat(cid,user.id,ChatForm(chat={'history':{'currentId':mid,
            'messages':{mid:{'id':mid,'role':'assistant','content':'','done':False}}}}))
        before=await Config.get('subagents.enable',False)
        try:
            await Config.upsert({'subagents.enable':True})
            metadata={'chat_id':cid,'message_id':mid,'params':{'tool_approval_mode':'full'}}
            self.assertIsNone(await adapter.parallel_reason(None,metadata,user))
            self.assertIn('saved chat',await adapter.parallel_reason(None,{'chat_id':'local:temp'},user))
            self.assertIsNone(await adapter.parallel_reason(None,{**metadata,'params':{'tool_approval_mode':'ask'}},user))
            await Config.upsert({'subagents.enable':False})
            self.assertIn('subagents.enable',await adapter.parallel_reason(None,metadata,user))
        finally:
            await Config.upsert({'subagents.enable':before})

    async def test_0135_subagent_permission_is_rechecked(self):
        from copy import deepcopy
        from open_webui.config import DEFAULT_CONFIG
        from open_webui.env import VERSION
        from open_webui.models.chats import ChatForm, Chats
        from open_webui.models.config import Config
        from open_webui.models.users import Users

        if VERSION != "0.13.5":
            return

        suffix = uuid4().hex
        user = await Users.insert_new_user(suffix, "Sub-agent permission", suffix + "@example.test", role="user")
        chat_id, message_id = str(uuid4()), str(uuid4())
        await Chats.insert_new_chat(chat_id, user.id, ChatForm(chat={"history": {
            "currentId": message_id, "messages": {message_id: {
                "id": message_id, "role": "assistant", "content": "", "done": False,
            }},
        }}))
        metadata = {"chat_id": chat_id, "message_id": message_id}
        previous = await Config.get_many("subagents.enable", "user.permissions")
        permissions = deepcopy(DEFAULT_CONFIG["user.permissions"])
        adapter = OWUIAdapter()
        try:
            permissions["features"]["subagents"] = True
            await Config.upsert({"subagents.enable": True, "user.permissions": permissions})
            self.assertIsNone(await adapter.parallel_reason(None, metadata, user))
            permissions["features"]["subagents"] = False
            await Config.upsert({"user.permissions": permissions})
            self.assertIn("permission", await adapter.parallel_reason(None, metadata, user))
        finally:
            await Config.upsert(previous)

    async def test_internal_chats_stay_hidden_from_native_folder_queries(self):
        from open_webui.models.chats import Chats, ChatForm
        from open_webui.models.folders import Folders, FolderForm
        from open_webui.models.users import Users

        suffix=uuid4().hex
        user=await Users.insert_new_user('folder-'+suffix,'Folder native',suffix+'@example.test',role='user')
        folder=await Folders.insert_new_folder(user.id,FolderForm(name='Parallel inspection'))
        parent_id,child_id=str(uuid4()),str(uuid4())
        await Chats.insert_new_chat(parent_id,user.id,ChatForm(chat={'title':'Main'},folder_id=folder.id))
        await Chats.insert_new_chat(child_id,user.id,ChatForm(chat={'title':'Internal task'},folder_id=folder.id),
            internal_meta={'internal':True,'type':'subagent','parent_chat_id':parent_id})
        self.assertEqual([c.id for c in await Chats.get_chats_by_folder_ids_and_user_id([folder.id],user.id)],[parent_id])
        self.assertEqual(await Chats.count_all_chats_by_folder_id(folder.id),1)
        self.assertTrue((await Chats.get_accessible_chat_by_id(child_id,user)).meta['internal'])
        self.assertEqual([c.id for c in await Chats.get_chats_by_folder_ids_and_user_id([folder.id],user.id)],[parent_id])

    async def test_saved_chat_builtin_dispatches_in_background_on_0135(self):
        import asyncio
        import json
        from fastapi import FastAPI, Request
        from open_webui.env import VERSION
        from open_webui.models.auths import Auths
        from open_webui.models.chats import ChatForm, Chats
        from open_webui.utils.subagents import delegate

        if VERSION != "0.13.5":
            return

        app = FastAPI()
        app.state.redis = None
        request = Request({"type": "http", "app": app, "headers": []})
        parent, reply = str(uuid4()), str(uuid4())
        user = await Auths.insert_new_auth(parent + "@example.test", "unused", "Probe", role="admin")
        await Chats.insert_new_chat(parent, user.id, ChatForm(chat={"models": ["probe"],
            "history": {"currentId": reply, "messages": {reply: {"id": reply, "model": "probe",
                "role": "assistant", "done": True, "content": "Started"}}}}))
        released = asyncio.Event()
        reports = asyncio.Queue()

        async def handler(child_request, body, user):
            if body["chat_id"] == parent:
                await Chats.upsert_message_to_chat_by_id_and_message_id(parent, body["id"], {"done": True})
                reports.put_nowait(body["user_message"])
            else:
                await released.wait()
                await Chats.upsert_message_to_chat_by_id_and_message_id(
                    body["chat_id"], body["id"], {"content": "Synthetic child result", "done": True})

        app.state.CHAT_COMPLETION_HANDLER = handler
        try:
            dispatch = json.loads(await asyncio.wait_for(delegate(
                "Synthetic probe", "", request=request, user_data=user.model_dump(),
                metadata={"model_id": "probe"}, parent_chat_id=parent, parent_message_id=reply,
            ), timeout=8))
            self.assertEqual(dispatch["status"], "dispatched")
            self.assertTrue(reports.empty())
            released.set()
            report = await asyncio.wait_for(reports.get(), timeout=8)
            self.assertEqual(report["role"], "user")
            self.assertEqual(report["meta"]["type"], "subagent")
            self.assertEqual(report["meta"]["subagent_chat_id"], dispatch["subagent_chat_id"])
        finally:
            released.set()

    async def test_background_records_survive_a_fresh_adapter_and_reject_a_chat_copy(self):
        from open_webui.models.chats import ChatForm, Chats
        from open_webui.models.users import Users
        from lite_handoff_router.background_storage import CALLS

        user_id, chat_id, copy_id, reply_id = (str(uuid4()) for _ in range(4))
        user = await Users.insert_new_user(user_id, "Background owner", user_id + "@example.test", role="user")
        form = ChatForm(chat={"history": {"currentId": reply_id, "messages": {reply_id: {
            "id": reply_id, "role": "assistant", "content": "", "done": False,
        }}}})
        await Chats.insert_new_chat(chat_id, user.id, form)
        call = {"id": "call-original", "name": "delegate_task", "generation": 1,
                "arguments": {"agent_id": "worker", "task": "Synthetic probe"}}
        await OWUIAdapter().attest_background_calls(user, {
            "chat_id": chat_id, "message_id": reply_id, "generation": 1, "audit": [call],
        })

        reader = OWUIAdapter()
        saved = await reader.child(chat_id, user)
        self.assertEqual(reader.background_record(saved["meta"], CALLS, user.id, chat_id, reply_id), [call])
        await Chats.insert_new_chat(copy_id, user.id, form, internal_meta=saved["meta"])
        copied = await reader.child(copy_id, user)
        self.assertIsNone(reader.background_record(copied["meta"], CALLS, user.id, copy_id, reply_id))

    async def test_saved_legacy_source_links_to_the_readable_child_without_generating(self):
        from open_webui.models.chats import ChatForm, Chats
        from open_webui.models.users import Users
        from open_webui.tasks import list_task_ids_by_item_id

        user_id, parent, child, reply, child_reply = (str(uuid4()) for _ in range(5))
        user = await Users.insert_new_user(user_id, "History reader", user_id + "@example.test", role="user")
        url = "/c/" + child
        source = {
            "source": {"name": "1. analyst", "url": url},
            "document": ["[Открыть выполнение](" + url + ")"],
            "metadata": [{"source": url, "name": "1. analyst"}],
        }
        await Chats.insert_new_chat(parent, user.id, ChatForm(chat={
            "history": {"currentId": reply, "messages": {reply: {
                "id": reply, "role": "assistant", "content": "Saved parent response", "done": True,
                "sources": [source],
            }}},
        }))
        await Chats.insert_new_chat(child, user.id, ChatForm(chat={
            "history": {"currentId": child_reply, "messages": {child_reply: {
                "id": child_reply, "role": "assistant", "content": "Saved child response", "done": True,
            }}},
        }), internal_meta={
            "internal": True, "type": "subagent", "mode": "foreground",
            "parent_chat_id": parent, "parent_message_id": reply,
            "lite_parallel": {"parent_message_id": reply, "message_id": child_reply},
        })
        adapter = OWUIAdapter()
        parent_message = await adapter.child_message(parent, reply, user)
        self.assertEqual(parent_message["sources"], [source])
        linked_id = parent_message["sources"][0]["source"]["url"].removeprefix("/c/")
        self.assertIn(linked_id, await adapter.children(parent, user))
        self.assertEqual((await adapter.child_message(linked_id, child_reply, user))["content"], "Saved child response")
        outsider_id = str(uuid4())
        outsider = await Users.insert_new_user(
            outsider_id, "Other reader", outsider_id + "@example.test", role="user")
        self.assertIsNone(await adapter.child_message(linked_id, child_reply, outsider))
        for chat_id in (parent, linked_id):
            self.assertFalse(await list_task_ids_by_item_id(None, chat_id))

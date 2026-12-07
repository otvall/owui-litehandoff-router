from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from lite_handoff_router.background import BINDING, TICKET, background_results, pending_assignments, prepare_background_worker
from lite_handoff_router.background_storage import BackgroundStorage, CALLS
from lite_handoff_router.entrypoints import router_preparation


class BackgroundBindingTest(BackgroundStorage, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = SimpleNamespace(state=SimpleNamespace())
        self.user = SimpleNamespace(id="actor")
        self.child_rows = {
            name: {"user_id": "actor", "chat": {"models": ["worker"], "history": {"currentId": "initial"}}, "meta": {
                "internal": True, "type": "subagent", "mode": "background",
                "parent_chat_id": "parent", "parent_message_id": "reply",
                "delegation_id": name,
            }}
            for name in ("child-a", "child-b")
        }
        self.allowed = True
        self.entry = {
            "user_id": "actor", "router_id": "router", "model_id": "worker", "agent_id": "agent",
            "parent_chat_id": "parent", "parent_message_id": "reply", "call_id": "call",
            "registry_entry": {"skill_id": "routing"}, "routing_skill_id": "", "context_policy": {},
        }
        self.calls = [
            {"id": call_id, "name": "delegate_task", "arguments": {"agent_id": "agent"}}
            for call_id in ("call", "call-b")
        ]
        self.parent = {"user_id": "actor", "meta": {CALLS: {
            "reply": self.seal_background(CALLS, "actor", "parent", "reply", self.calls),
        }}}

    def background_secret(self):
        return "stable-test-secret"

    async def child(self, chat_id, user):
        return deepcopy(self.parent if chat_id == "parent" else self.child_rows.get(chat_id))

    async def children(self, parent_id, user):
        return list(reversed(self.child_rows))

    async def bind_background_child(self, chat_id, user, entry):
        self.child_rows[chat_id]["meta"][BINDING] = self.seal_background(
            BINDING, user.id, chat_id, entry["reply_id"], entry)

    async def model(self, request, model_id, user):
        if not self.allowed:
            raise ValueError("Access revoked")
        return {}

    async def owner(self, model):
        return self.user

    async def skill(self, skill_id, owner):
        return {}

    def request(self, ticket=None):
        return SimpleNamespace(app=self.app, scope={}, state=SimpleNamespace(
            internal=ticket is not None, chat_context={TICKET: ticket} if ticket else {}))

    async def prepare(self, request, chat_id, user=None):
        return await prepare_background_worker(self, request, {"model": "worker"},
                                               {"chat_id": chat_id, "message_id": "initial"},
                                               user or self.user, "worker", await self.child(chat_id, user))

    async def test_distinct_calls_bind_before_dispatch_returns_and_resume_in_new_request(self):
        a, b = self.request("a"), self.request("b")
        pending_assignments(a).update(a=self.entry, b={**self.entry, "call_id": "call-b"})
        await self.prepare(a, "child-a")
        await self.prepare(b, "child-b")
        self.app = SimpleNamespace(state=SimpleNamespace())
        resumed = await self.prepare(self.request(), "child-b")
        self.assertEqual(resumed["active_agent"], "agent")
        self.assertEqual(self.child_rows["child-b"]["meta"][BINDING]["value"]["call_id"], "call-b")
        self.assertFalse(pending_assignments(a))

    async def test_unbound_native_child_cannot_run_public_router(self):
        adapter = SimpleNamespace(user=AsyncMock(return_value=self.user), child=self.child)
        with patch.object(router_preparation, "OWUIAdapter", return_value=adapter):
            with self.assertRaisesRegex(ValueError, "authorized Lite dispatch"):
                await router_preparation.Filter().inlet(
                    {"model": "router"}, self.request(), {"id": self.user.id},
                    {"chat_id": "child-a", "message_id": "initial"},
                )

    async def test_rejects_wrong_actor_copied_binding_and_revoked_agent(self):
        origin = self.request("a")
        pending_assignments(origin)["a"] = self.entry
        with self.assertRaisesRegex(ValueError, "authorized"):
            await self.prepare(origin, "child-a", SimpleNamespace(id="other"))
        await self.prepare(origin, "child-a")
        self.child_rows["child-b"]["meta"][BINDING] = self.child_rows["child-a"]["meta"][BINDING]
        with self.assertRaisesRegex(ValueError, "no verified binding"):
            await self.prepare(self.request(), "child-b")
        self.allowed = False
        with self.assertRaisesRegex(ValueError, "revoked"):
            await self.prepare(self.request(), "child-a")

    async def test_results_require_every_original_call_and_preserve_dispatch_order(self):
        links = {call_id: {"chat_id": child_id, "delegation_id": child_id}
                 for call_id, child_id in (("call", "child-a"), ("call-b", "child-b"))}
        for index, (call_id, link) in enumerate(links.items()):
            entry = {
                **self.entry, **link, "call_id": call_id, "reply_id": "initial",
                "outcome": {"status": "completed", "result": ["first full result", "second full result"][index],
                            "files": []},
            }
            await self.bind_background_child(link["chat_id"], self.user, entry)
        self.child_rows["child-b"]["chat"]["history"]["currentId"] = "later"
        replies = {
            ("child-a", "initial"): {"done": True, "content": "edited first result"},
            ("child-b", "initial"): {"done": True, "content": "second full result"},
            ("child-b", "later"): {"done": True, "content": "unrelated later message"},
        }
        self.child_message = AsyncMock(side_effect=lambda chat_id, reply_id, user: replies.get((chat_id, reply_id)))
        calls = self.calls
        results = await background_results(self, self.user, self.entry, calls, links)
        self.assertEqual([item["result"] for item in results], ["first full result", "second full result"])
        binding = self.background_binding(self.child_rows["child-b"]["meta"], self.user.id, "child-b")
        await self.bind_background_child("child-b", self.user, {**binding, "outcome": None})
        replies[("child-b", "initial")]["error"] = {"content": "Agent B failed"}
        results = await background_results(self, self.user, self.entry, calls, links)
        self.assertEqual([item["status"] for item in results], ["completed", "failed"])
        self.assertEqual(results[1]["error"], "Agent B failed")

    def test_group_signature_binds_actor_chat_message_type_and_call(self):
        envelope = self.parent["meta"][CALLS]["reply"]
        args = (CALLS, "actor", "parent", "reply")
        self.assertEqual(self.open_background(envelope, *args), self.calls)
        for index, wrong in enumerate((BINDING, "other-actor", "cloned-chat", "other-reply")):
            changed = list(args)
            changed[index] = wrong
            self.assertIsNone(self.open_background(envelope, *changed))
        altered = deepcopy(envelope)
        altered["value"][0]["id"] = "different-call"
        self.assertIsNone(self.open_background(altered, *args))
        self.assertIsNone(self.background_record({CALLS: {"reply": self.calls}}, *args))

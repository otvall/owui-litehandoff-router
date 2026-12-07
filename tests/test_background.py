from copy import deepcopy
from types import SimpleNamespace
import unittest

from lite_handoff_router.background import BINDING, TICKET, background_results, pending_assignments, prepare_background_worker


class BackgroundBindingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = SimpleNamespace(state=SimpleNamespace())
        self.user = SimpleNamespace(id="actor")
        self.child_rows = {
            name: {"user_id": "actor", "chat": {"history": {"currentId": "initial"}}, "meta": {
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

    async def child(self, chat_id, user):
        return deepcopy(self.child_rows.get(chat_id))

    async def children(self, parent_id, user):
        return list(reversed(self.child_rows))

    async def bind_background_child(self, chat_id, user, entry):
        self.child_rows[chat_id]["meta"][BINDING] = deepcopy(entry)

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
                                               {"chat_id": chat_id, "message_id": "initial"}, user or self.user, "worker")

    async def test_distinct_calls_bind_before_dispatch_returns_and_resume_in_new_request(self):
        a, b = self.request("a"), self.request("b")
        pending_assignments(a).update(a=self.entry, b={**self.entry, "call_id": "call-b"})
        await self.prepare(a, "child-a")
        await self.prepare(b, "child-b")
        resumed = await self.prepare(self.request(), "child-b")
        self.assertEqual(resumed["active_agent"], "agent")
        self.assertEqual(self.child_rows["child-b"]["meta"][BINDING]["call_id"], "call-b")
        self.assertFalse(pending_assignments(a))

    async def test_rejects_wrong_actor_copied_binding_and_revoked_agent(self):
        origin = self.request("a")
        pending_assignments(origin)["a"] = self.entry
        with self.assertRaisesRegex(ValueError, "authorized"):
            await self.prepare(origin, "child-a", SimpleNamespace(id="other"))
        await self.prepare(origin, "child-a")
        self.child_rows["child-b"]["meta"][BINDING] = self.child_rows["child-a"]["meta"][BINDING]
        with self.assertRaisesRegex(ValueError, "another chat"):
            await self.prepare(self.request(), "child-b")
        self.allowed = False
        with self.assertRaisesRegex(ValueError, "revoked"):
            await self.prepare(self.request(), "child-a")

    async def test_results_require_every_original_call_and_preserve_dispatch_order(self):
        group = {**self.entry, "call_ids": ["call", "call-b"], "task": "forecast"}
        first = {**group, "outcome": {"text": "first full result", "files": []}}
        second = {**group, "call_id": "call-b", "outcome": {"text": "second full result", "files": []}}
        self.child_rows["child-b"]["meta"][BINDING] = second
        self.assertIsNone(await background_results(self, self.user, group))
        self.child_rows["child-a"]["meta"][BINDING] = first
        results = await background_results(self, self.user, group)
        self.assertEqual([item["result"] for item in results], ["first full result", "second full result"])
        self.child_rows["child-a"]["meta"][BINDING] = {**first, "parent_message_id": "other-reply"}
        self.assertIsNone(await background_results(self, self.user, group))

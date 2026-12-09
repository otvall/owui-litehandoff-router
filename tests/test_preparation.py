import copy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lite_handoff_router.entrypoints import router_preparation

from lite_handoff_router.registry import discover
from lite_handoff_router.runtime import begin, require


class Directory:
    async def chat_skill_ids(self, body):
        return body.get("skill_ids") or []

    async def user(self, user_id):
        return SimpleNamespace(id=user_id)

    async def owner(self, model):
        return SimpleNamespace(id="owner", model_dump=lambda: {"id": "owner", "role": "user"})

    async def model(self, request, model_id, user):
        return request.app.state.MODELS[model_id]

    async def skill(self, skill_id, user):
        return {"name": "Routing", "description": "Purpose", "id": skill_id}


class PreparationTest(unittest.IsolatedAsyncioTestCase):
    def test_handoff_limit_settings(self):
        valves = router_preparation.Filter.Valves
        self.assertEqual(valves().max_handoffs_per_turn, 1)
        for value in (1, 5, "5"):
            self.assertEqual(valves(max_handoffs_per_turn=value).max_handoffs_per_turn, int(value))
        for value in (0, -1, 1.5, True, False):
            with self.subTest(value=value), self.assertRaises(ValueError):
                valves(max_handoffs_per_turn=value)

    async def test_chat_skill_selection_is_snapshotted_before_body_cleanup(self):
        request = SimpleNamespace(scope={}, state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(MODELS={})))
        with patch.object(router_preparation, "OWUIAdapter", return_value=Directory()), \
             patch.object(router_preparation, "discover", return_value=({}, [])):
            instance = router_preparation.Filter()
            body = {"model": "router", "messages": [], "skill_ids": ["chat-guide"],
                    "metadata": {"skill_ids": ["forged"], "available_skills": ["forged"]}}
            await instance.inlet(body, request, {"id": "u"})
            state = require(request, body["metadata"], "u")
            self.assertEqual(state["chat_skill_ids"], ["chat-guide"])
            self.assertNotIn("skill_ids", body)
            body["metadata"]["skill_ids"] = ["other"]
            self.assertEqual(state["chat_skill_ids"], ["chat-guide"])
            await instance.inlet({"model": "router", "messages": []}, request, {"id": "u"})
            self.assertEqual(request.scope["lite_handoff_router"]["chat_skill_ids"], [])

    async def test_filter_reads_administrative_valves_each_request(self):
        request = SimpleNamespace(scope={}, state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(MODELS={
            "router": {"pipe": {"id": "router-pipe"}}, "agent-a": {"id": "agent-a"},
        })))
        instance = router_preparation.Filter()
        with patch.object(router_preparation, "OWUIAdapter", return_value=Directory()), \
             patch.object(router_preparation, "AGENTS", {"agent-a": "route-a"}):
            instance.valves.max_handoffs_per_turn = 5
            body = {"model": "router", "messages": [], "base_tool_ids": ["client"],
                    "max_handoffs_per_turn": 99, "metadata": {"max_handoffs_per_turn": 98}}
            await instance.inlet(body, request, {"id": "u"})
            self.assertEqual(require(request, body["metadata"], "u")["max_handoffs_per_turn"], 5)
            self.assertNotIn("max_handoffs_per_turn", body)
            self.assertNotIn("max_handoffs_per_turn", body["metadata"])
            self.assertEqual(require(request, body["metadata"], "u")["base_tool_ids"], [])
            instance.valves.base_skill_ids = ["new-base"]
            instance.valves.tool_result_history_limit = 2
            next_body = {"model": "router", "messages": [], "context_policy": {"tool_result_history_limit": 99},
                         "metadata": {"message_id": "next", "context_policy": {"tool_result_history_limit": 99}}}
            await instance.inlet(next_body, request, {"id": "u"})
            self.assertEqual(require(request, next_body["metadata"], "u")["base_skill_ids"], ["new-base"])
            self.assertEqual(require(request, next_body["metadata"], "u")["context_policy"]["tool_result_history_limit"], 2)
            instance.valves.tool_result_history_limit = 5
            self.assertEqual(require(request, next_body["metadata"], "u")["context_policy"]["tool_result_history_limit"], 2)

    async def test_snapshot_and_new_message_valves(self):
        request = SimpleNamespace(scope={}, app=SimpleNamespace(state=SimpleNamespace(MODELS={
            "router": {"pipe": {"id": "router-pipe"}}, "agent-a": {"id": "agent-a"},
        })))
        registry, _ = await discover(Directory(), request, SimpleNamespace(id="u"), {"agent-a": "route-a"}, "router")
        metadata = {"chat_id": "chat", "message_id": "first"}
        body = {"model": "router", "messages": [{"role": "user", "content": "one"}]}
        state = begin(request, body, metadata, "u", registry, [], ["delegate"], [])
        self.assertEqual(state["registry"]["agent-a"]["skill_id"], "route-a")
        self.assertEqual(require(request, metadata, "u")["base_tool_ids"], ["delegate"])
        old_metadata = copy.deepcopy(metadata)
        state["source"][0]["content"] = "copy"
        self.assertEqual(body["messages"][0]["content"], "one")
        metadata["message_id"] = "second"
        begin(request, body, metadata, "u", registry, [], ["delegate", "new-tool"], ["base"])
        self.assertEqual(require(request, metadata, "u")["base_skill_ids"], ["base"])
        with self.assertRaisesRegex(ValueError, "stale"):
            require(request, old_metadata, "u")
        with self.assertRaisesRegex(ValueError, "stale"):
            require(SimpleNamespace(scope={}), metadata, "u")
        with self.assertRaisesRegex(ValueError, "stale"):
            require(request, metadata, "other-user")

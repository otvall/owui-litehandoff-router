import asyncio
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from lite_handoff_router.entrypoints import router_preparation
from lite_handoff_router.model_execution import prepare_model, WORKER_PROMPT
from lite_handoff_router.observation import observe_response
from lite_handoff_router.parallel import background_tool, downstream_data
from lite_handoff_router.parallel_state import handoff_barrier
from lite_handoff_router.runtime import begin
from tests.test_preparation import Directory
from tests.test_protocol import call
from tests.test_router import Adapter, User


class ParallelExecutionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = User()
        self.request = SimpleNamespace(scope={}, state=SimpleNamespace(),
            app=SimpleNamespace(state=SimpleNamespace(MODELS={
                "llm": {"owned_by": "openai"}, "a": {"owned_by": "openai"}, "b": {"owned_by": "openai"},
            })))
        self.metadata = {"chat_id": "parent", "message_id": "answer", "files": [{"id": "input"}]}
        self.state = begin(self.request, {"model": "router", "messages": [
            {"role": "user", "content": "Forecasts, then presentation"},
            {"role": "assistant", "tool_calls": [call("other_tool", "old", {})]},
            {"role": "tool", "tool_call_id": "old", "content": "FOREIGN_TOOL_SECRET"},
        ]}, self.metadata, self.user.id,
            {a: {"agent_id": a, "skill_id": "route-" + a} for a in ("a", "b")}, [], [], [])
        self.state["preparation_filter_id"] = "preparation"
        self.adapter = Adapter()
        self.adapter.parallel_reason = AsyncMock(return_value=None)
        self.adapter.assignment_files = AsyncMock(return_value=[])
        self.adapter.file = AsyncMock(side_effect=lambda identifier, user: {"id": identifier})
        self.tool = background_tool(self.adapter, self.request, self.user, self.metadata, self.state)["callable"]

    def observe(self, *calls):
        observe_response({"choices": [{"message": {"tool_calls": list(calls)}}]},
                         self.state, {"kind": "router"})

    async def test_dispatch_returns_native_results_without_waiting_for_children(self):
        args = {"agent_id": "a", "task": "forecast", "title": "Forecast", "file_ids": ["input", "input"]}
        self.observe(*(call("delegate_task", f"assign-{index}", args) for index in range(4)))

        async def native_dispatch(adapter, request, user, metadata, state, assignment, call_id):
            self.assertEqual(assignment["files"], [{"id": "input"}])
            self.assertEqual(assignment["title"], "Forecast")
            return {"status": "dispatched", "id": call_id}

        with patch("lite_handoff_router.parallel.dispatch", side_effect=native_dispatch) as dispatch:
            results = await asyncio.gather(*(self.tool(**args) for _ in range(4)))
            self.assertEqual(results, [{"status": "dispatched", "id": f"assign-{i}"} for i in range(4)])
            self.assertEqual(dispatch.await_count, 4)
            self.adapter.file.assert_awaited_with("input", self.user)
            self.assertEqual(self.state["parallel"]["results"], [])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                await self.tool(**args)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            handoff_barrier(self.state)

    async def test_invalid_assignment_rejects_entire_generation(self):
        good = {"agent_id": "a", "task": "forecast"}
        bad = {"agent_id": "b", "task": "forecast", "file_ids": ["unavailable"]}
        self.observe(call("delegate_task", "first", good), call("delegate_task", "second", bad))
        with patch("lite_handoff_router.parallel.dispatch") as dispatch:
            errors = await asyncio.gather(self.tool(**good), self.tool(**bad), return_exceptions=True)
            self.assertTrue(all(isinstance(error, ValueError) and "assignment 2" in str(error) for error in errors))
            dispatch.assert_not_called()

    async def test_mixed_and_duplicate_ids_reject_before_dispatch(self):
        args = {"agent_id": "a", "task": "forecast"}
        self.observe(call("delegate_task", "same", args), call("delegate_task", "same", args))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            await self.tool(**args)
        self.observe(call("delegate_task", "assignment", args), call("lite_delegate", "handoff", {"agent_id": "a"}))
        with self.assertRaisesRegex(ValueError, "only Tool kind"):
            await self.tool(**args)

    async def test_rejected_second_generation_blocks_final_handoff(self):
        args = {"agent_id": "a", "task": "forecast"}
        self.observe(call("delegate_task", "first", args))
        with patch("lite_handoff_router.parallel.dispatch", return_value={"status": "dispatched"}):
            await self.tool(**args)
        self.state["parallel"]["status"] = "completed"
        self.observe(call("delegate_task", "rejected", {"unrecognized": True}))
        with self.assertRaisesRegex(ValueError, "additional parallel group"):
            handoff_barrier(self.state)
        self.assertIsNone(await downstream_data(self.adapter, self.user, self.metadata, self.state))

    async def test_packet_is_data_with_revalidated_files(self):
        self.state["parallel"].update(status="completed", results=[
            {"agent_id": "a", "result": "FORECAST A", "files": [{"id": "artifact"}]},
            {"agent_id": "b", "result": "FORECAST B", "files": []},
        ])
        packet = await downstream_data(self.adapter, self.user, self.metadata, self.state)
        self.assertEqual(packet["role"], "user")
        self.assertIn("FORECAST A", packet["content"])
        self.assertIn('"agent_id": "b"', packet["content"])
        self.assertNotIn("FOREIGN_TOOL_SECRET", packet["content"])
        self.assertEqual(self.metadata["files"], [{"id": "input"}, {"id": "artifact"}])
        self.adapter.file.side_effect = ValueError("File unavailable")
        packet = await downstream_data(self.adapter, self.user, self.metadata, self.state)
        self.assertIn("FORECAST A", packet["content"])
        self.assertNotIn('"id": "artifact"', packet["content"])
        self.assertIn("required background artifacts are unavailable", packet["content"])
        with self.assertRaisesRegex(ValueError, "required background artifact"):
            await downstream_data(self.adapter, self.user, self.metadata, self.state, target="c")
        self.assertEqual(self.metadata["files"], [{"id": "input"}])

    async def test_only_configured_router_exposes_dispatch_and_final_agent_receives_original_context(self):
        _, tools = await prepare_model(self.adapter, self.request, {}, self.user, self.metadata, self.state, "llm", {})
        self.assertEqual(tools["delegate_task"]["spec"]["parameters"]["properties"]["agent_id"]["enum"], ["a", "b"])
        self.state["parallel"]["max_tasks"] = 0
        _, tools = await prepare_model(self.adapter, self.request, {}, self.user, self.metadata, self.state, "llm", {})
        self.assertNotIn("delegate_task", tools)
        self.assertIn("lite_delegate", tools)

        self.state["parallel"].update(status="completed", results=[
            {"agent_id": "a", "result": "FORECAST A", "files": []},
        ])
        draft, tools = await prepare_model(self.adapter, self.request, {}, self.user, self.metadata,
                                           self.state, "llm", {}, target="a")
        self.assertIn("Forecasts, then presentation", str(draft["messages"]))
        self.assertIn("FORECAST A", str(draft["messages"]))
        self.assertNotIn(WORKER_PROMPT, str(draft["messages"]))
        self.assertNotIn("FOREIGN_TOOL_SECRET", str(draft["messages"]))
        self.assertFalse({"lite_delegate", "lite_parallel", "delegate_task"} & set(tools))


class ParallelPolicyTest(unittest.IsolatedAsyncioTestCase):
    def test_owui_text_input_can_disable_parallel_tasks(self):
        # OWUI's ordinary integer Valves input is type=text and posts strings.
        valves = router_preparation.Filter.Valves.model_validate({
            "max_parallel_tasks": "0"})
        self.assertEqual(valves.max_parallel_tasks, 0)
        self.assertIs(type(valves.max_parallel_tasks), int)
        for maximum in ("4", " 12 "):
            self.assertEqual(router_preparation.Filter.Valves(max_parallel_tasks=maximum).max_parallel_tasks,
                             int(maximum))

    async def test_admin_limits_reset_and_ignore_client_fields(self):
        request = SimpleNamespace(scope={}, state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(MODELS={
            "router": {"pipe": {}}, "a": {"id": "a"}})))
        preparation = router_preparation.Filter()
        with patch.object(router_preparation, "OWUIAdapter", return_value=Directory()), \
             patch.object(router_preparation, "AGENTS", {"a": "route-a"}):
            body = {"model": "router", "messages": [], "max_parallel_tasks": 999,
                    "parallel": {"status": "completed"}, "metadata": {"max_parallel_tasks": 999}}
            await preparation.inlet(body, request, {"id": "u", "valves": {"max_parallel_tasks": 99}})
            state = request.scope["lite_handoff_router"]
            self.assertEqual(state["parallel"]["max_tasks"], 4)
            old = copy.deepcopy(state["parallel"])
            state["parallel"].update(status="completed", results=[{"result": "old"}])
            preparation.valves.max_parallel_tasks = 0
            await preparation.inlet({"model": "router", "messages": []}, request, {"id": "u"})
            group = request.scope["lite_handoff_router"]["parallel"]
            self.assertEqual(group["status"], "idle")
            self.assertEqual(group["results"], [])
            self.assertEqual(group["max_tasks"], 0)
            self.assertEqual(old["max_tasks"], 4)
        empty = begin(request, {"model": "router"}, {}, "u", {}, [], [], [])
        self.assertEqual(empty["registry"], {})
        self.assertEqual(empty["parallel"]["status"], "idle")

    def test_invalid_limits_are_rejected(self):
        for maximum in (-1, 2.5, True, "4.5", "1e2", "", "false", "-1", "０"):
            with self.subTest(maximum=maximum), self.assertRaises(ValidationError):
                router_preparation.Filter.Valves(max_parallel_tasks=maximum)

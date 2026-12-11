import unittest

from lite_handoff_router.handoff_plan import replace_handoff_plan, selected_handoff_step


class HandoffPlanTests(unittest.TestCase):
    def setUp(self):
        self.state = {"stages": [], "registry": {"a": {}}}
        self.steps = [{"id": key, "agent_id": "a", "action": key, "expected_result": key}
                      for key in ("first", "second")]
        self.steps[1]["depends_on"] = ["first"]

    def test_two_assignments_to_one_agent(self):
        plan = replace_handoff_plan(self.state, self.steps, "first")
        self.assertIs(plan, replace_handoff_plan(self.state, self.steps, "first"))
        self.assertEqual(selected_handoff_step(self.state, "a"), "first")
        self.state["stages"].append({"agent_id": "a", "plan_step_id": "first"})
        with self.assertRaises(ValueError):
            selected_handoff_step(self.state, "a")
        with self.assertRaisesRegex(ValueError, "open prerequisite"):
            replace_handoff_plan(self.state, self.steps, "second")
        self.state["stages"][0]["result"] = {"result": "first result"}
        self.steps[0]["status"] = "completed"
        replace_handoff_plan(self.state, self.steps, "second")
        self.assertEqual(selected_handoff_step(self.state, "a"), "second")

    def test_string_null_closes_only_a_finished_plan(self):
        with self.assertRaisesRegex(ValueError, "Unknown next step"):
            replace_handoff_plan(self.state, self.steps, "null")
        for step in self.steps:
            step.update(status="cancelled", note="Condition did not hold")
        self.assertIsNone(replace_handoff_plan(self.state, self.steps, "null")["next_step"])

    def test_invalid_revision_is_atomic(self):
        plan = replace_handoff_plan(self.state, self.steps, "first")
        for change in ({"agent_id": "missing"}, {"depends_on": ["missing"]},
                       {"depends_on": ["second"]}, {"id": "second"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace_handoff_plan(self.state, [{**self.steps[0], **change}, self.steps[1]], "first")
            self.assertIs(self.state["handoff_plan"], plan)


class ChecklistFailureTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_error_keeps_recorded_assignment(self):
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        from lite_handoff_router.plan_tool import handoff_plan_tool

        steps = [{"id": "compare", "agent_id": "a", "action": "compare",
                  "expected_result": "difference", "status": "in_progress"}]
        args = {"steps": steps, "next_step": "compare"}
        state = {"generation": 1, "audit": [{"generation": 1, "name": "write_todos", "id": "call",
                 "arguments": args, "executor": {"kind": "router"}}], "stages": [], "registry": {"a": {}},
                 "chat_id": "chat", "request_id": "attempt"}
        native = AsyncMock(return_value='{"error":"unavailable"}')
        import asyncio
        adapter = SimpleNamespace(chat_todos=AsyncMock(return_value=[]), plan_publication_lock=lambda *args: asyncio.Lock())
        tool = handoff_plan_tool({"callable": native}, adapter, None, state, object())
        self.assertIn("could not be displayed", await tool["callable"](**args))
        self.assertEqual(selected_handoff_step(state, "a"), "compare")
        native.assert_awaited_once()

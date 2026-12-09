"""Exercise the real Function Valves endpoint with OWUI's text-input payload."""

from pathlib import Path
import unittest
from uuid import uuid4


class NativeValvesTest(unittest.IsolatedAsyncioTestCase):
    async def test_ui_integer_text_saves_zero_and_preserves_runtime_disable(self):
        import httpx
        from fastapi import FastAPI
        from starlette.requests import Request
        from open_webui.models.users import Users
        from open_webui.models.functions import Functions, FunctionForm
        from open_webui.routers import functions
        from open_webui.utils.auth import get_admin_user
        from open_webui.utils.plugin import load_function_module_by_id, set_function_module_in_cache

        identifier = "valves_" + uuid4().hex
        user = await Users.insert_new_user(identifier, "Valves tester", identifier + "@example.test", role="admin")
        app = FastAPI()
        app.state.redis = None
        app.include_router(functions.router, prefix="/api/v1/functions")
        app.dependency_overrides[get_admin_user] = lambda: user
        request = Request({"type": "http", "app": app, "headers": []})
        content = (Path(__file__).resolve().parents[2] / "dist/router_preparation.py").read_text()
        module, kind, _, source = await load_function_module_by_id(identifier, content)
        await Functions.insert_new_function(user.id, kind, FunctionForm(
            id=identifier, name="Router Preparation", content=content, meta={}), module=module)
        set_function_module_in_cache(request, identifier, content, module, source)
        url = "/api/v1/functions/id/" + identifier + "/valves"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            spec = (await client.get(url + "/spec")).json()
            self.assertNotIn("max_parallel_tasks", spec["properties"])
            self.assertNotIn("parallel_timeout_seconds", spec["properties"])
            self.assertEqual(spec["properties"]["routing_skill_id"]["default"], "")
            self.assertEqual(module.Valves().shared_summary_context_percent, 60)
            self.assertEqual(spec["properties"]["shared_summary_trigger_percent"]["default"], 90)
            previous_values = {
                "tool_result_history_limit": 5, "max_parallel_tasks": 7, "context_window_tokens": 25000,
                "router_summary_trigger_tokens": 1, "agent_summary_trigger_tokens": 2,
                "context_input_budget_tokens": 12000, "context_model_input_budgets": {"agent": 6000},
                "context_model_window_tokens": {"agent": 15000}, "context_safety_margin_tokens": 800,
                "context_summary_enabled": True,
            }
            await Functions.update_function_valves_by_id(identifier, previous_values)
            previous = module.Valves(**(await client.get(url)).json())
            self.assertEqual(previous.tool_result_history_limit, 5)
            self.assertNotIn("max_parallel_tasks", previous.model_dump())
            self.assertEqual(previous.shared_summary_trigger_percent, 90)
            self.assertEqual(previous.context_window_tokens, 25000)
            self.assertNotIn("router_summary_trigger_tokens", previous.model_dump())

            edited = {**(await client.get(url)).json(), "context_window_tokens": "26000",
                      "shared_summary_trigger_percent": "80", "tool_result_history_limit": "0"}
            result = await client.post(url + "/update", json=edited)
            self.assertEqual(result.status_code, 200, result.text)
            saved = (await client.get(url)).json()
            self.assertEqual(saved, {"tool_result_history_limit": 0,
                                     "context_window_tokens": 26000, "shared_summary_trigger_percent": 80})
            for field, values in (
                ("context_window_tokens", (True, 2048, "2049.5")),
                ("shared_summary_trigger_percent", (True, 0, 101, "90.5")),
                ("tool_result_history_limit", (True, "1.5", -1)),
            ):
                for value in values:
                    result = await client.post(url + "/update", json={field: value})
                    self.assertEqual(result.status_code, 400, (field, value, result.text))
            self.assertEqual((await client.get(url)).json(), saved)
            result = await client.post(url + "/update", json={**saved, "tool_result_history_limit": None})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIsNone(module.Valves(**(await client.get(url)).json()).tool_result_history_limit)

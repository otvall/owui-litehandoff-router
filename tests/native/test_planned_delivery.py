"""Conditional PPTX delivery through the native streaming loop with a scripted provider."""
import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from route_fixture import NativeRouteFixture, ROOT


class PlannedDeliveryTest(NativeRouteFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from open_webui.models.files import FileForm, Files
        from open_webui.models.models import ModelForm, Models
        from open_webui.models.tools import ToolForm, Tools
        from open_webui.utils.plugin import load_tool_module_by_id, set_tool_module_in_cache
        from open_webui.utils.tools import get_tool_specs

        self.deck = str(uuid4())
        self.path = ROOT / "tests/fixtures/handoff-comparison.pptx"
        await Files.insert_new_file(self.user.id, FileForm(id=self.deck, filename=self.path.name, path=str(self.path)))
        self.app.state.deck = self.deck
        self.agents = {}
        for role, method in {
            "compare": """async def get_report(self, __request__) -> dict:
        return __request__.app.state.report""",
            "create": """async def create_presentation(self, __request__) -> dict:
        return __request__.app.state.presentation""",
            "send": """async def send_report(self, recipient: str, file_id: str, __files__, __request__) -> str:
        if file_id not in [f.get('id') for f in __files__]:
            raise ValueError('Missing attachment')
        __request__.app.state.deliveries.append((recipient, file_id))
        return __request__.app.state.receipt""",
        }.items():
            tool_id = role + "_" + uuid4().hex[:8]
            source = "class Tools:\n    " + method + "\n"
            module, _, code = await load_tool_module_by_id(tool_id, source)
            await Tools.insert_new_tool(self.user.id, ToolForm(id=tool_id, name=role, content=source, meta={}),
                                        get_tool_specs(module), module=module)
            set_tool_module_in_cache(self.request, tool_id, source, module, code)
            owner = role + "-" + uuid4().hex[:8]
            model = await Models.insert_new_model(ModelForm(id=owner, name=role, base_model_id=self.agent_base,
                params={}, meta={"toolIds": [tool_id]}), self.user.id)
            self.app.state.MODELS[owner] = {"id": owner, "owned_by": "openai", "info": model.model_dump()}
            self.preparation_source.AGENTS[owner] = self.route
            self.agents[role] = owner

    async def test_threshold_artifact_delivery_and_limits(self):
        for case in ("equal", "create", "ready", "temporary", "file_error", "uncertain", "handoff_limit", "tool_limit"):
            with self.subTest(case=case):
                await self.run_case(case)

    async def run_case(self, case):
        from fastapi.responses import StreamingResponse
        from open_webui.models.chats import Chats
        from open_webui.models.files import Files
        from open_webui.utils import chat

        temporary = case == "temporary"
        limit = 2 if case == "handoff_limit" else 4
        self.preparation.valves.max_handoffs_per_turn = limit
        self.request.state.max_tool_call_iterations = 3 if case == "tool_limit" else 16
        actual = 95 if case == "equal" else 93
        report = f"Plan 100, actual {actual}, shortfall {100 - actual}%."
        artifact = {"files": [{"type": "file", "id": self.deck}]}
        link = f"[Comparison PPTX](/api/v1/files/{self.deck}/content)"
        ready = case in {"ready", "temporary"}
        self.app.state.report = {"text": report, **(artifact if ready else {})}
        self.app.state.presentation = {"error": "File creation failed"} if case == "file_error" else artifact
        self.app.state.receipt = "Acceptance unknown" if case == "uncertain" else "Mail accepted"
        self.app.state.deliveries = []
        recipient = "sales@example.test"
        body, meta = await self.parent("Compare sales. If shortfall > 5%, send the PPTX to " + recipient,
                                       temporary=temporary)
        state = self.request.scope["lite_handoff_router"]
        revised_at = set()
        work = []
        async def provider(request, form_data, user):
            messages = form_data["messages"]
            packet = next((json.loads(m["content"].split("\n", 1)[1]) for m in messages
                           if str(m.get("content")).startswith("[Current handoff stage data]")), {})
            results = packet.get("results", [])
            n = len(results)
            name, args, text = None, {}, ""
            if form_data["model"] == self.router_llm:
                ids = [fid for result in results for fid in result["file_ids"]]
                skip = n and "shortfall 5%." in results[0]["result"]
                failed = n and "File creation failed" in results[-1]["result"]
                sent = n and results[-1]["agent_id"] == self.agents["send"]
                next_role = "compare" if not n else None if skip or sent or failed else "send" if ids else "create"
                exhausted = form_data.get("tool_choice") == "none"
                if not temporary and not exhausted and n not in revised_at:
                    revised_at.add(n)
                    steps = []
                    for role in self.agents:
                        step = {"id": role, "agent_id": self.agents[role], "action": role,
                                "expected_result": {"compare": "Measured shortfall", "create": "PPTX",
                                                    "send": "Delivery receipt"}[role], "status": "pending"}
                        if role != "compare":
                            step.update(condition="Shortfall > 5%", depends_on=["compare" if role == "create" else "create"])
                        if role == next_role:
                            step["status"] = "in_progress"
                        if (role == "compare" and n or role == "create" and ids or
                                role == "send" and sent and results[-1]["result"] == "Mail accepted"):
                            step.update(status="completed", note="See published comparison, file or receipt")
                        if role != "compare" and skip:
                            step.update(status="cancelled", note="5% does not exceed 5%")
                        steps.append(step)
                    name, args = "write_todos", {"steps": steps}
                    if next_role is not None:
                        args["next_step"] = next_role
                elif failed or (sent and results[-1]["result"] == "Acceptance unknown") or (next_role and (exhausted or n >= limit)):
                    reason = ("Missing PPTX; delivery pending" if failed else "Acceptance unknown" if sent
                              else f"Limit reached; {next_role} outstanding")
                    text = json.dumps({"decision": "blocked", "message": reason})
                elif next_role:
                    name, args = "lite_delegate", {"agent_id": self.agents[next_role], "objective": next_role}
                else:
                    text = '{"decision":"finish"}'
            else:
                role = packet["objective"]
                if role not in work:
                    work.append(role)
                    name = {"compare": "get_report", "create": "create_presentation", "send": "send_report"}[role]
                    if role == "send":
                        args = {"recipient": recipient, "file_id": next(r["file_ids"][0] for r in results if r["file_ids"])}
                else:
                    tool_output = next(str(m["content"]) for m in reversed(messages) if m["role"] == "tool")
                    if role == "compare":
                        self.assertIn(report, tool_output)
                        text = report + (" " + link if self.deck in tool_output else "")
                    elif role == "create":
                        text = link if self.deck in tool_output else "File creation failed"
                    else:
                        self.assertIn(self.app.state.receipt, tool_output)
                        text = self.app.state.receipt
            delta = {"content": text} if not name else {"tool_calls": [{"id": uuid4().hex, "index": 0,
                     "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
            async def stream():
                yield "data: " + json.dumps({"choices": [{"index": 0, "delta": delta,
                    "finish_reason": "tool_calls" if name else "stop"}]}) + "\n\n"
            return StreamingResponse(stream(), media_type="text/event-stream")

        with patch.object(chat, "generate_openai_chat_completion", provider):
            ctx = await self.run_loop(self.request, body, self.user, meta)
        expected = ["compare"]
        if case not in {"equal", "tool_limit"}:
            if not ready:
                expected.append("create")
            if case not in {"file_error", "handoff_limit"}:
                expected.append("send")
        self.assertEqual(work, expected, str(self.events)[-1600:])
        self.assertEqual(len(state["stages"]), len(expected))
        self.assertEqual(self.app.state.deliveries, [(recipient, self.deck)] if "send" in expected else [])
        public = "".join(p.get("text", "") for item in ctx["assistant_message"]["output"]
                         if item["type"] == "message" for p in item["content"])
        self.assertIn(report, public)
        self.assertNotIn('"decision"', public)
        decision = state["stages"][-1]["decision"]
        blocked = case in {"file_error", "uncertain", "handoff_limit", "tool_limit"}
        self.assertEqual(decision["decision"], "blocked" if blocked else "finish")
        if blocked:
            self.assertIn(decision["message"], public)
        has_file = "send" in expected or case == "handoff_limit"
        self.assertEqual(link in public, has_file)
        if has_file:
            file = await Files.get_file_by_id(self.deck)
            self.assertEqual(file.filename, self.path.name)
            with ZipFile(Path(file.path)) as presentation:
                self.assertIn(b"Shortfall 7%", presentation.read("ppt/slides/slide1.xml"))
        if temporary:
            self.assertFalse(revised_at)
            self.assertNotIn("handoff_plan", state)
        else:
            saved = await Chats.get_message_by_id_and_message_id(meta["chat_id"], meta["message_id"])
            self.assertIn(report, saved["content"])
            self.assertEqual(link in saved["content"], has_file)
            rows = await Chats.get_chat_todos_by_id(meta["chat_id"])
            self.assertEqual([r["status"] for r in rows], [s["status"] for s in state["handoff_plan"]["steps"]])

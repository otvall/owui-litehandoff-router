import json
from types import SimpleNamespace
import unittest

from lite_handoff_router.observation import intermediate_response


class IntermediateStreamTest(unittest.IsolatedAsyncioTestCase):
    async def output(self, events):
        async def chunks():
            raw = b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
            for offset in range(0, len(raw), 7):
                yield raw[offset:offset + 7]
        response = intermediate_response(SimpleNamespace(body_iterator=chunks()))
        return b"".join([chunk async for chunk in response.body_iterator])

    async def test_sse_keeps_tool_and_usage(self):
        call = {"id": "working", "function": {"name": "lookup", "arguments": "{}"}}
        events = [{"choices": [{"delta": {"content": "private"}}]},
                  {"choices": [{"delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]},
                  {"choices": [], "usage": {"prompt_tokens": 35}}]
        visible = await self.output(events)
        self.assertNotIn(b"private", visible)
        self.assertIn(b"lookup", visible)
        self.assertIn(b"prompt_tokens", visible)

    async def test_premature_end_is_visible(self):
        with self.assertRaisesRegex(ValueError, "без вызова"):
            await self.output([{"choices": [{"delta": {"content": "private"}, "finish_reason": "stop"}]}])
        with self.assertRaisesRegex(ValueError, "оборвался"):
            await self.output([{"choices": [{"delta": {"content": "private"}}]}])
        with self.assertRaisesRegex(ValueError, "без вызова"):
            intermediate_response({"choices": [{"message": {"content": "private"}}]})

    async def test_cancel_closes_upstream(self):
        closed = []
        async def chunks():
            try:
                yield b'data: {"choices":[{"delta":{"content":"private"}}]}\n\n'
            finally:
                closed.append(True)
        stream = intermediate_response(SimpleNamespace(body_iterator=chunks())).body_iterator
        await anext(stream)
        await stream.aclose()
        self.assertEqual(closed, [True])

    def test_repeated_response_call_ids_after_checkpoint(self):
        from copy import deepcopy
        from lite_handoff_router.observation import observe_response

        executor = {"kind": "router"}
        state = {"max_handoffs_per_turn": 5}
        def completion():
            return {"output": [{"type": "function_call", "name": "lookup", "call_id": "same",
                                "id": "item-1", "arguments": "{}"}]}

        first = observe_response(completion(), state, executor)
        resumed = {"max_handoffs_per_turn": 5, "generation": state["generation"],
                   "stage_call_ids": deepcopy(state["stage_call_ids"]), "stages": [{}]}
        second = observe_response(completion(), resumed, {"kind": "agent", "agent_id": "a"})
        original, assigned = first["output"][0]["call_id"], second["output"][0]["call_id"]
        self.assertEqual(original, "same")
        self.assertNotEqual(assigned, original)
        self.assertEqual(resumed["audit"][0]["id"], assigned)
        self.assertEqual(resumed["stage_call_ids"][assigned]["stage"], 1)
        self.assertEqual(resumed["stage_call_ids"][assigned]["provider_id"], original)
        self.assertEqual(second["output"][0]["id"], "item-1")

    def test_partial_json_tool_call_is_rejected(self):
        message = {"tool_calls": [{"id": "x", "function": {"name": "lookup", "arguments": "{}"}}]}
        for reason in ("length", "content_filter"):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, "прервана"):
                intermediate_response({"choices": [{"message": message, "finish_reason": reason}]})
        with self.assertRaisesRegex(ValueError, "прервана"):
            intermediate_response({"status": "incomplete", "output": [{"type": "function_call"}]})

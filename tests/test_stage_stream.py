import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from lite_handoff_router.stage_response import published_stage_result, stage_chunk, stage_stream


class StageStreamTest(unittest.IsolatedAsyncioTestCase):
    async def output(self, events, private=False):
        self.state = {"stages": [{}]}
        async def chunks():
            raw = b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
            for offset in range(0, len(raw), 7):
                yield raw[offset:offset + 7]
        review = AsyncMock(return_value=stage_stream(stage_chunk('{"decision":"finish"}', reason="stop"),
                                                      self.state, review=None, private=True))
        response = stage_stream(SimpleNamespace(body_iterator=chunks()), self.state, review=review, private=private)
        return "".join([chunk async for chunk in response.body_iterator]), review

    async def test_public_result_once_then_silent_close(self):
        output, review = await self.output([stage_chunk("forecast"), stage_chunk(reason="stop")])
        self.assertEqual(output.count("forecast"), 1)
        self.assertEqual(output.count("[DONE]"), 1)
        self.assertNotIn("decision", output)
        review.assert_awaited_once()
        self.assertEqual(published_stage_result(self.state["stages"][0], [])["result"], "forecast")

    async def test_sse_keeps_tool_and_usage(self):
        call = {"id": "working", "function": {"name": "lookup", "arguments": "{}"}}
        visible, review = await self.output([stage_chunk("progress"), stage_chunk(calls=[call], reason="tool_calls"),
                                             {"choices": [], "usage": {"prompt_tokens": 35}}])
        self.assertIn("progress", visible)
        self.assertIn("lookup", visible)
        self.assertIn("prompt_tokens", visible)
        review.assert_not_awaited()

    async def test_incomplete_stream_never_starts_review(self):
        for events in ([stage_chunk("unfinished")], [stage_chunk("partial", reason="length")],
                       [stage_chunk(reason="content_filter")]):
            with self.assertRaisesRegex(ValueError, "прерван"):
                await self.output(events)

    async def test_blocked_preserves_decision_and_only_publishes_a_new_reason(self):
        state = {"stages": [{"result": {"result": "Forecast unavailable.\nPlease supply the series."}}]}
        for reason, should_publish in (("Please supply the series.", False), ("Which recipient?", True), ("", False)):
            decision = {"decision": "blocked", "message": reason}
            close = AsyncMock()
            encoded = json.dumps(decision)
            if should_publish:
                encoded = "```json\n" + encoded + "\n```"
            response = stage_stream(stage_chunk(encoded, reason="stop"), state,
                                    review=None, private=True, on_decision=close)
            output = "".join([chunk async for chunk in response.body_iterator])
            self.assertEqual("content" in output, should_publish)
            close.assert_awaited_once_with({"decision": "blocked", "message": reason or state["stages"][0]["result"]["result"]})

    def test_only_published_files_travel(self):
        stage = {"public_artifacts": [{"type": "file", "id": "visible"}], "file_ids": ["private", "visible"]}
        self.assertEqual(published_stage_result(stage, [])["file_ids"], ["visible"])
        stage["file_ids"] = []
        with self.assertRaisesRegex(ValueError, "файл"):
            published_stage_result(stage, [])
        self.assertEqual(published_stage_result(stage, ["visible"])["file_ids"], ["visible"])

    async def test_cancel_closes_upstream(self):
        closed = []
        async def chunks():
            try:
                yield b'data: {"choices":[{"delta":{"content":"visible"}}]}\n\n'
            finally:
                closed.append(True)
        review = AsyncMock()
        stream = stage_stream(SimpleNamespace(body_iterator=chunks()), {"stages": [{}]}, review=review).body_iterator
        await anext(stream)
        await stream.aclose()
        self.assertEqual(closed, [True])
        review.assert_not_awaited()

    async def test_private_invalid_decision_stops_and_preserves_published_result(self):
        state = {"stages": [{"result": {"result": "731"}}]}
        abort = AsyncMock()
        response = stage_stream(stage_chunk("incorrect", reason="stop"), state, review=None,
                                private=True, on_abort=abort)
        with self.assertRaisesRegex(ValueError, "решение"):
            async for _ in response.body_iterator:
                self.fail("Private response escaped")
        abort.assert_awaited_once_with("failed")
        self.assertEqual(state["stages"][0]["result"]["result"], "731")

    async def test_private_preamble_and_one_explicit_decision(self):
        finish = '{"decision":"finish"}'
        state = {"stages": [{}]}
        close = AsyncMock()
        response = stage_stream(stage_chunk("Private preamble.\n\n" + finish, reason="stop"), state,
                                review=None, private=True, on_decision=close)
        output = "".join([chunk async for chunk in response.body_iterator])
        close.assert_awaited_once_with({"decision": "finish"})
        self.assertNotIn("preamble", output)
        self.assertNotIn("decision", output)
        for invalid in (finish + "\n" + finish, "[" + finish + "]", finish + " trailing text"):
            response = stage_stream(stage_chunk(invalid, reason="stop"), state, review=None, private=True)
            with self.assertRaisesRegex(ValueError, "решение"):
                async for _ in response.body_iterator:
                    pass

    async def test_stop_while_waiting_for_private_decision(self):
        import asyncio
        started = asyncio.Event()
        async def review():
            started.set()
            await asyncio.Future()
        abort = AsyncMock()
        response = stage_stream(stage_chunk("731", reason="stop"), {"stages": [{}]},
                                review=review, on_abort=abort)
        stream = response.body_iterator
        self.assertIn("731", await anext(stream))
        waiting = asyncio.create_task(anext(stream))
        await started.wait()
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        abort.assert_awaited_once_with("cancelled")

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

import unittest

from lite_handoff_router.terminals import terminal_binding, prepare_terminal_scope
from lite_handoff_router.history import refresh_source
from lite_handoff_router.model_execution import ENVELOPE


class SingleRouteCompatibility(unittest.IsolatedAsyncioTestCase):
    def test_machine_card(self):
        self.assertEqual(terminal_binding({"info": {"meta": {"machineId": "station"}}}), "station")

    def test_switch_clears_machine(self):
        meta = {"machine_id": "previous", "chat_context": {"machine_id": "previous"}}
        prepare_terminal_scope(meta, None)
        self.assertEqual(meta, {"chat_context": {}})

    def test_final_round_preserves_question_and_result(self):
        question = {"role": "user", "content": "original question"}
        result = {"role": "tool", "content": "available result", "tool_call_id": "t"}
        final = {"role": "user", "content": "Tool use has stopped for this response."}
        state = {"original_source": [question], "user_boundary": 0}
        refresh_source(state, [question, result, final], final_answer=True)
        self.assertEqual(state["source"], [question, result])
        self.assertIn("tool_choice", ENVELOPE)

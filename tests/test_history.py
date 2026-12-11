import copy
import json
from pathlib import Path
import unittest

from lite_handoff_router.history import (HISTORICAL_AGENT_TURN, analyze, refresh_source,
                                         router_projection, agent_projection)
from lite_handoff_router.protocol import completed_pairs
from lite_handoff_router.runtime import begin
from types import SimpleNamespace
from tests.test_protocol import call

FIXTURE = Path(__file__).parent / "fixtures/owui_0123_grouped.json"
VIZ_BLOCK = "@@@VIZ-START\n<svg>FOREIGN_PRESENTATION_CODE</svg>\n@@@VIZ-END"
VIZ_PLACEHOLDER = "[Визуализация доступна в исходном чате.]"


def turn(agent, value):
    marker = {"__lite_delegate__": "v3", "stage": 1, "agent_id": agent, "request_id": "request-" + agent,
              "nonce": "server-receipt", "router_calls": []}
    return [
        {"role": "user", "content": "task " + agent},
        {"role": "assistant", "tool_calls": [call("lite_delegate", "d", {"agent_id": agent})]},
        {"role": "tool", "tool_call_id": "d", "content": json.dumps(marker)},
        {"role": "assistant", "tool_calls": [call("lookup", "repeated", {"q": "same"})]},
        {"role": "tool", "tool_call_id": "repeated", "content": value},
        {"role": "assistant", "content": "Visible answer " + agent},
    ]


class HistoryTest(unittest.TestCase):
    def test_resumed_call_accepts_only_the_signed_provider_and_approved_arguments(self):
        from lite_handoff_router.routing_trace import argument_digest
        executor = {"kind": "agent", "agent_id": "a"}
        record = {"id": "command", "name": "run_command", "arguments": {"wait": "0"},
                  "provider_argument_digest": argument_digest({"wait": 0}), "generation": 2, "executor": executor}
        for arguments, expected in (({"wait": 0}, executor), ({"wait": "0"}, executor), ({"wait": 10}, {"kind":"unknown"})):
            messages = [{"role": "user", "content": "Continue"},
                        {"role": "assistant", "tool_calls": [call("run_command", "command", arguments)]},
                        {"role": "tool", "tool_call_id": "command", "content": "finished"}]
            self.assertEqual(analyze(messages, current_boundary=0, audit=[record])[0].executor, expected)

    def test_handoff_filters_routing_prose_and_describes_foreign_visualizer_blocks(self):
        history = turn("visualizer", "done")
        history[1]["content"] = "Forwarding to the visualizer."
        history.insert(1, {"role": "assistant", "content": "Router classification."})
        history[-1:-1] = [
            {"role": "assistant", "tool_calls": [call("visualize", "viz1", {"title": "Sales\n& costs"}),
                                                 call("visualize", "viz2", {"title": "Volumes"})]},
            {"role": "tool", "tool_call_id": "viz1", "content": "Wrapper mounted. Example:\n" + VIZ_BLOCK},
            {"role": "tool", "tool_call_id": "viz2", "content": "Wrapper mounted."},
        ]
        plain_html = "~~~html\n<html><body>STANDALONE_HTML</body></html>\n~~~"
        example = "~~~text\n@@@VIZ-START\nexample\n@@@VIZ-END\n~~~"
        history[-1]["content"] = (
            "Two alternatives are ready.\n" + VIZ_BLOCK + "\n[Open the slides](slides.html)\n"
            + VIZ_BLOCK.replace("FOREIGN_PRESENTATION_CODE", "SECOND_PRESENTATION_CODE")
            + "\n" + plain_html + "\n" + example)
        history += [{"role": "user", "content": "What is the total?"},
                    {"role": "assistant", "content": "The total is 42."}]
        current = turn("analyst", "current")
        current[1]["content"] = "Routing the follow-up to the analyst."
        state = {"source": history + current, "user_boundary": len(history),
                 "stages": [{"assignment": {"receipt": json.loads(current[2]["content"]), "generation": 0}}]}
        source = copy.deepcopy(state["source"])

        view = agent_projection(state, "analyst", {"lookup"}, set())
        for text in ("Router classification.", "Forwarding to the visualizer.",
                     "Routing the follow-up", "FOREIGN_PRESENTATION_CODE", "SECOND_PRESENTATION_CODE"):
            self.assertNotIn(text, str(view))
        expected = ("Two alternatives are ready.\n[Визуализация «Sales & costs» доступна в исходном чате.]\n"
                    "[Open the slides](slides.html)\n[Визуализация «Volumes» доступна в исходном чате.]\n"
                    + plain_html + "\n" + example)
        packet = next(json.loads(view[r]["content"]) for i, n, r in completed_pairs(view)
                      if view[i]["tool_calls"][n]["function"]["name"] == HISTORICAL_AGENT_TURN)
        self.assertEqual(packet["reply"], expected)
        self.assertNotIn({"role": "assistant", "content": expected}, view)
        for text in ("Two alternatives are ready.",
                     "[Open the slides](slides.html)", "The total is 42.", "task analyst"):
            self.assertIn(text, str(view))
        own = agent_projection(state, "visualizer", {"lookup"}, set())
        self.assertIn("FOREIGN_PRESENTATION_CODE", str(own))
        self.assertIn("SECOND_PRESENTATION_CODE", str(own))
        self.assertEqual(state["source"], source)

    def test_ambiguous_handoff_keeps_dialogue_and_visualizer_source(self):
        history = turn("visualizer", "done")
        history[1]["content"] = "Text with uncertain attribution."
        history[1]["tool_calls"].append(call("lite_delegate", "unpaired", {"agent_id": "other"}))
        history[-1]["content"] = VIZ_BLOCK
        history.append({"role": "user", "content": "Follow-up"})
        view = agent_projection({"source": history}, "other", set(), set())
        self.assertIn("Text with uncertain attribution.", str(view))
        self.assertIn({"role": "assistant", "content": VIZ_BLOCK}, view)
        self.assertNotIn(HISTORICAL_AGENT_TURN, str(view))

    def test_foreign_turn_preserves_batches_and_interleaved_prose(self):
        history = turn("a", "PRIVATE_PAYLOAD")
        history[3]["tool_calls"].append(call("second", "x", {"private": "PRIVATE_ARGUMENT"}))
        history.insert(4, {"role": "tool", "tool_call_id": "x", "content": "Error: PRIVATE_ERROR"})
        history[-1:-1] = [
            {"role": "assistant", "content": "Checking another source."},
            {"role": "assistant", "tool_calls": [call("third", "x", {})]},
            {"role": "tool", "tool_call_id": "x", "content": "OTHER_PRIVATE_PAYLOAD"},
        ]
        history.append({"role": "user", "content": "Follow-up"})
        view = agent_projection({"source": history}, "b", {"lookup"}, set())
        self.assertEqual(completed_pairs(view), [(1, 0, 2)])
        self.assertEqual([m["role"] for m in view], ["user", "assistant", "tool", "user"])
        packet = json.loads(view[2]["content"])
        self.assertEqual(packet["agent_id"], "a")
        self.assertEqual(packet["reply"], "Visible answer a")
        self.assertEqual([event["type"] for event in packet["events"]],
                         ["tool_calls", "assistant", "tool_calls"])
        self.assertEqual(packet["events"][1]["content"], "Checking another source.")
        self.assertEqual([[record["tool"], record["status"]]
                          for event in packet["events"] for record in event.get("calls", [])],
                         [["lookup", "completed"], ["second", "error"], ["third", "completed"]])
        self.assertNotIn("PRIVATE_", str(view))

    def test_foreign_turn_packs_a_reply_without_tools(self):
        history = turn("a", "unused")
        del history[3:5]
        history.append({"role": "user", "content": "Follow-up"})
        view = agent_projection({"source": history}, "b", set(), set())
        self.assertEqual(completed_pairs(view), [(1, 0, 2)])
        self.assertEqual(json.loads(view[2]["content"]), {
            "agent_id": "a", "events": [], "reply": "Visible answer a"})

    def test_only_complete_visualizer_blocks_within_one_message_are_replaced(self):
        malformed = ("@@@VIZ-START\nouter\n" + VIZ_BLOCK + "\n@@@VIZ-END\n"
                     "@@@VIZ-START\nUnclosed")
        attachment = {"type": "image_url", "image_url": {"url": "attachment"}}
        parts = [
            {"type": "text", "text": VIZ_BLOCK.replace("\n", "\r\n") + "\r\nFollow-up"},
            attachment,
            {"type": "text", "text": malformed},
        ]
        history = turn("visualizer", "done")
        history[-1]["content"] = parts
        history += [{"role": "user", "content": "Follow-up"}]
        view = agent_projection({"source": history}, "other", set(), set())
        self.assertIn({"role": "assistant", "content": [
            {"type": "text", "text": VIZ_PLACEHOLDER + "\r\nFollow-up"},
            attachment,
            {"type": "text", "text": malformed},
        ]}, view)

    def test_inconsistent_visualizer_call_count_uses_untitled_placeholders(self):
        history = turn("visualizer", "done")
        history[-3]["tool_calls"] = [call("visualize", "repeated", {"title": "Ambiguous title"})]
        history[-1]["content"] = VIZ_BLOCK + "\nBetween\n" + VIZ_BLOCK
        history += [{"role": "user", "content": "Follow-up"}]
        view = agent_projection({"source": history}, "other", set(), set())
        self.assertEqual(json.loads(view[2]["content"])["reply"],
                         VIZ_PLACEHOLDER + "\nBetween\n" + VIZ_PLACEHOLDER)

    def test_router_sees_all_old_results_as_data_without_skill_payloads_or_capabilities(self):
        messages = json.loads(FIXTURE.read_text())["messages"] + [
            {"role": "user", "content": "intervening general question"},
            {"role": "assistant", "content": "general answer"},
            {"role": "user", "content": "Use the result from two turns ago"},
        ]
        original = copy.deepcopy(messages)
        state = {"source": messages, "user_boundary": len(messages) - 1, "audit": []}
        state["saved_call_ids"] = json.loads(FIXTURE.read_text())["saved_call_ids"]
        view = router_projection(state, {"base_helper", "lite_delegate"}, set())
        self.assertIn("AGENT_RESULT_42", str(view))
        self.assertIn("ROUTER_BASE_RESULT", str(view))
        self.assertIn('"agent_id": "agent-a"', str(view))
        self.assertIn('"skill_id": "route-a"', str(view))
        self.assertNotIn("FULL_ROUTING_INSTRUCTIONS", str(view))
        native = [call for m in view for call in m.get("tool_calls", [])]
        self.assertTrue(any(c["function"]["name"] == "lite_delegate" for c in native))
        self.assertFalse(any(json.loads(c["function"]["arguments"]).get("q") == "agent" for c in native))
        self.assertEqual([m["content"] for m in view if m["role"] == "user"],
                         [m["content"] for m in messages if m["role"] == "user"])
        self.assertEqual(messages, original)

    def test_router_preserves_current_own_skill_read(self):
        messages = [{"role": "user", "content": "current"},
                    {"role": "assistant", "tool_calls": [call("view_skill", "s", {"id": "own"})]},
                    {"role": "tool", "tool_call_id": "s", "content": "CURRENT_INSTRUCTIONS"}]
        state = {"source": messages, "user_boundary": 0, "audit": [
            {"id": "s", "name": "view_skill", "arguments": {"id": "own"}, "generation": 1, "executor": {"kind": "router"}},
        ]}
        view = router_projection(state, {"view_skill"}, {"own"})
        self.assertEqual(view[-1], messages[-1])
        self.assertEqual(view[1]["tool_calls"], messages[1]["tool_calls"])
        self.assertEqual(len(view), 3)

    def test_agent_retains_own_results_across_reselection_but_no_foreign_or_old_skills(self):
        first = turn("a", "A_FIRST_RESULT")
        first[-1:-1] = [
            {"role": "assistant", "tool_calls": [call("view_skill", "s", {"id": "work-a"})]},
            {"role": "tool", "tool_call_id": "s", "content": "OLD_A_SKILL_INSTRUCTIONS"},
        ]
        unknown = [{"role": "user", "content": "unknown model task"},
                   {"role": "assistant", "tool_calls": [call("lookup", "unknown", {})]},
                   {"role": "tool", "tool_call_id": "unknown", "content": "UNKNOWN_EXECUTOR_RESULT"}]
        messages = first + turn("b", "B_PRIVATE_RESULT") + unknown + turn("a", "A_SECOND_RESULT")
        boundary = len(messages)
        messages += turn("a", "A_CURRENT_RESULT")
        messages[-1:-1] = [
            {"role": "assistant", "tool_calls": [call("view_skill", "fresh", {"id": "work-a"})]},
            {"role": "tool", "tool_call_id": "fresh", "content": "CURRENT_A_SKILL_INSTRUCTIONS"},
        ]
        original = copy.deepcopy(messages)
        state = {"source": messages, "user_boundary": boundary, "audit": []}
        view = agent_projection(state, "a", {"lookup", "view_skill"}, {"work-a"})
        text = str(view)
        for expected in ("A_FIRST_RESULT", "A_SECOND_RESULT", "A_CURRENT_RESULT", "Visible answer b", "CURRENT_A_SKILL_INSTRUCTIONS"):
            self.assertIn(expected, text)
        for excluded in ("B_PRIVATE_RESULT", "UNKNOWN_EXECUTOR_RESULT", "OLD_A_SKILL_INSTRUCTIONS", "__lite_delegate__"):
            self.assertNotIn(excluded, text)
        detached = agent_projection(state, "a", {"view_skill"}, {"work-a"})
        self.assertNotIn("A_FIRST_RESULT", str(detached))
        self.assertNotIn("A_CURRENT_RESULT", str(detached))
        self.assertEqual(messages, original)

    def test_grouped_generation_ownership_preserves_router_calls_after_delegate(self):
        messages = json.loads(FIXTURE.read_text())["messages"]
        original = copy.deepcopy(messages)
        exchanges = analyze(messages, saved_call_ids=json.loads(FIXTURE.read_text())["saved_call_ids"])
        owners = {messages[e.batch]["tool_calls"][e.call_index]["id"]: e.executor for e in exchanges}
        self.assertEqual(owners["base"], {"kind": "router"})
        self.assertEqual(owners["lookup"], {"kind": "agent", "agent_id": "agent-a"})
        self.assertEqual(owners["read"], {"kind": "router"})
        self.assertEqual(messages, original)

    def test_repeated_ids_are_scoped_to_user_request(self):
        messages = turn("a", "A_RESULT") + turn("b", "B_RESULT")
        exchanges = [e for e in analyze(messages) if messages[e.batch]["tool_calls"][e.call_index]["id"] == "repeated"]
        self.assertEqual([e.turn for e in exchanges], [0, 1])
        self.assertEqual([e.executor["agent_id"] for e in exchanges], ["a", "b"])
        self.assertEqual([messages[e.result_index]["content"] for e in exchanges], ["A_RESULT", "B_RESULT"])

    def test_incomplete_contradictory_and_duplicate_calls_do_not_create_pairs(self):
        base = [{"role": "user", "content": "task"}, {"role": "assistant", "tool_calls": [call("lookup", "x", {})]}]
        self.assertEqual(analyze(base), [])
        result = {"role": "tool", "tool_call_id": "x", "content": "one"}
        self.assertEqual(analyze(base + [result, {**result, "content": "two"}]), [])
        duplicate = copy.deepcopy(base)
        duplicate[-1]["tool_calls"].append(call("lookup", "x", {"q": "different"}))
        self.assertEqual(analyze(duplicate + [result]), [])
        unknown = analyze(base + [result])
        self.assertEqual(unknown[0].executor, {"kind": "unknown"})

    def test_canonical_prefix_survives_continuations_and_synthetic_user_image(self):
        original = turn("b", "OLD_RESULT") + [{"role": "user", "content": "new task", "files": [{"id": "file"}]}]
        body = {"model": "router", "messages": copy.deepcopy(original)}
        state = begin(SimpleNamespace(scope={}), body, {}, "u", {}, [], [], [])
        image = {"role": "user", "content": [
            {"type": "text", "text": "Here are the images from the tool results above. Please analyze them."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,test"}},
        ]}
        continuation = [{"role": "system", "content": "OUTER_PROMPT"}, original[-1],
                        {"role": "assistant", "tool_calls": [call("image", "im", {})]},
                        {"role": "tool", "tool_call_id": "im", "content": "image"}, image]
        refresh_source(state, continuation)
        self.assertEqual(state["original_source"], original)
        self.assertIn("OLD_RESULT", str(state["source"]))
        self.assertEqual(state["source"][-1], image)
        self.assertEqual(state["source"][state["user_boundary"]]["files"], [{"id": "file"}])

    def test_reopened_a_b_a_groups_work_and_returns_by_stage(self):
        messages = [{"role": "user", "content": "question"}]
        owners = {}
        results = {}
        def exchange(name, args, result, actor):
            key = str(len(messages))
            messages.extend([{"role": "assistant", "tool_calls": [call(name, key, args)]},
                             {"role": "tool", "tool_call_id": key, "content": result}])
            owners[key] = {"generation": len(messages), "executor": actor}
        for stage, agent in enumerate(("a", "b", "a"), 1):
            marker = {"__lite_delegate__": "v3", "request_id": "turn", "stage": stage,
                      "agent_id": agent, "nonce": "assignment-" + str(stage)}
            exchange("lite_delegate", {"agent_id": agent, "objective": "lookup"}, json.dumps(marker), {"kind": "router"})
            actor = {"kind": "agent", "agent_id": agent}
            exchange("lookup", {}, "private-" + str(stage), actor)
            if stage < 3:
                results[("turn", marker["nonce"], agent)] = "result-" + str(stage)
                messages.append({"role": "assistant", "content": "result-" + str(stage)})
        messages.extend([{"role": "assistant", "content": "final answer"}, {"role": "user", "content": "next"}])
        state = {"source": messages, "saved_call_ids": {"turn": owners}, "saved_stage_results": results}
        view = agent_projection(state, "c", set(), set())
        packets = [json.loads(view[r]["content"]) for i, n, r in completed_pairs(view)
                   if view[i]["tool_calls"][n]["function"]["name"] == HISTORICAL_AGENT_TURN]
        self.assertEqual([(p["stage"], p["agent_id"]) for p in packets], [(1, "a"), (2, "b"), (3, "a")])
        self.assertEqual([p.get("result") for p in packets], ["result-1", "result-2", None])
        self.assertEqual(packets[-1]["reply"], "final answer")
        self.assertNotIn("private-", str(view))
        self.assertEqual([p["events"][0]["calls"][0]["tool"] for p in packets], ["lookup"] * 3)

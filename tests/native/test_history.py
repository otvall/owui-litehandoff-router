import json
from pathlib import Path
import unittest


class NativeHistoryTest(unittest.TestCase):
    def test_grouped_fixture_matches_native_converter(self):
        from open_webui.utils.misc import convert_output_to_messages

        fixture = json.loads((Path(__file__).parents[1] / "fixtures/owui_0123_grouped.json").read_text())
        actual = convert_output_to_messages(fixture["output"], raw=True, flatten_tool_images=True)
        expected = fixture["messages"][1:]
        for message in expected:
            if message.get("tool_calls") and message.get("content") == "":
                message["content"] = None
        self.assertEqual(actual, expected)

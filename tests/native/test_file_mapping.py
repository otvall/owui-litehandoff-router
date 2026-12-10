import unittest
from unittest.mock import patch, AsyncMock
from tempfile import NamedTemporaryFile
from uuid import uuid4

from lite_handoff_router.owui_adapter import OWUIAdapter


class SingleRouteCompatibility(unittest.IsolatedAsyncioTestCase):
    async def test_native_file_mapping(self):
        identifier = str(uuid4())
        with NamedTemporaryFile() as uploaded:
            row = {"id": identifier, "path": uploaded.name, "filename": "hello.txt", "meta": {}}
            with patch("open_webui.routers.files.get_file_by_id", new=AsyncMock(return_value=row)), patch(
                "open_webui.storage.provider.Storage.get_file", return_value=uploaded.name
            ):
                file = await OWUIAdapter().file(identifier, object())
        self.assertEqual(file["id"], identifier)

    async def test_stage_reads_only_its_completed_public_tool_outputs(self):
        from types import SimpleNamespace
        from open_webui import tasks
        from lite_handoff_router.stage_response import published_stage_result

        attachment = {"type": "file", "id": str(uuid4())}
        stage = {"stage": 2, "agent_id": "b"}
        owner = {"kind": "agent", "agent_id": "b"}
        state = {"chat_id": "local:test", "message_id": "mid", "stage_call_ids": {
            "own": {"stage": 2, "executor": owner}, "previous": {"stage": 1, "executor": owner}}}
        snapshot = {"chat_id": state["chat_id"], "message_id": "mid", "output": [
            {"type": "function_call_output", "call_id": call, "status": "completed", "files": [file]}
            for call, file in (("own", attachment), ("previous", {"id": "foreign"}))]}
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
        with patch.dict(tasks.response_streams, {"task": snapshot}):
            artifacts = await OWUIAdapter().stage_artifacts(request, state, {"task_id": "task"}, stage)
        self.assertEqual(artifacts, [attachment])
        self.assertEqual(published_stage_result(stage, [], artifacts),
                         {"result": "", "artifacts": [attachment], "file_ids": [attachment["id"]]})

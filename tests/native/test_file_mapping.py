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
        from open_webui import runs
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
        with patch.dict(runs.response_streams, {"task": snapshot}):
            artifacts = await OWUIAdapter().stage_artifacts(request, state, {"run_id": "task"}, stage)
        self.assertEqual(artifacts, [attachment])
        self.assertEqual(published_stage_result(stage, [], artifacts),
                         {"result": "", "artifacts": [attachment], "file_ids": [attachment["id"]]})

    async def test_partial_redis_snapshot_recovers_missing_calls_from_saved_message(self):
        from types import SimpleNamespace
        from open_webui import runs
        from open_webui.models.chats import Chats

        chat, mid = str(uuid4()), str(uuid4())
        owner = {"kind": "agent", "agent_id": "a"}
        state = {"chat_id": chat, "message_id": mid, "stage_call_ids": {
            key: {"stage": 1, "executor": owner} for key in ("first", "second")}}
        stage = {"stage": 1, "agent_id": "a"}
        file = {"type": "file", "id": str(uuid4())}
        def output(cid, **kwargs):
            return {"type": "function_call_output", "status": "completed", "call_id": cid, **kwargs}
        saved = {"output": [output("first", files=[file]), output("second", embeds=["chart"]),
                            output("previous", embeds=["old"])]}
        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=object())))
        for snapshots in ([], [{"chat_id": chat, "message_id": mid, "output": [saved["output"][0], output("second")]},
                               {"chat_id": chat, "message_id": "branch", "output": [output("second", embeds=["foreign"])]}]):
            with patch.object(runs, "get_response_streams_by_chat_id", AsyncMock(return_value=snapshots)), \
                 patch.object(Chats, "get_message_by_id_and_message_id", AsyncMock(return_value=saved)) as lookup:
                result = await OWUIAdapter().stage_artifacts(req, state, {}, stage)
                self.assertEqual(result, [file, {"type": "embed", "content": "chart"}])
                lookup.assert_awaited_once_with(chat, mid)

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

from io import BytesIO
import json
from pathlib import Path
import unittest
from uuid import uuid4
from zipfile import ZipFile

from lite_handoff_router.model_execution import prepare_model
from lite_handoff_router.owui_adapter import OWUIAdapter
from lite_handoff_router.registry import discover
from lite_handoff_router.routing_profiles import routing_entries
from lite_handoff_router.runtime import begin, metadata_draft
from tests.context_helpers import catalog_result
from tests.test_protocol import call


class SharedRoutingImportTest(unittest.TestCase):
    def test_example_imports_as_a_single_workspace_skill(self):
        from open_webui.utils.skill_files import parse_import

        example = Path(__file__).resolve().parents[2] / "docs/skills/routing-profiles"
        archive = BytesIO()
        with ZipFile(archive, "w") as package:
            for path in example.rglob("*"):
                if path.is_file():
                    package.write(path, arcname=path.relative_to(example.parent))
        packages = parse_import(archive.getvalue(), "routing-profiles.zip")
        self.assertEqual(len(packages), 1)
        self.assertEqual(packages[0]["name"], "routing-profiles")
        entries, invalid = routing_entries({"data": {"files": packages[0]["files"]}})
        self.assertEqual(invalid, {})
        self.assertEqual(entries["forecast-agent"]["path"], "profiles/forecast.md")


class NativeSharedReadersTest(unittest.IsolatedAsyncioTestCase):
    async def test_personal_catalog_readers_are_versioned_and_checked_again_after_refresh(self):
        from fastapi import FastAPI
        from starlette.requests import Request
        from open_webui.models.access_grants import AccessGrants
        from open_webui.models.models import Models, ModelForm
        from open_webui.models.skills import Skills, SkillForm
        from open_webui.models.users import Users

        tag = uuid4().hex[:10]
        owner, alice, bob = [await Users.insert_new_user(f"{name}-{tag}", name, f"{name}-{tag}@example.test",
                                                         role="user") for name in ("owner", "alice", "bob")]
        router, a, b, shared = (f"{name}-{tag}" for name in ("router", "agent-a", "agent-b", "shared"))
        app = FastAPI()
        app.state.MODELS = {"llm": {"id": "llm", "owned_by": "openai"}}
        request = Request({"type": "http", "app": app, "headers": []})
        request.state.max_tool_call_iterations = 8
        for name in (router, a, b):
            row = await Models.insert_new_model(ModelForm(
                id=name, name=name, params={}, meta={"skillIds": [shared]}), owner.id)
            app.state.MODELS[name] = {"id": name, "owned_by": "openai", "info": row.model_dump()}
        for actor, target in ((alice, a), (bob, b)):
            await AccessGrants.grant_access("model", router, "user", actor.id, "read")
            await AccessGrants.grant_access("model", target, "user", actor.id, "read")
        files = [{"path": p, "content": c} for p, c in (
            ("SKILL.md", "Guide"),
            ("agents.json", json.dumps({a: {"path": "profiles/a.md", "description": "A description"},
                                       b: {"path": "profiles/b.md", "description": "B description"}})),
            ("profiles/a.md", "alpha needle allowed"),
            ("profiles/b.md", "needle PRIVATE_B"),
        )]
        from open_webui.models.config import Config
        from lite_handoff_router.skills import ROUTING_PROFILE_READER

        previous_limit = await Config.get("skills.content_max_chars")
        self.addAsyncCleanup(Config.upsert, {"skills.content_max_chars": previous_limit})
        await Config.upsert({"skills.content_max_chars": 6})
        skill = await Skills.insert_new_skill(bob.id, SkillForm(id=shared, name=shared, files=files))
        await AccessGrants.grant_access("skill", shared, "user", owner.id, "read")
        separate = shared + "-legacy"
        old = await Skills.insert_new_skill(owner.id, SkillForm(id=separate, name=separate, content="legacy profile: use lite_parallel"))
        adapter = OWUIAdapter()
        with self.assertRaises(Exception):
            await adapter.skill(shared, alice)

        async def prepare(actor, *, legacy=False):
            req = Request({"type": "http", "app": app, "headers": []})
            folder = "" if legacy else shared
            registry, _ = await discover(adapter, req, actor, {a: separate}, router, routing_skill_id=folder)
            body, metadata = {"model": router, "messages": [{"role": "user", "content": "Question"}]}, {}
            state = begin(req, body, metadata, actor.id, registry, [], [], [shared, separate],
                          chat_skill_ids=[shared, separate], routing_skill_id=folder)
            state["routing_trace"] = {"events": []}
            draft, tools = await prepare_model(adapter, req, body, actor, metadata_draft(metadata), state, "llm", {})
            return req, body, metadata, state, draft, tools

        _, _, _, _, draft_b, tools_b = await prepare(bob)
        self.assertIn(f"<agent_id>{b}</agent_id>", catalog_result(draft_b["messages"]))
        self.assertNotIn(f"<agent_id>{a}</agent_id>", catalog_result(draft_b["messages"]))
        req, body, metadata, state, draft, tools = await prepare(alice)
        self.assertIn(f"<agent_id>{a}</agent_id>", catalog_result(draft["messages"]))
        self.assertNotIn("profiles/", catalog_result(draft["messages"]))
        self.assertNotIn(shared, draft["metadata"]["lite_skill_scope"]["skill_ids"])
        read = await adapter.refresh(tools[ROUTING_PROFILE_READER]["callable"], {"__metadata__": {}})
        with self.assertRaisesRegex(ValueError, "current routing catalog"):
            await read(agent_id=b)
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            await read(agent_id=a, offset=True)
        with self.assertRaisesRegex(ValueError, "outside the profile"):
            await read(agent_id=a, offset=100)
        first = json.loads(await read(agent_id=a))
        self.assertEqual(first, {"agent_id": a, "content": "alpha ", "next_offset": 6})
        files[2]["content"] = "new version of allowed profile"
        await Skills.update_skill_by_id(shared, SkillForm(
            id=shared, name=shared, files=files, expected_version_id=skill.version_id).model_dump(exclude_none=True),
            user_id=bob.id)
        second = await read(agent_id=a, offset=first["next_offset"])
        self.assertEqual(json.loads(second)["content"], "needle")
        third = json.loads(await read(agent_id=a, offset=12))
        self.assertEqual(third["content"], " allow")
        last = json.loads(await read(agent_id=a, offset=18))
        self.assertIsNone(last["next_offset"])
        arguments = {"agent_id": a, "offset": 6}
        state["source"] += [
            {"role": "assistant", "tool_calls": [call(ROUTING_PROFILE_READER, "page", arguments)]},
            {"role": "tool", "tool_call_id": "page", "content": second},
        ]
        state["generation"] = 1
        state["context_policy"]["tool_result_history_limit"] = 0
        state["audit"] = [{"id": "page", "name": ROUTING_PROFILE_READER, "executor": {"kind": "router"},
                           "generation": 1, "arguments": arguments}]
        continuation, _ = await prepare_model(adapter, req, body, alice, metadata_draft(metadata), state, "llm", {})
        self.assertIn(second, [m.get("content") for m in continuation["messages"]])
        agent, agent_tools = await prepare_model(
            adapter, req, body, alice, metadata_draft(metadata), state, "llm", {}, target=a)
        self.assertNotIn(second, [m.get("content") for m in agent["messages"]])
        self.assertNotIn(ROUTING_PROFILE_READER, agent_tools)
        await AccessGrants.revoke_access("model", a, "user", alice.id, "read")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await read(agent_id=a, offset=first["next_offset"])
        revoked, _ = await prepare_model(adapter, req, body, alice, metadata_draft(metadata), state, "llm", {})
        self.assertNotIn(second, [m.get("content") for m in revoked["messages"]])
        self.assertIn("needle", await tools_b[ROUTING_PROFILE_READER]["callable"](agent_id=b))

        await AccessGrants.grant_access("model", a, "user", alice.id, "read")
        _, _, _, _, _, fresh = await prepare(alice)
        self.assertIn("new ve", await fresh[ROUTING_PROFILE_READER]["callable"](agent_id=a))
        await AccessGrants.revoke_access("skill", shared, "user", owner.id, "read")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await read(agent_id=a, offset=6)
        self.assertEqual({event["status"] for event in state["routing_trace"]["events"]},
                         {"page", "completed", "failed"})

        await AccessGrants.grant_access("skill", shared, "user", owner.id, "read")
        _, _, _, _, _, legacy_tools = await prepare(alice, legacy=True)
        legacy = legacy_tools[ROUTING_PROFILE_READER]["callable"]
        self.assertNotIn("lite_parallel", legacy_tools)
        self.assertNotIn("delegate_task", legacy_tools)
        self.assertIn("legacy", await legacy(agent_id=a))
        await Skills.update_skill_by_id(separate, SkillForm(
            id=separate, name=separate, content="changed text", expected_version_id=old.version_id,
        ).model_dump(exclude_none=True), user_id=owner.id)
        self.assertIn(" profi", await legacy(agent_id=a, offset=6))
        self.assertIn("le", await legacy(agent_id=a, offset=12))

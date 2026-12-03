"""Seed, restore and inspect synthetic chat data inside the OWUI migration gate."""

import argparse
import asyncio
import difflib
import json
import os
from pathlib import Path
import socket
import sys
import time
from uuid import UUID, uuid4

from native_environment import configure


def fixture_id(number):
    return str(UUID(int=number))


FIXTURE = Path("/fixture")
OWNER_EMAIL = "migration-owner@example.test"
OTHER_EMAIL = "migration-other@example.test"
ADMIN_EMAIL = "migration-admin@example.test"
ROUTER = "migration-router"
FILE = fixture_id(3)
MAIN, PLAIN, CHILD_A, CHILD_B = map(fixture_id, range(10, 14))
QUESTION, HANDOFF, ALTERNATIVE = map(fixture_id, range(20, 23))
CHART_SOURCE = "Synthetic forecast from the migration fixture.\n"


def message(identifier, role, content, parent=None, children=(), **extra):
    return {
        "id": identifier, "role": role, "content": content, "parentId": parent,
        "childrenIds": list(children), "timestamp": 1730000000, **extra,
    }


async def seed():
    from open_webui.models.auths import Auths
    from open_webui.models.chats import ChatForm, Chats
    from open_webui.models.files import FileForm, Files
    from open_webui.utils.auth import get_password_hash
    from lite_handoff_router.routing_trace import routing_trace_signature

    password = await get_password_hash("DisposableMigrationFixture-Only!")
    owner = await Auths.insert_new_auth(OWNER_EMAIL, password, "Migration owner", role="user")
    assert await Auths.insert_new_auth(OTHER_EMAIL, password, "Other user", role="user")
    assert await Auths.insert_new_auth(ADMIN_EMAIL, password, "Migration admin", role="admin")
    upload = FIXTURE / "data" / "uploads" / f"{FILE}_forecast.txt"
    upload.parent.mkdir(exist_ok=True)
    upload.write_text(CHART_SOURCE)
    await Files.insert_new_file(owner.id, FileForm(id=FILE, filename="forecast.txt", path=str(upload)))
    attachment = {"id": FILE, "type": "file", "name": "forecast.txt", "url": f"/api/v1/files/{FILE}/content"}
    trace = {"events": [{"stage": "handoff", "status": "accepted", "agent_id": "agent-c", "generation": 2}]}
    signature = routing_trace_signature(trace, MAIN, HANDOFF, os.environ["WEBUI_SECRET_KEY"])
    route_meta = {
        "lite_routing_trace": {"trace": trace, "signature": signature},
        "lite_router_usage": {"model": "router", "prompt_tokens": 15},
        "lite_agent_usage": [{"model": "agent-c", "prompt_tokens": 29, "generation": 2}],
    }
    output = [
        {"type": "function_call", "id": "fc_a", "call_id": "call_a", "name": "delegate_task",
         "arguments": '{"agent_id":"agent-a","task":"Forecast A"}', "status": "completed"},
        {"type": "function_call_output", "id": "out_a", "call_id": "call_a",
         "output": [{"type": "input_text", "text": "Forecast A complete"}]},
        {"type": "function_call", "id": "fc_b", "call_id": "call_b", "name": "delegate_task",
         "arguments": '{"agent_id":"agent-b","task":"Forecast B"}', "status": "completed"},
        {"type": "function_call_output", "id": "out_b", "call_id": "call_b",
         "output": [{"type": "input_text", "text": "Forecast B complete"}]},
        {"type": "function_call", "id": "fc_h", "call_id": "call_h", "name": "lite_delegate",
         "arguments": '{"agent_id":"agent-c"}', "status": "completed"},
        {"type": "function_call_output", "id": "out_h", "call_id": "call_h",
         "output": [{"type": "input_text", "text": '{"agent_id":"agent-c"}'}]},
        {"type": "message", "id": "answer", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": "Combined forecast"}]},
    ]

    async def chat(identifier, title, messages, meta=None, files=()):
        history = {"currentId": messages[-1]["id"], "messages": {item["id"]: item for item in messages}}
        saved = await Chats.insert_new_chat(
            identifier, owner.id, ChatForm(chat={"title": title, "history": history, "files": list(files)}),
            internal_meta=meta,
        )
        assert saved, f"Could not seed {title}"

    await chat(MAIN, "Branched forecast", [
        message(QUESTION, "user", "Compare the forecasts", children=(ALTERNATIVE, HANDOFF)),
        message(ALTERNATIVE, "assistant", "Earlier branch", QUESTION, done=True),
        message(HANDOFF, "assistant", "Combined forecast", QUESTION, done=True, output=output,
                meta=route_meta, files=[attachment],
                statusHistory=[{"action": "handoff", "description": "Передача: Agent C", "done": True}]),
    ], meta={"lite_shared_summaries": {"fixture": {"model": "summary", "summary": "Earlier forecast"}}},
        files=(attachment,))
    await chat(PLAIN, "Independent chat", [message(fixture_id(23), "user", "An ordinary message")])
    for index, child in enumerate((CHILD_A, CHILD_B), start=1):
        question, answer = map(fixture_id, (30 + index * 2, 31 + index * 2))
        await chat(child, f"Forecast {index}", [
            message(question, "user", f"Forecast {index}", children=(answer,)),
            message(answer, "assistant", f"Worker {index} result", question, done=True),
        ], meta={"internal": True, "type": "subagent", "parent_chat_id": MAIN,
                 "parent_message_id": HANDOFF, "lite_parallel": {"slot": index}})


async def auth(email):
    from open_webui.models.auths import Auths
    from open_webui.models.users import Users
    from open_webui.utils.auth import create_token

    user = await Users.get_user_by_email(email)
    authentication = await Auths.get_auth_by_id(user.id)
    token = create_token({"id": user.id, "typ": "session", "auth_method": "password",
                          "session_stamp": authentication.session_stamp, "auth_time": int(time.time())})
    return user.id, {"Authorization": "Bearer " + token}


async def inspect_fixture(app, edit=False):
    from httpx import ASGITransport, AsyncClient
    from open_webui.models.chats import Chats
    from lite_handoff_router.routing_trace import trusted_routing_trace

    owner_id, owner_headers = await auth(OWNER_EMAIL)
    _, other_headers = await auth(OTHER_EMAIL)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://owui") as client:
        async def get(path):
            response = await client.get(path, headers=owner_headers)
            response.raise_for_status()
            return response

        version = (await get("/api/version")).json()["version"]
        assert version == os.environ["LHR_EXPECT_VERSION"], version
        snapshot = {}
        for chat_id in (MAIN, PLAIN, CHILD_A, CHILD_B):
            path = f"/api/v1/chats/{chat_id}"
            saved = (await get(path)).json()
            history = saved["chat"]["history"]
            for item in history["messages"].values():
                # 0.13.5 materializes assistant authorship from the new message rows.
                if item["role"] == "assistant" and "user_id" in item:
                    assert item.pop("user_id") == owner_id
            snapshot[chat_id] = {"history": history, "meta": saved.get("meta"), "files": saved["chat"].get("files")}
            denied = await client.get(path, headers=other_headers)
            assert denied.status_code in (401, 403, 404), denied.status_code
        history = snapshot[MAIN]["history"]
        assert history["currentId"] == HANDOFF
        assert history["messages"][QUESTION]["childrenIds"] == [ALTERNATIVE, HANDOFF]
        assert trusted_routing_trace(history["messages"][HANDOFF], MAIN, HANDOFF, os.environ["WEBUI_SECRET_KEY"])
        file_path = f"/api/v1/files/{FILE}/content"
        assert (await get(file_path)).text == CHART_SOURCE
        denied = await client.get(file_path, headers=other_headers)
        assert denied.status_code in (401, 403, 404), denied.status_code
        if edit:
            async with Chats.edit_message_output(MAIN, ALTERNATIVE) as entry:
                entry["content"] = "Edited alternative branch"
            saved = (await get(f"/api/v1/chats/{MAIN}")).json()["chat"]["history"]
            assert saved["messages"][ALTERNATIVE]["content"] == "Edited alternative branch"
            assert saved["messages"][HANDOFF]["output"] == history["messages"][HANDOFF]["output"]
            assert saved["currentId"] == HANDOFF
        print(f"OWUI {version}: verified fixture history, actor access, file and signed handoff")
        return snapshot


async def verify_router(client, provider_trace):
    owner_id, owner_headers = await auth(OWNER_EMAIL)
    _, admin_headers = await auth(ADMIN_EMAIL)
    dist = Path(__file__).resolve().parents[1] / "dist"

    async def api(path, payload=None, headers=owner_headers):
        response = (await client.get(path, headers=headers) if payload is None
                    else await client.post(path, headers=headers, json=payload))
        assert response.is_success, f"{path}: {response.status_code} {response.text}"
        return response.json()

    for identifier, export in (("migration_preparation", "router_preparation"),
                               ("migration_pipe", "lite_handoff_router")):
        row = await api("/api/v1/functions/create", {
            "id": identifier, "name": identifier, "content": (dist / f"{export}.py").read_text(), "meta": {},
        }, admin_headers)
        if not row["is_active"]:
            await api(f"/api/v1/functions/id/{identifier}/toggle", {}, admin_headers)
    await api("/api/v1/functions/id/migration_pipe/valves/update", {"orchestrator_model_id": "router-llm"}, admin_headers)
    grant = {"principal_type": "user", "principal_id": owner_id, "permission": "read"}
    for identifier, base, meta in (
        ("router-llm", None, {"hidden": True}),
        ("migration_pipe", None, {"hidden": True}),
        (ROUTER, "migration_pipe", {"filterIds": ["migration_preparation"]}),
    ):
        await api("/api/v1/models/create", {
            "id": identifier, "name": identifier, "base_model_id": base,
            "params": {"function_calling": "native"}, "meta": meta, "access_grants": [grant],
        }, admin_headers)
    assert ROUTER in {item["id"] for item in (await api("/api/models"))["data"]}

    chat_path = f"/api/v1/chats/{MAIN}"

    async def complete(reply_id, prompt, parent_id, regeneration=None):
        started = await api("/api/chat/completions", {
            "chat_id": MAIN, "model": ROUTER, "stream": True, "session_id": "migration-fixture",
            "id": reply_id, "parent_id": parent_id, "user_message": prompt,
            "background_tasks": {}, "params": {"tool_approval_mode": "full"},
            **({"regeneration_message_id": regeneration} if regeneration else {}),
        })
        assert started["chat_id"] == MAIN, started
        async with asyncio.timeout(30):
            while True:
                history = (await api(chat_path))["chat"]["history"]
                reply = history["messages"].get(reply_id, {})
                assert not reply.get("error"), reply["error"]
                if reply.get("done"):
                    assert reply["content"] == "General answer", reply
                    assert reply["parentId"] == prompt["id"], reply
                    assert history["currentId"] == reply_id, history
                    return history
                await asyncio.sleep(0.2)

    original = (await api(chat_path))["chat"]["history"]["messages"]
    regenerated_id, follow_up_id, follow_up_reply = (str(uuid4()) for _ in range(3))
    regeneration_prompt = {**original[QUESTION], "models": [ROUTER]}
    regenerated = await complete(regenerated_id, regeneration_prompt, None, regeneration=ALTERNATIVE)
    assert set(regenerated["messages"][QUESTION]["childrenIds"]) == {ALTERNATIVE, HANDOFF, regenerated_id}
    assert regenerated["messages"][HANDOFF] == original[HANDOFF]
    assert regenerated["messages"][ALTERNATIVE] == original[ALTERNATIVE]

    follow_up = message(follow_up_id, "user", "A follow-up on the regenerated forecast",
                        regenerated_id, children=(follow_up_reply,), models=[ROUTER])
    result = await complete(follow_up_reply, follow_up, regenerated_id)
    assert result["messages"][follow_up_id]["parentId"] == regenerated_id
    assert result["messages"][HANDOFF] == original[HANDOFF]
    assert (await api(chat_path))["chat"]["history"] == result

    requests = [json.loads(line) for line in provider_trace.read_text().splitlines()]
    assert [item["model"] for item in requests] == ["router-llm", "router-llm"], requests
    assert {"role": "user", "content": original[QUESTION]["content"]} in requests[0]["messages"], requests[0]
    second = [(item["role"], item.get("content")) for item in requests[1]["messages"]]
    assert ("assistant", "General answer") in second, second
    assert ("user", follow_up["content"]) in second, second
    assert all(content != "Combined forecast" for _, content in second), second
    print("Router regenerated the selected branch and answered a follow-up using that branch")


async def verify_migrated_router(app):
    from httpx import ASGITransport, AsyncClient
    from open_webui.models.config import Config
    import uvicorn
    import acceptance_provider

    acceptance_provider.TRACE = FIXTURE / "provider-trace.jsonl"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        provider = uvicorn.Server(uvicorn.Config(acceptance_provider.app, log_level="error"))
        provider_task = asyncio.create_task(provider.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not provider.started:
                    if provider_task.done():
                        provider_task.result()
                    await asyncio.sleep(0.02)
            await Config.upsert({
                "openai.enable": True, "openai.api_base_urls": [f"http://127.0.0.1:{port}/v1"],
                "openai.api_keys": ["migration-gate"], "ollama.enable": False,
                "chat.context_compaction.enable": False,
            })
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://owui") as client:
                    await verify_router(client, acceptance_provider.TRACE)
        finally:
            provider.should_exit = True
            await provider_task


async def run(mode):
    from open_webui.main import app

    baseline = FIXTURE / "baseline.json"
    if mode == "seed":
        await seed()
        baseline.write_text(json.dumps(await inspect_fixture(app), ensure_ascii=False))
    else:
        actual = await inspect_fixture(app, edit=mode == "upgrade")
        expected = json.loads(baseline.read_text())
        if actual != expected:
            before, after = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).splitlines()
                             for value in (expected, actual))
            difference = "\n".join(difflib.unified_diff(before, after, fromfile="before", tofile="after"))
            raise AssertionError("Saved fixture data changed:\n" + difference)
        if mode == "upgrade":
            await verify_migrated_router(app)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("seed", "probe", "upgrade"))
    args = parser.parse_args()
    configure("data", FIXTURE)
    os.environ["WEBUI_SECRET_KEY"] = "disposable-migration-fixture-only-2026"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    asyncio.run(run(args.mode))

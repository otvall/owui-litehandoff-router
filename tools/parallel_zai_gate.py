"""Run a synthetic stock-OWUI acceptance fixture against Z.ai GLM-5.3-Flash."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import httpx

import parallel_acceptance as product
import parallel_gate as gate

ROOT = gate.ROOT
ENDPOINT = "https://api.z.ai/api/paas/v4/chat/completions"
MODEL = "glm-5.3-flash"
MAX_TOKENS = 4096
WINDOW = 1_000_000
WIRE = ROOT / "zai-wire.jsonl"
UPSTREAM = ROOT / "zai-upstream.jsonl"
RELEASE = ROOT / "zai-c-resumed"
app = FastAPI()


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "openai"}
                                   for name in ("pgate-router", "pgate-a", "pgate-b", "pgate-c")]}


@app.post("/v1/chat/completions")
async def completion(request: Request):
    body = await request.json()
    executor = body["model"]
    messages = body["messages"]
    user_boundary = max((i for i, message in enumerate(messages) if message.get("role") == "user"), default=-1)
    evidence = {
        "executor": executor, "stream": body.get("stream"),
        "calls": [{"id": call["id"], "name": call["function"]["name"],
                   "current": index > user_boundary, "tool_only": not message.get("content"),
                   "null_content": "content" in message and message["content"] is None,
                   "reasoning_sha": hashlib.sha256(message["reasoning_content"].encode()).hexdigest()
                   if message.get("reasoning_content") else None}
                  for index, message in enumerate(messages) for call in message.get("tool_calls") or []],
        "results": [m["tool_call_id"] for m in messages if m.get("role") == "tool"],
        "tools": [tool["function"]["name"] for tool in body.get("tools") or []],
    }
    blocked = executor == "pgate-c" and not RELEASE.exists()
    with WIRE.open("a") as log:
        log.write(json.dumps({**evidence, "injected": blocked}) + "\n")
    if blocked:
        return JSONResponse({"error": {"message": "Injected interruption before first live C request"}}, status_code=503)

    assert body.get("stream") is True
    payload = {**body, "model": MODEL, "max_tokens": MAX_TOKENS,
               "tool_stream": True, "reasoning_effort": "low",
               "thinking": {"type": "enabled", "clear_thinking": False}}
    client = httpx.AsyncClient(timeout=90)
    try:
        upstream = await client.send(client.build_request("POST", ENDPOINT, json=payload, headers={
            "Authorization": "Bearer " + Path("/lhr-zai-key").read_text().strip(),
        }), stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        return JSONResponse({"error": {"message": f"Z.ai connection: {type(error).__name__}"}}, status_code=502)
    if upstream.status_code != 200:
        raw = await upstream.aread()
        await client.aclose()
        try:
            error = json.loads(raw).get("error") or {}
        except ValueError:
            error = {}
        return JSONResponse({"error": {"message": f"Z.ai HTTP {upstream.status_code}, code {error.get('code')}: "
                                                 f"{error.get('message', 'unknown provider error')}"}},
                            status_code=upstream.status_code)

    async def stream():
        call_ids = set()
        reasoning = []
        try:
            async for line in upstream.aiter_lines():
                if line.startswith("data:") and line[5:].strip() != "[DONE]":
                    event = json.loads(line[5:])
                    for choice in event.get("choices") or ():
                        delta = choice.get("delta") or {}
                        text = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                        if isinstance(text, str) and text:
                            reasoning.append(text)
                        call_ids.update(call["id"] for call in delta.get("tool_calls") or [] if call.get("id"))
                yield line + "\n"
        finally:
            if call_ids:
                with UPSTREAM.open("a") as log:
                    log.write(json.dumps({"executor": executor, "call_ids": sorted(call_ids),
                                          "reasoning_sha": hashlib.sha256("".join(reasoning).encode()).hexdigest()
                                          if reasoning else None}) + "\n")
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(stream(), media_type="text/event-stream")


FORECAST = '''class Tools:
    async def make_forecast_file(self, __request__, __user__, __event_emitter__):
        """Create the forecast artifact for the assigned forecast."""
        from io import BytesIO
        from fastapi import UploadFile
        from open_webui.models.users import UserModel
        from open_webui.routers.files import upload_file_handler
        file = await upload_file_handler(__request__, file=UploadFile(filename="MARKER.csv",
            file=BytesIO(b"MARKER=VALUE")), metadata={}, process=False,
            process_in_background=False, user=UserModel(**__user__))
        row = file.model_dump() if hasattr(file, "model_dump") else file
        await __event_emitter__({"type": "files", "data": {"files": [
            {"type": "file", "id": row["id"], "name": row["filename"],
             "url": "/api/v1/files/" + row["id"] + "/content"}]}})
        return "MARKER=VALUE"
'''
PRESENTATION = '''class Tools:
    async def check_forecast_files(self, __files__, __user__):
        """Read both transferred forecast attachments and report their exact values."""
        from pathlib import Path
        from open_webui.models.users import UserModel
        from open_webui.routers.files import get_file_by_id
        from open_webui.storage.provider import Storage
        values = set()
        for attachment in __files__:
            row = await get_file_by_id(attachment["id"], user=UserModel(**__user__), db=None)
            row = row.model_dump() if hasattr(row, "model_dump") else row
            values.add(Path(Storage.get_file(row["path"])).read_text())
        assert values == {"ALPHA=11", "BETA=22"}, values
        return "C_FILES_OK ALPHA=11 BETA=22"
'''

ROUTER_SYSTEM = """You are the Router for this controlled acceptance test.
Execute the exact named action for each test. LIVE_GENERAL: reply ROUTER_OK.
LIVE_PROFILE: call read_routing_profile for agent-a-pgate, then relay the profile.
LIVE_HANDOFF: call lite_delegate exactly once with agent-a-pgate.
LIVE_PARALLEL: issue two delegate_task calls in the same assistant generation
for agent-a-pgate and agent-b-pgate with tasks LIVE_WORK_A and LIVE_WORK_B,
then finish the dispatch reply. When the verified results packet is present and
all tasks succeeded, call lite_delegate for agent-c-pgate as the sole tool call.
If a report arrives before all work is ready, reply briefly and wait for the rest."""


def install():
    product.install(agent_test_filters=False)
    config = gate.api("/openai/config")
    index = next(str(i) for i, url in enumerate(config["OPENAI_API_BASE_URLS"]) if url.endswith(":8768/v1"))
    connections = dict(config.get("OPENAI_API_CONFIGS") or {})
    connections[index] = {**(connections.get(index) or {}), "provider": "zai"}
    gate.api("/openai/config/update", {**config, "OPENAI_API_CONFIGS": connections})
    valves = "/api/v1/functions/id/lhr_parallel_preparation/valves"
    gate.api(valves + "/update", {**gate.api(valves), "context_window_tokens": WINDOW, "tool_result_history_limit": 0})

    models = {model["id"]: model for model in gate.api("/api/v1/models/all")}
    for letter, marker, value in (("a", "ALPHA", "11"), ("b", "BETA", "22"), ("c", None, None)):
        model = models[f"agent-{letter}-pgate"]
        identifier = "zai_acceptance_" + letter
        content = PRESENTATION if marker is None else FORECAST.replace("MARKER", marker).replace("VALUE", value)
        product.upsert("tools", identifier, {"id": identifier, "name": identifier, "content": content,
                                             "meta": {}, "access_grants": []})
        prompt = (
            "You are C. Call check_forecast_files once with no arguments, then report C_FILES_OK and "
            "both exact values from its result. Do not call any other tool."
            if marker is None else
            f"You are {letter.upper()}. Call make_forecast_file once with no arguments. "
            f"After its result, state {marker}={value}. Do not merely describe the tool."
        )
        gate.api("/api/v1/models/model/update", {
            **model, "meta": {**model["meta"], "toolIds": [identifier], "skillIds": []},
            "params": {**model["params"], "system": prompt, "max_tokens": MAX_TOKENS},
        })
    router = models["lhr-parallel"]
    gate.api("/api/v1/models/model/update", {
        **router, "params": {**router["params"], "system": ROUTER_SYSTEM, "max_tokens": MAX_TOKENS},
    })
    gate.api("/api/models")


def tool_names(message):
    return [item["name"] for item in message.get("output") or [] if item.get("type") == "function_call"]


def check():
    install()
    token = json.loads(gate.STATE.read_text())["user"]["token"]

    def turn(question):
        report = product.finish(product.start(question))
        reply = report["message"]
        assert not reply.get("error"), reply.get("error")
        return reply

    general = turn("LIVE_GENERAL. Respond ROUTER_OK.")
    assert "ROUTER_OK" in general["content"] and not tool_names(general)
    profile = turn("LIVE_PROFILE. Read the routing profile for agent-a-pgate.")
    assert "read_routing_profile" in tool_names(profile) and "OWN_WORKING_A" in str(profile["output"])
    ordinary = turn("LIVE_HANDOFF. Hand off this request to agent-a-pgate to produce its forecast file.")
    assert tool_names(ordinary).count("lite_delegate") == tool_names(ordinary).count("make_forecast_file") == 1
    assert "ALPHA=11" in ordinary["content"] and ordinary.get("files")

    run = product.start("LIVE_PARALLEL. Dispatch both A and B in the same tool round, then let C check their files.")
    chat_id = run["chat_id"]
    path = "/api/v1/chats/" + chat_id
    task_path = "/api/tasks/chat/" + chat_id
    for _ in range(600):
        parent = gate.api(path, token=token)
        history = parent["chat"]["history"]["messages"]
        failure = next((message for message in history.values()
                        if "Injected interruption before first live C request" in str(message.get("error"))), None)
        if failure and not gate.api(task_path, token=token)["task_ids"]:
            break
        time.sleep(0.25)
    assert failure, [(m["id"], m.get("error"), tool_names(m)) for m in history.values()]
    record = parent["meta"]["lite_background_ready"][run["message_id"]]["value"]
    handoff = record["accepted"]
    assert handoff["message_id"] == failure["id"] and not record.get("delivered"), record
    report = history[handoff["report_id"]]
    reply_id = str(uuid4())
    RELEASE.touch()
    gate.api("/api/chat/completions", {
        "model": "lhr-parallel", "chat_id": chat_id, "parent_id": report["parentId"], "id": reply_id,
        "session_id": "zai-c-recovery-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
        "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
        "regeneration_message_id": failure["id"],
    }, token=token)
    replayed = product.finish({**run, "message_id": reply_id})
    assert len(replayed["children"]) == 2, replayed["children"]
    reply = replayed["message"]
    assert not reply.get("error") and tool_names(reply).count("check_forecast_files") == 1
    assert "C_FILES_OK ALPHA=11 BETA=22" in str(reply["output"]), reply.get("error")
    for _ in range(160):
        record = gate.api(path, token=token)["meta"]["lite_background_ready"][run["message_id"]]["value"]
        if record.get("delivered") == reply_id:
            break
        time.sleep(0.25)
    assert record["accepted"] == handoff and record.get("delivered") == reply_id
    rows = [json.loads(line) for line in WIRE.read_text().splitlines()]
    assert all(row["stream"] for row in rows)
    emitted = {identifier: (event["executor"], event["reasoning_sha"])
               for event in map(json.loads, UPSTREAM.read_text().splitlines()) for identifier in event["call_ids"]}
    verified = Counter()
    null_messages = 0
    for executor, name in (("pgate-router", "read_routing_profile"), ("pgate-a", "make_forecast_file"),
                           ("pgate-b", "make_forecast_file"), ("pgate-c", "check_forecast_files")):
        pairs = [call for row in rows if row["executor"] == executor for call in row["calls"]
                 if call["current"] and call["name"] == name and call["id"] in row["results"]]
        assert pairs, (executor, name)
        for call in pairs:
            assert emitted[call["id"]] == (executor, call["reasoning_sha"]), (executor, call)
            if call["tool_only"]:
                assert call["null_content"], call
                null_messages += 1
            if call["reasoning_sha"]:
                verified[executor] += 1
    assert null_messages and verified, (null_messages, verified)
    for row in rows:
        names = {call["name"] for call in row["calls"]}
        if row["executor"] != "pgate-router":
            assert not names.intersection({"lite_delegate", "delegate_task", "read_routing_profile"}), row
        if row["executor"] == "pgate-c":
            assert "make_forecast_file" not in names and "make_forecast_file" not in row["tools"], row
        current = [call["id"] for call in row["calls"] if call["id"] in row["results"]]
        assert current == [identifier for identifier in row["results"] if identifier in current], row
    print(json.dumps({"endpoint": ENDPOINT, "model": MODEL, "stream": True, "tool_stream": True,
                      "thinking": {"type": "enabled", "clear_thinking": False}, "reasoning_effort": "low",
                      "context_window_tokens": WINDOW, "max_tokens": MAX_TOKENS,
                      "requests": Counter(row["executor"] for row in rows if not row["injected"]),
                      "reasoning_pairs_verified": verified, "tool_only_null_messages": null_messages,
                      "injected_failures": sum(row["injected"] for row in rows),
                      "same_continuation_recovered": True, "children": len(replayed["children"]),
                      "verified_files": 2}, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        import uvicorn
        uvicorn.run(app, host="127.0.0.1", port=8768)
    else:
        check()

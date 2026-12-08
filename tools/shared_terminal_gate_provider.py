"""Deterministic provider for the disposable shared Open Terminal acceptance."""

import asyncio
import json
import re
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
MODELS = ["shared-router", "shared-a", "shared-b", "shared-c"]


@app.get("/v1/models")
async def models():
    return {
        "object": "list",
        "data": [{"id": m, "object": "model", "owned_by": "fixture"} for m in MODELS],
    }


@app.post("/v1/chat/completions")
async def completion(request: Request):
    body = await request.json()
    model = body["model"]
    messages = body["messages"]
    names = {t["function"]["name"] for t in body.get("tools", [])}
    all_calls = {
        c["id"]: c["function"]["name"]
        for m in messages
        for c in m.get("tool_calls", [])
    }
    results = {
        all_calls.get(m.get("tool_call_id")): str(m.get("content"))
        for m in messages
        if m["role"] == "tool"
    }
    question = str(
        next(m["content"] for m in reversed(messages) if m["role"] == "user")
    )
    key = re.search(r"marker_([a-z0-9]+)", question)
    marker = key.group(1) if key else "default"
    target = "/home/user/lhr_" + model.replace("-", "_") + "_" + marker + ".txt"
    calls = []
    answer = ""
    if model == "shared-router":
        assert "run_command" in names, names
        if "group" in question and "delegate_task" not in results:
            calls = [
                (
                    "delegate_task",
                    {
                        "agent_id": "shared-fixture-" + letter,
                        "task": "Check marker_" + marker + letter,
                    },
                )
                for letter in "ab"
            ]
        else:
            agent = "c" if "group" in question else "a"
            if agent == "c":
                assert "completed" in results["delegate_task"], results
            calls = [("lite_delegate", {"agent_id": "shared-fixture-" + agent})]
    elif model == "shared-b":
        assert "run_command" not in names, names
        answer = "PASS B NO TERMINAL"
    else:
        assert {"run_command", "read_file", "display_file"} <= names, names
        if "run_command" not in results:
            calls = [("run_command", {"command": f"printf 'LHR_{marker}' > {target}"})]
        elif (
            process := json.loads(
                results.get("get_process_status", results["run_command"])
            )
        ).get("status") == "running":
            await asyncio.sleep(0.1)
            calls = [("get_process_status", {"process_id": process["id"]})]
        elif "read_file" not in results:
            calls = [("read_file", {"path": target})]
        elif "display_file" not in results:
            assert f"LHR_{marker}" in results["read_file"], results
            calls = [("display_file", {"path": target, "inline": True})]
        else:
            assert f"LHR_{marker}" in results["read_file"], results
            answer = f"PASS {model[-1].upper()} {marker}"
    delta = {"role": "assistant", "content": answer or None}
    if calls:
        delta["tool_calls"] = [
            {
                "index": index,
                "id": "call_" + uuid4().hex,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for index, (name, args) in enumerate(calls)
        ]

    async def stream():
        for data, finish in [(delta, None), ({}, "tool_calls" if calls else "stop")]:
            yield "data: " + json.dumps(
                {
                    "id": "fixture",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "delta": data, "finish_reason": finish}],
                }
            ) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")

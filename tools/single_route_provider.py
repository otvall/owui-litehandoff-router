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


def fragment(marker):
    return f'''<style>.vg-box{{font:18px system-ui;padding:20px;color:#123;background:#eef4ff}}button{{padding:10px}}</style>
<div class="vg-box" id="vg-root" data-marker="{marker}"><h2>{marker}</h2>
<svg id="vg-svg" viewBox="0 0 400 100" role="img" aria-label="Local SVG {marker}"><circle id="vg-dot" cx="50" cy="50" r="35" fill="#2563eb"/><text x="105" y="60">Local SVG 42</text></svg>
<button id="vg-toggle" type="button">Toggle {marker}</button><p id="vg-state" role="status">STATE=0</p></div>
<script>document.getElementById('vg-toggle').addEventListener('click',function(){{document.getElementById('vg-state').textContent='STATE=1';document.getElementById('vg-dot').setAttribute('fill','#16a34a');}});</script>'''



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
        next(m["content"] for m in reversed(messages) if m["role"] == "user"
             and not str(m["content"]).startswith("[Current handoff stage data]"))
    )
    key = re.search(r"marker_([a-z0-9]+)", question)
    marker = key.group(1) if key else "default"
    target = "/tmp/lhr_" + model.replace("-", "_") + "_" + marker + ".txt"
    calls = []
    answer = ""
    if model == "shared-router":
        assert "run_command" in names, names
        assert "delegate_task" not in names and "lite_parallel" not in names
        if any(str(m.get("content")).startswith("[Current handoff stage data]") for m in messages):
            answer = '{"decision":"finish"}'
        elif "reject-route" in question and "lite_delegate" in results and "reject" in results["lite_delegate"]:
            answer = "PASS REJECT ROUTER"
        elif "direct" in question:
            answer = "PASS DIRECT"
        else:
            calls = [("lite_delegate", {"agent_id": "shared-fixture-a", "objective": "Complete the requested task"})]
    elif "reject-command" in question and "reject" in results.get("run_command", ""):
        answer = "PASS REJECT AGENT"
    elif "stop" in question and "run_command" in results:
        await asyncio.sleep(12)
        answer = "STOP SHOULD CANCEL THIS"
    elif "visualizer" in question:
        if "view_skill" not in results:
            calls = [("view_skill", {"id": "visualize"})]
        elif "visualize" not in results:
            calls = [("visualize", {"title": marker})]
        else:
            answer = "@@@VIZ-START\n" + fragment(marker) + "\n@@@VIZ-END\nPASS VISUALIZER " + marker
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

    if not body.get("stream"):
        return {"id": "fixture", "object": "chat.completion", "created": int(time.time()),
                "model": model, "choices": [{"index": 0, "message": delta,
                                             "finish_reason": "tool_calls" if calls else "stop"}]}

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

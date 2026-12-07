"""Deterministic provider for the OWUI browser acceptance gate."""

import asyncio
import json
from collections import Counter
from pathlib import Path
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from parallel_gate_provider import stream_reply, tool_reply
from visualizer_gate_provider import rendered

app = FastAPI()
root = Path(__file__).resolve().parent
counts = Counter()


@app.get("/v1/models")
async def models():
    return {"data": [{"id": f"pgate-{name}", "object": "model", "owned_by": "local"}
                     for name in ("router", "a", "b", "c")]}


@app.get("/stats")
async def stats():
    return dict(counts)


@app.post("/release/{phase}")
async def release(phase):
    assert phase in {"begin", "finish"}
    (root / f"release-{phase}").touch()
    return {"released": phase}


def result_messages(messages):
    calls = {call["id"]: call["function"]["name"] for message in messages for call in message.get("tool_calls", [])}
    return [(calls.get(message.get("tool_call_id")), message.get("content"))
            for message in messages if message["role"] == "tool"]


def chart_parts(marker):
    return (
        f'<div data-chart-case="{marker}"><svg data-preview="{marker}" width="120" height="40">'
        f'<text x="1" y="25">{marker}</text></svg></div>',
        '<div style="height:160px"><canvas id="chart"></canvas></div>'
        '<button id="advance">Advance chart</button><p id="chart-state">Initial</p>'
        '<p id="follow-result"></p><button id="follow">Ask about this chart</button>'
        '<script>const chart=new Chart(document.getElementById("chart"),'
        '{type:"bar",data:{labels:["Sample"],datasets:[{data:[42]}]},options:{animation:false}});'
        'document.getElementById("chart-state").textContent="Drawn";'
        'document.getElementById("advance").addEventListener("click",()=>{'
        'chart.data.datasets[0].data[0]=99;chart.update();'
        'document.getElementById("chart-state").textContent="Updated";});'
        'document.getElementById("follow").addEventListener("click",async()=>{'
        'const result=await openwebui.sendMessage("VIZ_CHILD_FOLLOW");'
        'document.getElementById("follow-result").textContent=result.sent?"Sent":"Cancelled";});</script>',
    )


def chart_reply(model, marker, accepted, live=False):
    preview, tail = chart_parts(marker)
    first = json.dumps({"title": marker, "html": preview})[:-2]
    last = json.dumps(tail)[1:] + (',"libraries":["chartjs"]}' if accepted else "}")
    base = {"id": "viz-" + uuid4().hex, "object": "chat.completion.chunk",
            "model": model, "created": int(time.time())}
    call_id = "vizcall-" + uuid4().hex

    def chunk(delta, finish=None):
        return "data: " + json.dumps({**base, "choices": [
            {"index": 0, "delta": delta, "finish_reason": finish},
        ]}) + "\n\n"

    async def wait_for(phase):
        async with asyncio.timeout(45):
            while not (root / f"release-{phase}").is_file():
                await asyncio.sleep(0.05)

    async def stream():
        if live:
            await wait_for("begin")
        yield chunk({"role": "assistant", "content": None, "tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": "render_visualization", "arguments": first},
        }]})
        if live:
            await wait_for("finish")
        yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": last}}]})
        yield chunk({}, "tool_calls")
        yield "data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/v1/chat/completions")
async def completion(request: Request):
    body = await request.json()
    model = body["model"]
    counts[model] += 1
    messages = body["messages"]
    question = str(next(message["content"] for message in reversed(messages) if message["role"] == "user"))
    tools = {entry["function"]["name"] for entry in body.get("tools", [])}
    results = result_messages(messages)
    seen = {name for name, _ in results}

    def answer(content):
        return stream_reply(model, {"role": "assistant", "content": content}, "stop")

    if "VIZ_CHILD_FOLLOW" in question:
        return answer("Child follow-up confirmed")
    if model == "pgate-router" and ("[ASYNC SUBAGENT COMPLETE" in question
                                  or "The background assignments have verified results." in str(messages)):
        return answer("Background chart report recorded.")
    if model == "pgate-router" and "VIZ_ROUTER" not in question:
        if "delegate_task" in seen:
            return answer("Parallel chart jobs complete")
        if "read_routing_profile" not in seen:
            agent = "agent-b-pgate" if "VIZ_INLINE" in question else "agent-a-pgate"
            return tool_reply(model, "read_routing_profile", {"agent_id": agent})
        if "VIZ_PARALLEL" in question:
            first, second = ("a", "a") if "VIZ_PARALLEL_AA" in question else ("a", "b")
            assignments = [{"agent_id": f"agent-{agent}-pgate", "task": f"VIZ_JOB_{index}_{agent}"}
                           for index, agent in enumerate((first, second), 1)]
            return stream_reply(model, {"role": "assistant", "content": None, "tool_calls": [
                {"index": index, "id": "task-" + uuid4().hex, "type": "function",
                 "function": {"name": "delegate_task", "arguments": json.dumps(assignment)}}
                for index, assignment in enumerate(assignments)
            ]}, "tool_calls")
        return tool_reply(model, "lite_delegate", {"agent_id": agent_for(question)})
    if "VIZ_INLINE" in question:
        assert "visualize" in tools and "render_visualization" not in tools
        if "visualize" in seen:
            return rendered(model, "VIZ_INLINE_CONTROL", live=False)
        if "view_skill" not in seen:
            return tool_reply(model, "view_skill", {"id": "native-viz-inline-guide"})
        return tool_reply(model, "visualize", {"title": "Inline browser control"})

    assert "render_visualization" in tools
    chart_results = [content for name, content in results if name == "render_visualization"]
    marker = next(word for word in question.split() if word.startswith("VIZ_") and word != "VIZ_NATIVE")
    if not chart_results:
        return chart_reply(model, marker, accepted="VIZ_FIX" not in question, live="VIZ_ROUTER" in question)
    if "Chart.js" in chart_results[-1] and "libraries" in chart_results[-1]:
        return chart_reply(model, marker, accepted=True)
    assert "accepted" in chart_results[-1], chart_results
    return answer("Native chart complete")


def agent_for(question):
    return "agent-b-pgate" if "VIZ_INLINE" in question else "agent-a-pgate"


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8768)

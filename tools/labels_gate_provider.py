"""Synthetic provider for the tool labels browser acceptance."""
import asyncio
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from parallel_gate_provider import models, stream_reply, tool_reply

app = FastAPI()
app.get("/v1/models")(models)
ROOT = Path(__file__).resolve().parent


@app.post("/release-handoff")
async def release_handoff():
    (ROOT / "labels-release-handoff").touch()
    return {"ok": True}


def hold_tool(model, name, args, phase):
    response = tool_reply(model, name, args)

    async def stream():
        async for chunk in response.body_iterator:
            yield chunk
            if name in chunk:
                async with asyncio.timeout(75):
                    while not (ROOT / ("labels-release-" + phase)).exists():
                        await asyncio.sleep(0.05)
    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/v1/chat/completions")
async def respond(request: Request):
    body = await request.json()
    model = body["model"]
    messages = body["messages"]
    question = str(next(message["content"] for message in reversed(messages) if message["role"] == "user"))
    names = {tool["function"]["name"]: tool["function"] for tool in body.get("tools", [])}
    assert not any("tool_labels" in tool or "__labels__" in tool["parameters"].get("properties", {})
                   for name, tool in names.items() if name in {"label_probe", "lite_delegate"})
    seen = {call["id"]: call["function"]["name"] for msg in messages for call in msg.get("tool_calls", [])}
    results = {seen.get(msg.get("tool_call_id")): str(msg["content"]) for msg in messages if msg["role"] == "tool"}

    def answer(content):
        return stream_reply(model, {"role": "assistant", "content": content}, "stop")

    if "LABEL_NATIVE" in question:
        return answer("Native Router reply")
    if "LABEL_NEXT" in question:
        return answer("Direct Router reply")
    if "LABEL_HANDOFF" in question:
        if model == "pgate-a":
            return answer("Specialist reply")
        if "Specialist reply" in str(messages):
            return answer("Lite continuation reply")
        if "read_routing_profile" not in results:
            return tool_reply(model, "read_routing_profile", {"agent_id": "agent-a-pgate"})
        return hold_tool(model, "lite_delegate", {"agent_id": "agent-a-pgate"}, "handoff")
    if "LABEL_STOP" in question:
        return hold_tool(model, "label_probe", {"query": "stop"}, "stop")
    if "LABEL_ASK" in question:
        if "view_skill" in results:
            return answer("Approved skill read")
        return tool_reply(model, "view_skill", {"id": "work-a-pgate"})
    if "label_probe" in results:
        return answer("Label fixture finished")
    if "LABEL_" in question:
        assert "label_probe" in names
        return tool_reply(model, "label_probe", {"query": "error" if "LABEL_ERROR" in question else "ok"})
    return answer("Fixture background response")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8768)

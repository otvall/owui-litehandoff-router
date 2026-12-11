"""Keep a specialist's public stream open through the Router's private decision."""

import asyncio
from contextlib import aclosing
import json
import re

from .observation import routing_completion_status
from .stream_lines import StreamLines
from .protocol import attachment_ids


async def stage_events(response):
    if isinstance(response, dict):
        if "output" in response and response.get("status") == "completed":
            yield {"type": "response.completed", "response": response}
        else:
            yield response
        return
    stream = response.body_iterator
    framer = StreamLines()
    try:
        async for chunk in stream:
            for line in framer.feed(chunk):
                if line.startswith(b"data:") and line[5:].strip() not in (b"", b"[DONE]"):
                    yield json.loads(line[5:])
        for line in framer.finish():
            if line.startswith(b"data:") and line[5:].strip() not in (b"", b"[DONE]"):
                yield json.loads(line[5:])
    finally:
        if hasattr(stream, "aclose"):
            await stream.aclose()


def stage_chunk(content="", calls=None, reason=None):
    delta = {"content": content} if content else {}
    if calls:
        delta["tool_calls"] = calls
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}


def stage_sse(event):
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


def parse_stage_decision(content):
    """Read one explicit terminal JSON object; the private preamble is never published."""
    raw = content.strip()
    prefix, opening, rest = raw.partition("{")
    invalid = "Router не вернул корректное решение о завершении запроса."
    if not opening or raw.startswith(("[", '"')) or "}" in prefix:
        raise ValueError(invalid)
    document = opening + rest
    if re.search(r"```(?:json)?\s*$", prefix, flags=re.IGNORECASE):
        if not document.endswith("```"):
            raise ValueError(invalid)
        document = document[:-3]
    try:
        decision = json.loads(document)
    except ValueError as error:
        raise ValueError(invalid) from error
    if not isinstance(decision, dict):
        raise ValueError("Некорректное решение Router.")
    return decision


def published_stage_result(stage, input_file_ids, native_artifacts=()):
    text = "".join(stage.get("public_text", ()))
    artifacts = list(stage.get("public_artifacts", ()))
    native_ids = attachment_ids(native_artifacts)
    for artifact in native_artifacts:
        if artifact not in artifacts:
            artifacts.append(artifact)
        url = artifact.get("url") if isinstance(artifact, dict) else None
        if isinstance(url, str) and (match := re.fullmatch(r"/api/v1/files/([a-zA-Z0-9_-]+)(?:/content)?", url)):
            native_ids.append(match[1])
    known = set(input_file_ids) | set(stage.get("file_ids", ())) | set(native_ids)
    linked = re.findall(r"(?<![\w./])/?api/v1/files/([a-zA-Z0-9_-]+)(?=/|[)\s]|$)", text)
    identifiers = list(dict.fromkeys(attachment_ids(artifacts) + native_ids + linked))
    if set(identifiers) - known:
        raise ValueError("Опубликованный файл не подтверждён в этом ходе.")
    if not text.strip() and not artifacts:
        raise ValueError("Специалист завершил этап без результата.")
    result = {"result": text, "file_ids": identifiers}
    if artifacts:
        result["artifacts"] = artifacts
    return result


def stage_stream(response, state, *, review, private=False, on_decision=None, on_abort=None):
    from starlette.responses import StreamingResponse

    async def generate():
        text = []
        artifacts = []
        pending_events = []
        tools_pending = False
        outcome = None
        async with aclosing(stage_events(response)) as events:
            async for event in events:
                if state.get("stopped"):
                    return
                if outcome != "failed":
                    outcome = routing_completion_status(event) or outcome
                kind = event.get("type", "")
                choices = event.get("choices") or []
                if choices:
                    choice = choices[0]
                    delta = choice.get("delta") or choice.get("message") or {}
                    if delta.get("content"):
                        content = delta["content"]
                        if isinstance(content, str):
                            text.append(content)
                        elif isinstance(content, list):
                            for part in content:
                                if part.get("type") in {"text", "output_text"}:
                                    text.append(part["text"])
                                else:
                                    artifacts.append(part)
                    artifacts.extend(delta.get("files") or [])
                    calls = delta.get("tool_calls")
                    if calls:
                        tools_pending = True
                        if not private:
                            pending_events.append(stage_chunk(calls=calls))
                        delta = {key: value for key, value in delta.items() if key != "tool_calls"}
                    if private:
                        continue
                    choice = {k: v for k, v in choice.items() if k != "message"}
                    event = {**event, "choices": [{**choice, "delta": delta, "finish_reason": None}]}
                elif (event.get("item") or {}).get("type") == "function_call" or kind.startswith("response.function_call_"):
                    tools_pending = True
                    if not private:
                        pending_events.append(event)
                    continue
                elif kind == "response.output_text.delta":
                    text.append(event["delta"])
                elif kind == "response.completed":
                    document = event["response"]
                    if not text:
                        final_text = "".join(part["text"] for item in document.get("output", [])
                                             for part in item.get("content", []) if part.get("type") == "output_text")
                        text.append(final_text)
                        if final_text and not private:
                            yield stage_sse(stage_chunk(final_text))
                    tools_pending |= any(item.get("type") == "function_call" for item in document.get("output", []))
                    if tools_pending:
                        if not private:
                            pending_events.append(event)
                    continue
                if not private:
                    yield stage_sse(event)
        if state.get("stopped"):
            return
        if outcome not in {"completed", "tools_pending"} or (tools_pending and outcome != "tools_pending"):
            raise ValueError("Этап прерван до завершения ответа.")
        if not private:
            stage = state["stages"][-1]
            stage.setdefault("public_text", []).extend(text)
            stage.setdefault("public_artifacts", []).extend(artifacts)
        if private and outcome == "tools_pending":
            if state.get("review_tools_disabled"):
                raise ValueError("Лимит инструментов исчерпан. Оставшееся действие не выполнено.")
            calls = [c for c in state["audit"] if c["generation"] == state["generation"]]
            allowed = {"read_routing_profile", "lite_delegate"}
            if state.get("router_todos_available"):
                allowed.add("write_todos")
            if len(calls) != 1 or calls[0]["name"] not in allowed:
                raise ValueError("Недопустимый управляющий вызов Router.")
            call = calls[0]
            yield stage_sse(stage_chunk(calls=[{"index": 0, "type": "function", "id": call["id"],
                "function": {"name": call["name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False)}}],
                reason="tool_calls"))
        elif tools_pending and outcome == "tools_pending":
            for event in pending_events:
                yield stage_sse(event)
            yield stage_sse(stage_chunk(reason="tool_calls"))
        elif outcome != "completed":
            raise ValueError("Этап прерван до завершения ответа.")
        elif private:
            decision = parse_stage_decision("".join(text))
            if decision == {"decision": "finish"}:
                open_steps = [step["action"] for step in (state.get("handoff_plan") or {}).get("steps", [])
                              if step.get("status") not in {"completed", "cancelled"}]
                if open_steps:
                    decision = {"decision": "blocked", "message": "Нет подтверждения выполнения: " + ", ".join(open_steps)}
            blocked = decision.get("decision") == "blocked" and isinstance(decision.get("message"), str)
            published = state["stages"][-1].get("result", {}).get("result", "") if blocked else ""
            if blocked and decision["message"] == "" and published.strip():
                decision["message"] = published.strip()
            if decision != {"decision": "finish"} and not (blocked and decision["message"].strip()):
                raise ValueError("Router не подтвердил исход запроса.")
            if on_decision:
                await on_decision(decision)
            if state.get("stopped"):
                return
            if blocked:
                message = decision["message"].strip()
                if message != published.strip() and message not in (line.strip() for line in published.splitlines()):
                    yield stage_sse(stage_chunk("\n\n" + message))
            yield stage_sse(stage_chunk(reason="stop"))
        else:
            decision = await review()
            async with aclosing(decision.body_iterator) as continuation:
                async for chunk in continuation:
                    yield chunk
            return
        yield "data: [DONE]\n\n"

    async def guarded():
        try:
            async with aclosing(generate()) as stream:
                async for chunk in stream:
                    yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            if on_abort:
                await on_abort("cancelled")
            raise
        except Exception:
            if on_abort:
                await on_abort("failed")
            raise

    return StreamingResponse(guarded(), media_type="text/event-stream")

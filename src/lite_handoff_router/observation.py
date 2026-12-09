"""Inspect model streams and preserve tool and usage evidence as they pass through."""

import asyncio
from copy import deepcopy
import json
from uuid import uuid4

from .provider_errors import ProviderContextOverflow, provider_error, provider_event_error
from .stream_lines import StreamLines

INITIAL_STREAM_LIMIT = 65536


def initial_completion_event(line):
    if not line.startswith(b"data:"):
        return False
    try:
        event = json.loads(line[5:])
    except ValueError:
        return True
    if not isinstance(event, dict):
        return True
    if error := provider_event_error(event):
        failure = provider_error(error)
        if isinstance(failure, ProviderContextOverflow):
            raise failure
        return True
    kind = event.get("type")
    if kind and kind not in {"response.created", "response.in_progress"}:
        return True
    return any(
        choice.get("finish_reason") or
        any(value for key, value in (choice.get("delta") or {}).items() if key != "role")
        for choice in event.get("choices") or ()
    )


async def check_initial_stream(response):
    """Catch context overflow before exposing any model output to Open WebUI."""
    if not hasattr(response, "body_iterator"):
        return response
    stream = aiter(response.body_iterator)
    prefix = []
    framer = StreamLines()
    try:
        async for chunk in stream:
            prefix.append(chunk)
            chunk_bytes = chunk.encode() if isinstance(chunk, str) else chunk
            if framer.received + len(chunk_bytes) > INITIAL_STREAM_LIMIT:
                break
            if any(initial_completion_event(line) for line in framer.feed(chunk_bytes)):
                break
        else:
            for line in framer.finish():
                initial_completion_event(line)
    except BaseException:
        if hasattr(stream, "aclose"):
            await stream.aclose()
        raise

    async def replay():
        try:
            for chunk in prefix:
                yield chunk
            async for chunk in stream:
                yield chunk
        finally:
            if hasattr(stream, "aclose"):
                await stream.aclose()

    response.body_iterator = replay()
    return response


def routing_completion_status(event):
    if event.get("status") in {"failed", "incomplete", "cancelled"} or provider_event_error(event) or event.get("type") in {"response.failed", "response.incomplete"}:
        return "failed"
    if event.get("type") == "response.completed":
        output = (event.get("response") or {}).get("output") or []
        return "tools_pending" if any(item.get("type") == "function_call" for item in output) else "completed"
    reasons = {choice.get("finish_reason") for choice in event.get("choices") or ()}
    if reasons & {"length", "content_filter"}:
        return "failed"
    if reasons & {"tool_calls", "function_call"}:
        return "tools_pending"
    if "stop" in reasons:
        return "completed"
    return None


def normalize_stage_call_ids(response, state, generation, executor):
    """Allocate OWUI IDs within one assistant message, before audit and native dispatch."""
    records = state.setdefault("stage_call_ids", {})
    slots = {}

    def assign(call, field, slot):
        raw = call.get(field)
        if not raw:
            return False
        if slot not in slots:
            native = raw
            while native in records:
                native = "call_" + uuid4().hex[:24]
            slots[slot] = native
            records[native] = {"provider_id": raw, "generation": generation,
                               "stage": len(state.get("stages", ())), "executor": deepcopy(executor)}
        native = slots[slot]
        if records[native]["provider_id"] != raw:
            raise ValueError("Provider changed Tool call ID in the same slot")
        call[field] = native
        return native != raw

    def project(data):
        changed = False
        for choice in data.get("choices") or ():
            msg = choice.get("delta") or choice.get("message") or {}
            for ordinal, call in enumerate(msg.get("tool_calls") or ()):
                slot = ("chat", choice.get("index", 0), call.get("index", ordinal))
                changed |= assign(call, "id", slot)
        def project_item(item, index):
            if item.get("type") == "function_call":
                return assign(item, "call_id" if item.get("call_id") else "id", ("responses", index))
            return False
        if isinstance(data.get("item"), dict):
            changed |= project_item(data["item"], data.get("output_index", 0))
        for index, item in enumerate((data.get("response") or data).get("output") or ()):
            changed |= project_item(item, index)
        return changed

    if isinstance(response, dict):
        project(response)
    elif hasattr(response, "body_iterator"):
        original = response.body_iterator

        def project_line(line):
            if line.startswith(b"data:"):
                try:
                    data = json.loads(line[5:])
                except ValueError:
                    pass
                else:
                    if isinstance(data, dict) and project(data):
                        return b"data: " + json.dumps(data, ensure_ascii=False).encode()
            return line

        async def stream():
            framer = StreamLines()
            try:
                async for chunk in original:
                    lines = framer.feed(chunk)
                    if lines:
                        yield b"".join(project_line(line) + b"\n" for line in lines)
                for line in framer.finish():
                    yield project_line(line)
            finally:
                if hasattr(original, "aclose"):
                    await original.aclose()

        response.body_iterator = stream()
    return response


def observe_response(response, state, executor, *, on_usage=None, on_finish=None):
    state["generation"] = state.get("generation", 0) + 1
    generation = state["generation"]
    response = normalize_stage_call_ids(response, state, generation, executor)
    calls = {}
    finished = False
    usage = None
    routing_status = None

    def event(data):
        nonlocal usage, routing_status
        if on_finish:
            routing_status = routing_completion_status(data) or routing_status
        if on_usage:
            reported = data.get("usage")
            if not reported and data.get("type") == "response.completed":
                reported = (data.get("response") or {}).get("usage")
            if isinstance(reported, dict) and reported:
                usage = reported
        if finished:
            return
        for choice in data.get("choices", []):
            for ordinal, call in enumerate((choice.get("delta") or choice.get("message") or {}).get("tool_calls") or []):
                key = ("chat", choice.get("index", 0), call.get("index", ordinal))
                entry = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
                if call.get("id"):
                    entry["id"] = call["id"]
                function = call.get("function") or {}
                entry["name"] += function.get("name") or ""
                arguments = function.get("arguments") or ""
                entry["arguments"] += json.dumps(arguments) if isinstance(arguments, dict) else arguments
        item = data.get("item") or {}
        if item.get("type") == "function_call":
            key = ("responses", data.get("output_index", item.get("id")))
            entry = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
            entry.update(id=item.get("call_id") or item.get("id") or entry["id"],
                         name=item.get("name") or entry["name"])
            if item.get("arguments"):
                entry["arguments"] = item["arguments"]
        elif data.get("type") == "response.function_call_arguments.delta":
            key = ("responses", data.get("output_index"))
            entry = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
            entry["arguments"] += data.get("delta", "")
        if any(choice.get("finish_reason") for choice in data.get("choices", [])) \
                or data.get("type") in {"response.completed", "response.failed", "response.incomplete"}:
            finish()

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        for call in calls.values():
            try:
                arguments = json.loads(call["arguments"])
            except (TypeError, ValueError):
                arguments = None
            state.setdefault("audit", []).append({**call, "arguments": arguments,
                "generation": generation, "executor": deepcopy(executor)})

    if isinstance(response, dict):
        event(response)
        for ordinal, item in enumerate(response.get("output") or []):
            event({"output_index": ordinal, "item": item})
        finish()
        return response
    if not hasattr(response, "body_iterator"):
        return response
    original = response.body_iterator

    def consume(line):
        line = line.strip()
        if line.startswith(b"data:"):
            line = line[5:].strip()
        if line == b"[DONE]":
            finish()
        elif line:
            try:
                data = json.loads(line)
            except ValueError:
                return
            if isinstance(data, dict):
                event(data)

    async def stream():
        framer = StreamLines()
        routing_status_on_close = None
        try:
            async for chunk in original:
                for line in framer.feed(chunk):
                    consume(line)
                yield chunk
            for line in framer.finish():
                consume(line)
        except (asyncio.CancelledError, GeneratorExit):
            routing_status_on_close = "failed" if routing_status == "failed" else "cancelled"
            raise
        finally:
            finish()
            if hasattr(original, "aclose"):
                await original.aclose()
            if on_usage:
                await on_usage(usage)
            if on_finish:
                await on_finish(routing_status_on_close or routing_status or "incomplete")
    response.body_iterator = stream()
    return response


def intermediate_response(response):
    """Expose native tool calls while keeping intermediate prose out of chat."""
    failure = "Промежуточный агент завершил этап без вызова инструмента или возврата результата."

    def project(event):
        for choice in event.get("choices") or ():
            for key in ("delta", "message"):
                message = choice.get(key)
                if isinstance(message, dict):
                    for field in ("content", "reasoning", "reasoning_content", "refusal", "audio"):
                        message.pop(field, None)
        kind = event.get("type", "")
        if kind.startswith(("response.output_text.", "response.reasoning", "response.refusal.",
                            "response.content_part.")):
            return None
        if isinstance(event.get("item"), dict) and event["item"].get("type") in {"message", "reasoning"}:
            return None
        for obj in (event, event.get("response") or {}):
            if isinstance(obj.get("output"), list):
                obj["output"] = [item for item in obj["output"] if item.get("type") not in {"message", "reasoning"}]
        return event

    def has_call(event):
        return (any((choice.get("message") or choice.get("delta") or {}).get("tool_calls")
                    for choice in event.get("choices") or ())
                or (event.get("item") or {}).get("type") == "function_call"
                or any(item.get("type") == "function_call"
                       for item in (event.get("response") or event).get("output") or ()))

    if isinstance(response, dict):
        if routing_completion_status(response) == "failed":
            raise ValueError("Промежуточная генерация прервана.")
        if not has_call(response):
            raise ValueError(failure)
        return project(deepcopy(response))

    original = response.body_iterator

    async def stream():
        framer = StreamLines()
        seen_call = terminal = False

        def line_out(line):
            nonlocal seen_call, terminal
            if not line.startswith(b"data:"):
                return line + b"\n"
            raw = line[5:].strip()
            if raw == b"[DONE]":
                if not seen_call:
                    raise ValueError(failure)
                terminal = True
                return line + b"\n"
            event = json.loads(raw)
            seen_call = seen_call or has_call(event)
            status = routing_completion_status(event)
            if status == "failed":
                raise ValueError("Промежуточная генерация прервана.")
            if status:
                if not seen_call:
                    raise ValueError(failure)
                terminal = True
            visible = project(event)
            return b"data: " + json.dumps(visible, ensure_ascii=False).encode() + b"\n" if visible else b""

        try:
            async for chunk in original:
                for line in framer.feed(chunk):
                    yield line_out(line)
            for line in framer.finish():
                yield line_out(line)
            if not terminal:
                raise ValueError("Поток промежуточного агента оборвался.")
        finally:
            if hasattr(original, "aclose"):
                await original.aclose()

    response.body_iterator = stream()
    return response

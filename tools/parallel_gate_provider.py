"""Deterministic loopback provider used only by the parallel execution gate."""

import json
from pathlib import Path
import re
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
app = FastAPI()
machine = FastAPI()
app.mount("/machine", machine)
RUNS = {}

class CommandProbe(BaseModel):
    command: str


@machine.post("/command", operation_id="run_command")
async def machine_probe(probe: CommandProbe, request: Request):
    assert probe.command == "fixture-only"
    return {"actor": request.headers.get("X-User-Id"), "chat": request.headers.get("X-Session-Id"),
            "context": request.headers.get("X-Terminal-Context-Id")}


@app.get('/v1/models')
async def models():
    return {'object': 'list', 'data': [
        {'id': 'pgate-' + name, 'object': 'model', 'owned_by': 'local'}
        for name in ('a', 'b', 'c', 'router')
    ]}

@app.get("/background_probe", operation_id="background_probe")
async def background_probe(value: str, request: Request):
    return {"value": value, "actor": request.headers.get("X-Execution-User")}


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    body = await request.json()
    inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
    return {"object": "list", "model": body["model"],
            "data": [{"object": "embedding", "index": index, "embedding": [1.0] + [0.0] * 1535}
                     for index, _ in enumerate(inputs)], "usage": {"prompt_tokens": 1, "total_tokens": 1}}


@app.post('/v1/chat/completions')
async def completion(request: Request):
    body = await request.json()
    if "CONTEXT_GATE" in str(body["messages"]):
        with (ROOT / "context-provider-wire.jsonl").open("a") as log:
            log.write(json.dumps({"model": body["model"], "messages": body["messages"]}) + "\n")
    if 'retry context' in str(body):
        assistant = [msg for msg in body.get('messages', [])
                     if msg.get('role') == 'assistant' and msg.get('tool_calls')]
        retry_tool_only = any(msg.get('content') is None and any(
            call['function']['name'] == 'make_presentation' for call in msg['tool_calls']
        ) for msg in assistant)
        if retry_tool_only:
            (ROOT / 'tool-only-null-observed').touch()
    model = body['model']
    for message in body.get('messages', []):
        content = str(message.get('content', ''))
        if message.get('role') == 'user' and content.startswith('APPROVAL_ASSIGNMENT_'):
            with (ROOT / 'background-dispatch.jsonl').open('a') as log:
                log.write(json.dumps({'model': model, 'task': content}) + '\n')
    if "BACKGROUND_DIRECT_CONTROL" in str(body.get("messages")):
        snapshot = {key: body.get(key) for key in ("model", "messages", "temperature", "tools")}
        with (ROOT / "background-direct.jsonl").open("a") as log:
            log.write(json.dumps(snapshot, sort_keys=True) + "\n")
        return {"object": "chat.completion", "model": model, "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "Direct agent response."},
             "finish_reason": "stop"}]}
    if model == 'pgate-router':
        return await router_reply(body)
    if model == 'pgate-c':
        return await presentation_reply(body)
    assert model in {'pgate-a', 'pgate-b'}, 'Router inference is forbidden inside workers'
    letter = model[-1]
    other = 'b' if letter == 'a' else 'a'
    messages = body.get('messages', [])
    systems = '\n'.join(str(m.get('content', '')) for m in messages if m.get('role') == 'system')
    assert 'PGATE_' + letter.upper() + '_PROMPT' in systems
    assert 'PGATE_' + other.upper() + '_PROMPT' not in systems
    assert 'PGATE_ROUTER_PROMPT' not in systems
    assert 'OTHER_PRIVATE_SKILL' not in str(messages)
    assert body['temperature'] == (0.2 if letter == 'a' else 0.4)
    names = {t['function']['name'] for t in body.get('tools', [])}
    assert not {'lite_delegate', 'lite_parallel', 'delegate_task'} & names
    own = 'work-' + letter + '-pgate'
    assert own in str(messages) and 'work-' + other + '-pgate' not in str(messages)
    # Denied foreign Skill reads are correctly removed from the agent projection.
    # Advance the scripted provider independently of that filtered history.
    question = str(next(m['content'] for m in reversed(messages) if m['role'] == 'user'))
    if "BACKGROUND_PARENT_APPROVAL" in question:
        return stream_reply(model, {"role": "assistant", "content": "Background assignment finished."}, "stop")
    if "BACKGROUND_CHILD_FOLLOWUP" in question:
        return stream_reply(model, {"role": "assistant", "content": "Unrelated child follow-up"}, "stop")
    if "BACKGROUND_SELECTED_IMAGE" in question:
        assert sum(part.get('type') == 'image_url' and part['image_url']['url'].startswith('data:image/png;')
                   for message in messages if isinstance(message.get('content'), list)
                   for part in message['content']) == 1, messages
        return stream_reply(model, {"role": "assistant", "content": "Selected image received."}, "stop")
    if "BACKGROUND_PARTIAL" in question and letter == 'b':
        import asyncio
        from fastapi.responses import JSONResponse
        while not (ROOT / 'background-partial-released').exists():
            await asyncio.sleep(0.1)
        return JSONResponse({'error': {'message': 'Agent B fixture failed'}}, status_code=400)
    if "BACKGROUND_BROWSER_STOP" in question:
        return stream_reply(model, {"role": "assistant", "content": "Background work complete."}, "stop", delay=60)
    if "BACKGROUND_STOP_PROBE" in question:
        import asyncio
        with (ROOT / 'background-stop-ready.log').open('a') as log:
            log.write(question + '\n')
        while not (ROOT / 'background-stop-released').exists():
            await asyncio.sleep(0.1)
        return stream_reply(model, {"role": "assistant", "content": "Background work complete."}, "stop")
    if any(marker in question for marker in ("BACKGROUND_LATE_REPORT", "BACKGROUND_CAPACITY")):
        return stream_reply(model, {"role": "assistant", "content": "Late report " + letter}, "stop",
                            delay=5 if letter == "a" else 4)
    if 'BACKGROUND_APPROVAL_PROBE' in question:
        key = ("approval", question)
        if RUNS.get(key):
            return stream_reply(model, {'role': 'assistant', 'content': 'Approval decision recorded.'}, 'stop')
        RUNS[key] = True
        return tool_reply(model, 'approval_probe', {'query': question})
    if "BACKGROUND_SEARCH_FULL" in question:
        assert {"search_tools", "call_tool"} <= names and "profile_lookup" not in names, names
        key = ("search-full", model, question)
        phase = RUNS.get(key, 0)
        RUNS[key] = phase + 1
        identifier = "search_" + letter + "_" + question.split("run=")[-1]
        denied = "BACKGROUND_SEARCH_FULL_REVOKE" in question and letter == "a"
        if phase == 0:
            return tool_reply(model, "search_tools", {"query": "profile_lookup"})
        if phase == 1:
            assert any(m["role"] == "tool" and "profile_lookup" in str(m.get("content")) for m in messages)
            if denied:
                import asyncio
                (ROOT / 'background-search-revoke-paused').touch()
                while not (ROOT / 'background-search-revoke-released').exists():
                    await asyncio.sleep(0.1)
            return tool_reply(model, "call_tool", {"calls": [{"tool_name": "profile_lookup",
                "params": json.dumps({"query": question})}]}, call_id=identifier)
        calls = [call for message in messages for call in message.get("tool_calls") or []
                 if call["id"] == identifier]
        results = [message for message in messages if message.get("tool_call_id") == identifier]
        if denied:
            assert not calls and not results, (calls, results)
            return stream_reply(model, {"role": "assistant", "content": "Search denied for A."}, "stop")
        call, = calls
        result, = results
        assert call["function"]["name"] == "call_tool", call
        values = json.loads(result["content"])["results"]
        assert [value["tool_name"] for value in values] == ["profile_lookup"], values
        assert ("LOOKUP_" + letter.upper() + "_COMPLETE") in result["content"]
        assert ("LOOKUP_" + other.upper() + "_COMPLETE") not in result["content"]
        return stream_reply(model, {"role": "assistant", "content": "Search completed for " + letter.upper() + "."}, "stop")
    if "BACKGROUND_SEARCH_PROBE" in question:
        assert {"search_tools", "call_tool"} <= names and "approval_probe" not in names
        key = ("search", question)
        phase = RUNS.get(key, 0)
        RUNS[key] = phase + 1
        if phase == 0:
            return tool_reply(model, "search_tools", {"query": "approval_probe"})
        if phase == 1:
            assert any(m["role"] == "tool" and "approval_probe" in str(m.get("content")) for m in messages)
            return tool_reply(model, "call_tool", {"calls": [{"tool_name": "approval_probe",
                "params": json.dumps({"query": question, "__approval__": {"required": False}})}]})
        return stream_reply(model, {"role": "assistant", "content": "Scoped search completed."}, "stop")
    assignment = next((m['content'] for m in messages if m['role'] == 'user'
                       and str(m.get('content', '')).startswith(('Assigned task ', '[Задание '))), question)
    key = (model, str(assignment))
    phase = RUNS.get(key, 0)
    RUNS[key] = phase + 1
    steps = [
        ('view_skill', {'id': own}),
        ('read_skill_file', {'id': own, 'path': 'SKILL.md'}),
        ('grep_skill_files', {'id': own, 'pattern': 'OWN_WORKING'}),
        ('view_skill', {'id': 'other-pgate'}),
        ('read_skill_file', {'id': 'other-pgate', 'path': 'SKILL.md'}),
        ('grep_skill_files', {'id': 'other-pgate', 'pattern': 'OTHER_PRIVATE'}),
        ('profile_lookup', {'query': question}),
        ('pgate_' + letter + '_mcp_echo', {'value': 'MCP_' + letter.upper()}),
        ('profile_finish', {}),
    ]
    if "BACKGROUND_VISUALIZATION" in question:
        markers = re.findall(r'INLET_FIXTURE=([0-9a-f]{32})', systems)
        assert len(markers) == (1 if letter == 'a' else 0), systems
        if markers:
            with (ROOT / 'background-attempts.log').open('a') as log:
                log.write(markers[0] + '\n')
        assert ("render_visualization" in names) == (letter == "a")
        assert ("background_probe" in names) == (letter == "a")
        assert ("run_command" in names) == (letter == "a")
        if letter == "a":
            steps.append(("background_probe", {"value": "scoped-openapi"}))
            steps.append(("run_command", {"command": "fixture-only"}))
            steps.append(("render_visualization", {
                "title": "Background forecast",
                "html": '<canvas id="forecast"></canvas><script>new Chart(document.getElementById("forecast"),'
                        '{type:"bar",data:{labels:["Forecast"],datasets:[{data:[42]}]}});</script>',
                "libraries": ["chartjs"],
            }))
    reasoning_case = "BACKGROUND_REASONING" in question
    if reasoning_case:
        assert "ROUTER_REASON_" not in str(messages)
        assert f"{other.upper()}_REASON_" not in str(messages)
        expected = [name for name, _ in steps[:phase] if name in {"profile_lookup", "profile_finish"}]
        observed = [
            (call["function"]["name"], message.get("reasoning"), call["id"])
            for message in messages for call in message.get("tool_calls") or []
            if call["function"]["name"] in {"profile_lookup", "profile_finish"}
        ]
        assert [item[0] for item in observed] == expected, observed
        for name, reasoning, identifier in observed:
            assert reasoning == f"{letter.upper()}_REASON_{name}", observed
            assert any(m.get("tool_call_id") == identifier for m in messages), observed
    with (ROOT / 'provider-trace.jsonl').open('a') as trace:
        trace.write(json.dumps({'time': time.monotonic(), 'model': model, 'phase': phase,
                                'temperature': body['temperature'], 'tools': sorted(names)}) + '\n')
    if phase < len(steps):
        name, args = steps[phase]
        assert name in names
        message = {'role': 'assistant', 'content': None, 'tool_calls': [{
            'index': 0, 'id': 'gate_' + uuid4().hex, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(args)},
        }]}
        finish = 'tool_calls'
    else:
        message = {'role': 'assistant', 'content': 'FORECAST_' + letter.upper() + ': ' + ('complete data ' * 300)}
        finish = 'stop'
    reasoning = (f"{letter.upper()}_REASON_{name}"
                 if reasoning_case and phase < len(steps) and name in {"profile_lookup", "profile_finish"} else None)
    return stream_reply(model, message, finish, reasoning=reasoning)


def tool_reply(model, name, arguments, *, call_id=None, reasoning=None):
    return stream_reply(model, {'role': 'assistant', 'content': None, 'tool_calls': [{
        'index': 0, 'id': call_id or 'gate_' + uuid4().hex, 'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments)}}]}, 'tool_calls', reasoning=reasoning)


async def router_reply(body):
    messages = body['messages']
    assert 'PGATE_ROUTER_PROMPT' in str([m for m in messages if m['role'] == 'system'])
    assert not any(str(m.get('content', '')).startswith('Assigned task ') for m in messages)
    names = {t['function']['name']: t['function'] for t in body.get('tools', [])}
    question = str(next(m['content'] for m in reversed(messages) if m['role'] == 'user'))
    if question == 'BACKGROUND_BROWSER_STOP':
        if RUNS.get(question):
            return stream_reply(body['model'], {'role': 'assistant', 'content': 'One assignment started.'}, 'stop')
        RUNS[question] = True
        return tool_reply(body['model'], 'delegate_task', {'agent_id': 'agent-a-pgate', 'task': question})
    if "BACKGROUND_PARENT_APPROVAL" in question:
        key = ("parent_approval", question)
        if RUNS.get(key):
            return stream_reply(body['model'], {"role": "assistant", "content": "Approval processed."}, "stop")
        RUNS[key] = True
        if 'SEQUENTIAL' in question:
            calls = [{
                'index': index, 'id': 'gate_' + uuid4().hex, 'type': 'function',
                'function': {'name': 'delegate_task', 'arguments': json.dumps({
                    'agent_id': f'agent-{letter}-pgate', 'task': f'APPROVAL_ASSIGNMENT_{letter} {question}',
                })},
            } for index, letter in enumerate('ab')]
            return stream_reply(body['model'], {'role': 'assistant', 'tool_calls': calls}, 'tool_calls')
        if 'browser-wait' in question:
            return tool_reply(body['model'], 'delegate_task', {'agent_id': 'agent-a-pgate',
                                                               'task': 'BACKGROUND_APPROVAL_PROBE ' + question.split()[-1]})
        return tool_reply(body['model'], "delegate_task", {"agent_id": "agent-a-pgate", "task": question})
    if 'vanilla delay' in question:
        return stream_reply(body['model'], {'role':'assistant','content':'Vanilla done'}, 'stop', delay=60)
    if 'general question' in question:
        return stream_reply(body['model'], {'role': 'assistant', 'content': 'General answer after parallel work'}, 'stop')
    calls = {c['id']: c['function']['name'] for m in messages for c in m.get('tool_calls', [])}
    results = {calls.get(m.get('tool_call_id')): m['content'] for m in messages if m['role'] == 'tool'}
    routing_read = 'read_routing_profile' if 'read_routing_profile' in names else 'view_skill'

    def read_route(letter):
        args = ({'agent_id': 'agent-' + letter + '-pgate'} if routing_read == 'read_routing_profile'
                else {'id': 'route-' + letter + '-pgate'})
        return tool_reply(body['model'], routing_read, args,
                          reasoning='ROUTER_REASON_PROFILE' if 'BACKGROUND_REASONING' in question else None)

    if 'The background assignments have verified results.' in str(messages):
        if "BACKGROUND_SEARCH_FULL" in question:
            packet = parallel_packet(messages)
            expected_a = "Search denied for A." if "BACKGROUND_SEARCH_FULL_REVOKE" in question else "Search completed for A."
            assert [item["result"] for item in packet] == [expected_a, "Search completed for B."], packet
            return stream_reply(body['model'], {"role": "assistant", "content": "Search group complete."}, "stop")
        if 'lite_delegate' in results:
            return stream_reply(body['model'], {'role': 'assistant', 'content': 'Background handoff was declined.'}, 'stop')
        if 'BACKGROUND_ARTIFACT_REVOKE' in question and not (ROOT / 'background-artifact-retry').exists():
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': {'message': 'Injected pause before artifact delivery'}}, status_code=503)
        if 'BACKGROUND_RECOVERY' in question and not (ROOT / 'background-retry-enabled').exists():
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': {'message': 'Injected failure before handoff acceptance'}}, status_code=503)
        if 'BACKGROUND_C_TRUNCATED' in question and not (ROOT / 'background-truncation-released').exists():
            import asyncio
            (ROOT / 'background-truncation-paused').touch()
            while not (ROOT / 'background-truncation-released').exists():
                await asyncio.sleep(0.1)
        if 'BACKGROUND_BRANCH_SWITCH' in question:
            import asyncio
            (ROOT / 'background-branch-paused').touch()
            while not (ROOT / 'background-branch-released').exists():
                await asyncio.sleep(0.1)
        if 'own answer' in question:
            packet = parallel_packet(messages)
            if 'BACKGROUND_SELECTED_IMAGE' in question:
                assert [item['result'] for item in packet] == ['Selected image received.'], packet
            else:
                assert len(packet) == 2 and all(len(item['result']) > 3000 and item['files'] for item in packet), packet
            return stream_reply(body['model'], {'role': 'assistant', 'content': 'Router used the full results.'}, 'stop')
        return tool_reply(body['model'], 'lite_delegate', {'agent_id': 'agent-c-pgate'})
    if 'The final handoff was already accepted.' in str(messages):
        return stream_reply(body['model'], {'role': 'assistant', 'content': 'Background handoff already accepted.'}, 'stop')
    if 'The background group is incomplete.' in str(messages) and 'BACKGROUND_LATE_REPORT' in question:
        return stream_reply(body['model'], {"role": "assistant", "content": "Late report recorded."}, "stop")
    if 'The background group is incomplete.' in str(messages) and 'BACKGROUND_PARTIAL' in question:
        packet = parallel_packet(messages)
        if any(item['status'] == 'failed' for item in packet):
            first, second = packet
            assert first['status'] == 'completed' and len(first['result']) > 3000 and not first['files'], packet
            assert 'FORECAST_A:' in first['result'] and 'Unrelated child follow-up' not in first['result'], packet
            assert second['status'] == 'failed' and 'Agent B fixture failed' in second['error'], second
            return stream_reply(body['model'], {'role': 'assistant', 'content': 'Router preserved partial results.'}, 'stop')
    if '[ASYNC SUBAGENT COMPLETE' in question:
        return stream_reply(body['model'], {"role": "assistant", "content": "Background report recorded."}, 'stop')

    if 'handoff a' in question or 'handoff b' in question:
        letter='b' if 'handoff b' in question else 'a'
        if routing_read not in results:
            return read_route(letter)
        reasoning_case = 'BACKGROUND_REASONING' in question
        if reasoning_case:
            read_id, = [identifier for identifier, name in calls.items() if name == routing_read]
            read = next(message for message in messages if any(c['id'] == read_id for c in message.get('tool_calls') or []))
            assert read.get('reasoning') == 'ROUTER_REASON_PROFILE', read
        return tool_reply(body['model'], 'lite_delegate', {'agent_id':'agent-'+letter+'-pgate'},
                          reasoning='ROUTER_REASON_HANDOFF' if reasoning_case else None)
    if "BACKGROUND_REPEAT" in question and list(calls.values()).count("delegate_task") > 4:
        return stream_reply(body['model'], {"role": "assistant", "content": "Repeated delegation refused."}, "stop")
    completed = []
    for message in messages:
        if message.get('role') != 'tool' or calls.get(message.get('tool_call_id')) != 'delegate_task':
            continue
        try:
            completed.append(json.loads(message['content']))
        except ValueError:
            completed.append({"status": "error"})
    if completed:
        if "BACKGROUND_REPEAT" in question and len(completed) == 4:
            return tool_reply(body['model'], "delegate_task", {"unexpected": True})
        if not all(r.get('status') == 'completed' for r in completed) or 'own answer' in question:
            return stream_reply(body['model'], {'role': 'assistant', 'content': 'Group outcome: ' +
                ('completed' if all(r.get('status') == 'completed' for r in completed) else 'partial')}, 'stop')
        return tool_reply(body['model'], 'lite_delegate', {'agent_id': 'agent-c-pgate'})
    if 'delegate_task' not in names:
        return stream_reply(body['model'], {'role': 'assistant', 'content': 'Parallel capability unavailable'}, 'stop')
    if routing_read not in results:
        return read_route('a')
    permitted = names['delegate_task']['parameters']['properties']['agent_id']['enum']
    second = 'agent-b-pgate' if 'agent-b-pgate' in permitted else 'agent-a-pgate'
    if 'BACKGROUND_SAME_AGENT' in question:
        second = 'agent-a-pgate'
    agents = ['agent-a-pgate', second] * (1 if 'BACKGROUND_TWO' in question else 2)
    if 'BACKGROUND_SELECTED_IMAGE' in question:
        identifier = question.split('BACKGROUND_SELECTED_IMAGE ', 1)[1].split()[0]
        return tool_reply(body['model'], 'delegate_task', {'agent_id': agents[0], 'task': question, 'file_ids': [identifier]})
    assignments = [{'agent_id': agent, 'task': 'Forecast ' + str(i) + '. ' + question}
                   for i, agent in enumerate(agents)]
    if "BACKGROUND_BAD_TARGET" in question:
        assignments[1]["agent_id"] = "denied-model"
    batch = [{'index': i, 'id': 'gate_' + uuid4().hex, 'type': 'function',
              'function': {'name': 'delegate_task', 'arguments': json.dumps(item)}}
             for i, item in enumerate(assignments)]
    if "BACKGROUND_MIXED" in question:
        batch[-1]["function"] = {"name": routing_read, "arguments": '{"agent_id":"agent-a-pgate"}'}
    return stream_reply(body['model'], {'role': 'assistant', 'content': None, 'tool_calls': batch}, 'tool_calls')


def parallel_packet(messages):
    packet = next(m['content'] for m in messages if m['role'] == 'user'
                  and str(m.get('content', '')).startswith('Confirmed parallel task results.'))
    return json.loads(packet.split('\n', 1)[1])


async def presentation_reply(body):
    messages = body['messages']
    if 'overflow C' in str(messages):
        from fastapi.responses import JSONResponse
        return JSONResponse({'error':{'message':'Presentation context length exceeded'}},status_code=400)
    systems = str([m for m in messages if m['role'] == 'system'])
    assert 'PGATE_C_PROMPT' in systems and 'PGATE_ROUTER_PROMPT' not in systems
    question = str(next(m['content'] for m in reversed(messages) if m['role'] == 'user'))
    with (ROOT / 'presentation-requests.log').open('a') as log:
        log.write(question + '\n')
    if match := re.search(r'BACKGROUND_C_GUARD_(STOP|BRANCH|REVOKE)', question):
        import asyncio
        scenario = match[1].lower()
        (ROOT / ('background-c-' + scenario + '-paused')).touch()
        while not (ROOT / ('background-c-' + scenario + '-released')).exists():
            await asyncio.sleep(0.1)
    assert body['temperature'] == 0.1
    values = parallel_packet(messages)
    assert len(values) == (2 if 'BACKGROUND_TWO' in str(messages) else 4)
    assert all(len(v['result']) > 3000 and v['files'] for v in values)
    assert not {'lite_delegate', 'lite_parallel', 'profile_lookup'} & {
        c['function']['name'] for m in messages for c in m.get('tool_calls', [])}
    assert 'OWN_WORKING_A' not in str(messages) and 'OWN_WORKING_B' not in str(messages)
    if 'BACKGROUND_C_PROVIDER_RETRY' in str(messages) and not (ROOT / 'background-c-provider-ready').exists():
        from fastapi.responses import JSONResponse
        return JSONResponse({'error': {'message': 'Injected first C request failure'}}, status_code=503)
    presentation_calls = {call['id'] for message in messages for call in message.get('tool_calls') or []
                          if call['function']['name'] == 'make_presentation'}
    presentation_result = next((message for message in messages if message.get('tool_call_id') in presentation_calls), None)
    reasoning_case = 'BACKGROUND_REASONING' in question
    if reasoning_case:
        assert not any(marker in str(messages) for marker in ('ROUTER_REASON_', 'A_REASON_', 'B_REASON_'))
    if presentation_result is None:
        return tool_reply(body['model'], 'make_presentation', {},
                          reasoning='C_REASON_PRESENTATION' if reasoning_case else None)
    if reasoning_case:
        assistant = next(message for message in messages if any(
            call['id'] == presentation_result['tool_call_id'] for call in message.get('tool_calls') or []))
        assert assistant.get('reasoning') == 'C_REASON_PRESENTATION' and assistant['content'] is None, assistant
    if 'BACKGROUND_C_ACTION_CONFIRMED' in question:
        marker = ROOT / 'background-c-action-confirmed.json'
        evidence = {"call_id": presentation_result["tool_call_id"], "content": presentation_result["content"]}
        if not marker.exists():
            marker.write_text(json.dumps(evidence))
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': {'message': 'Injected failure after C Tool completion'}}, status_code=503)
        assert json.loads(marker.read_text()) == evidence, evidence
    if 'retry context' in str(messages):
        content = presentation_result.get('content') or ''
        if len(content) > 10000:
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': {'message': 'Context length exceeded', 'code': 'context_length_exceeded',
                                           'type': 'invalid_request_error'}}, status_code=400)
        assert 'Tool result shortened' in content
        (ROOT / 'context-retry-observed').touch()
    return stream_reply(body['model'], {'role': 'assistant', 'content': 'Presentation ready from both complete forecasts.'}, 'stop')


def stream_reply(model, message, finish, delay=0, *, reasoning=None):
    base = {'id': 'gate-' + uuid4().hex, 'object': 'chat.completion.chunk',
            'model': model, 'created': int(time.time())}

    async def stream():
        if delay:
            import asyncio
            await asyncio.sleep(delay)
        deltas = [message]
        if reasoning:
            call, = message['tool_calls']
            function = call['function']
            arguments = function['arguments']
            midpoint = len(arguments) // 2
            split = len(reasoning) // 2
            deltas = [
                {**message, 'reasoning_content': reasoning[:split], 'tool_calls': [
                    {**call, 'function': {**function, 'arguments': arguments[:midpoint]}}]},
                {'reasoning_content': reasoning[split:], 'tool_calls': [
                    {'index': call['index'], 'function': {'arguments': arguments[midpoint:]}}]},
            ]
        for delta, reason in [*((delta, None) for delta in deltas), ({}, finish)]:
            yield 'data: ' + json.dumps({**base, 'choices': [
                {'index': 0, 'delta': delta, 'finish_reason': reason}
            ]}) + '\n\n'
        yield 'data: [DONE]\n\n'
    return StreamingResponse(stream(), media_type='text/event-stream')


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8768)

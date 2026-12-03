"""Deterministic loopback provider used only by the parallel execution gate."""

import json
from pathlib import Path
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

ROOT = Path(__file__).resolve().parent
app = FastAPI()
RUNS = {}


@app.get('/v1/models')
async def models():
    return {'object': 'list', 'data': [
        {'id': 'pgate-' + name, 'object': 'model', 'owned_by': 'local'}
        for name in ('a', 'b', 'c', 'router')
    ]}


@app.post('/v1/chat/completions')
async def completion(request: Request):
    body = await request.json()
    if 'retry context' in str(body):
        assistant = [msg for msg in body.get('messages', [])
                     if msg.get('role') == 'assistant' and msg.get('tool_calls')]
        retry_tool_only = any(msg.get('content') is None and any(
            call['function']['name'] == 'make_presentation' for call in msg['tool_calls']
        ) for msg in assistant)
        if retry_tool_only:
            (ROOT / 'tool-only-null-observed').touch()
    model = body['model']
    if model == 'pgate-router':
        return router_reply(body)
    if model == 'pgate-c':
        return presentation_reply(body)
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
    return stream_reply(model, message, finish)


def tool_reply(model, name, arguments):
    return stream_reply(model, {'role': 'assistant', 'content': None, 'tool_calls': [{
        'index': 0, 'id': 'gate_' + uuid4().hex, 'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments)}}]}, 'tool_calls')


def router_reply(body):
    messages = body['messages']
    assert 'PGATE_ROUTER_PROMPT' in str([m for m in messages if m['role'] == 'system'])
    assert not any(str(m.get('content', '')).startswith('Assigned task ') for m in messages)
    names = {t['function']['name']: t['function'] for t in body.get('tools', [])}
    question = str(next(m['content'] for m in reversed(messages) if m['role'] == 'user'))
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
        return tool_reply(body['model'], routing_read, args)

    if 'handoff a' in question or 'handoff b' in question:
        letter='b' if 'handoff b' in question else 'a'
        if routing_read not in results:
            return read_route(letter)
        return tool_reply(body['model'],'lite_delegate',{'agent_id':'agent-'+letter+'-pgate'})
    completed = [json.loads(m['content']) for m in messages
                 if m.get('role') == 'tool' and calls.get(m.get('tool_call_id')) == 'delegate_task']
    if completed:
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
    assignments = [{'agent_id': agent, 'task': 'Forecast ' + str(i) + '. ' + question}
                   for i, agent in enumerate(['agent-a-pgate', second] * 2)]
    return stream_reply(body['model'], {'role': 'assistant', 'content': None, 'tool_calls': [
        {'index': i, 'id': 'gate_' + uuid4().hex, 'type': 'function',
         'function': {'name': 'delegate_task', 'arguments': json.dumps(item)}}
        for i, item in enumerate(assignments)]}, 'tool_calls')


def presentation_reply(body):
    messages = body['messages']
    if 'overflow C' in str(messages):
        from fastapi.responses import JSONResponse
        return JSONResponse({'error':{'message':'Presentation context length exceeded'}},status_code=400)
    systems = str([m for m in messages if m['role'] == 'system'])
    assert 'PGATE_C_PROMPT' in systems and 'PGATE_ROUTER_PROMPT' not in systems
    assert body['temperature'] == 0.1
    packet = next(m['content'] for m in messages if m['role'] == 'user'
                  and str(m.get('content', '')).startswith('Confirmed parallel task results.'))
    values = json.loads(packet.split('\n', 1)[1])
    assert len(values) == 4 and all(len(v['result']) > 3000 and v['files'] for v in values)
    assert not {'lite_delegate', 'lite_parallel', 'profile_lookup'} & {
        c['function']['name'] for m in messages for c in m.get('tool_calls', [])}
    assert 'OWN_WORKING_A' not in str(messages) and 'OWN_WORKING_B' not in str(messages)
    presentation_calls = {call['id'] for message in messages for call in message.get('tool_calls') or []
                          if call['function']['name'] == 'make_presentation'}
    presentation_result = next((message for message in messages if message.get('tool_call_id') in presentation_calls), None)
    if presentation_result is None:
        return tool_reply(body['model'], 'make_presentation', {})
    if 'retry context' in str(messages):
        content = presentation_result.get('content') or ''
        if len(content) > 10000:
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': {'message': 'Context length exceeded', 'code': 'context_length_exceeded',
                                           'type': 'invalid_request_error'}}, status_code=400)
        assert 'Tool result shortened' in content
        (ROOT / 'context-retry-observed').touch()
    return stream_reply(body['model'], {'role': 'assistant', 'content': 'Presentation ready from both complete forecasts.'}, 'stop')


def stream_reply(model, message, finish, delay=0):
    base = {'id': 'gate-' + uuid4().hex, 'object': 'chat.completion.chunk',
            'model': model, 'created': int(time.time())}

    async def stream():
        if delay:
            import asyncio
            await asyncio.sleep(delay)
        for delta, reason in ((message, None), ({}, finish)):
            yield 'data: ' + json.dumps({**base, 'choices': [
                {'index': 0, 'delta': delta, 'finish_reason': reason}
            ]}) + '\n\n'
        yield 'data: [DONE]\n\n'
    return StreamingResponse(stream(), media_type='text/event-stream')


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8768)

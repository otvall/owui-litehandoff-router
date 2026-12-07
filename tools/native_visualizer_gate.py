"""Prepare the disposable product gate for browser verification of visualizations."""

import json
from pathlib import Path

import parallel_acceptance as product
import parallel_gate as gate
from visualizer_acceptance import verify_assets


def set_visualizations(identifier, enabled, inline=False):
    model = next(row for row in gate.api('/api/v1/models/all') if row['id'] == identifier)
    meta = model['meta']
    meta['builtinTools'] = {**(meta.get('builtinTools') or {}), 'visualizations': enabled}
    if inline:
        for key, resource in (('toolIds', 'native_viz_inline_control'), ('skillIds', 'native-viz-inline-guide')):
            meta[key] = list(dict.fromkeys([*(meta.get(key) or []), resource]))
    gate.api('/api/v1/models/model/update', model)


def install():
    assert gate.ROOT == Path('/tmp/lhr-parallel-gate')
    assert gate.api('/api/version')['version'] == '0.13.5'
    assets = Path('/repo/tools/fixtures/inline_visualizer')
    verify_assets(assets)
    product.install(agent_test_filters=False)
    product.install_background_model("lhr-visual-background")
    source = assets / '2.2.3'
    product.upsert('tools', 'native_viz_inline_control', {
        'id': 'native_viz_inline_control', 'name': 'Pinned Inline Visualizer', 'meta': {},
        'content': (source / 'tool.py').read_text(), 'access_grants': [],
    })
    gate.api('/api/v1/tools/id/native_viz_inline_control/valves/update',
             {'security_level': 'offline', 'chime': False})
    product.upsert('skills', 'native-viz-inline-guide', {
        'id': 'native-viz-inline-guide', 'name': 'Inline Visualizer handbook', 'meta': {},
        'description': 'Pinned 2.2.3 fixture', 'content': (source / 'SKILL.md').read_text(), 'access_grants': [],
    })
    for identifier in ('lhr-parallel', 'agent-a-pgate', 'agent-b-pgate'):
        set_visualizations(identifier, True)
    tokens = json.loads(gate.STATE.read_text())
    gate.private_json(gate.ROOT / 'browser-accounts.json', {
        key: {field: tokens[key][field] for field in ('email', 'password')} for key in ('user', 'user2')
    })


if __name__ == '__main__':
    import os
    import sys

    assert os.environ.get('LHR_VISUAL_GATE_CONTAINER'), 'Run in the disposable browser fixture'
    if sys.argv[1:] == ['inline']:
        set_visualizations('agent-b-pgate', False, inline=True)
    else:
        install()

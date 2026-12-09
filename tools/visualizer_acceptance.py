"""Install and verify the pinned Visualizer in the single-route acceptance fixture."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / 'fixtures' / 'inline_visualizer'
COMMITS = {
    '2.1.1': '5f549492316505af4ec6f2de0bdee781b1e778a5',
    '2.2.3': 'bcc224db138b6901a8d4b99e7f8a8859bea5629b',
}

def transport():
    import acceptance_http
    return acceptance_http


def disposable():
    assert ROOT == Path("/tmp/lhr-terminal-gate"), "Use the disposable container directory"
    assert os.environ.get("LHR_DISPOSABLE_INSTANCE") == "lhr-single-route-managed-0135"
    gate = transport()
    assert gate.api("/api/version")["version"] == "0.13.5"
    return gate


def verify_assets(directory=ASSETS):
    manifest = json.loads((directory / 'manifest.json').read_text())
    expected = {f'{v}/{name}' for v in COMMITS for name in ('tool.py', 'SKILL.md')}
    assert {f['path'] for f in manifest['files']} == expected
    assert len(manifest['files']) == len(expected)
    for item in manifest['files']:
        version = item['tool_version']
        assert item['commit'] == COMMITS[version]
        name = Path(item['path']).name
        assert item['path'] == f'{version}/{name}'
        assert item['url'] == (
            'https://raw.githubusercontent.com/Classic298/open-webui-plugins/'
            f'{COMMITS[version]}/inline-visualizer-v2/{name}')
        data = (directory / item['path']).read_bytes()
        assert hashlib.sha256(data).hexdigest() == item['sha256'], item['path'] + ': SHA-256 mismatch'
        if name == 'tool.py':
            assert re.search(r'^version: ' + re.escape(version) + r'$', data.decode(), re.M)
        else:
            assert 'name: visualize' in data.decode()
    return manifest


def install(version, assets=ASSETS):
    verify_assets(assets)
    gate = disposable()
    tool_id = "single_route_visualizer"
    gate.api("/api/v1/tools/create", {"id": tool_id, "name": "Visualizer fixture", "meta": {},
             "content": (assets / version / "tool.py").read_text(), "access_grants": []})
    gate.api(f"/api/v1/tools/id/{tool_id}/valves/update", {"security_level": "offline", "chime": False})
    skill_id = "visualize"
    gate.api("/api/v1/skills/create", {"id": skill_id, "name": "Visualizer", "description": "Render a chart",
             "files": [{"path":"SKILL.md", "content": (assets / version / "SKILL.md").read_text()}],
             "meta": {}, "access_grants": []})
    model = next(m for m in gate.api("/api/v1/models/all") if m["id"] == "shared-fixture-a")
    model["meta"].update(toolIds=[tool_id], skillIds=[skill_id])
    gate.api("/api/v1/models/model/update", model)
    settings = gate.api("/api/v1/users/user/settings") or {}
    gate.api("/api/v1/users/user/settings/update", {**settings, "ui": {**(settings.get("ui") or {}),
             "iframeSandboxAllowSameOrigin": True, "iframeSandboxAllowScripts": True}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify-assets", "install"))
    args = parser.parse_args()
    if args.action == "install":
        install("2.2.3")
    else:
        verify_assets()

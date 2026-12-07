#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -n "${LHR_LEGACY_CONTEXT_GATE:-}" ]; then
    : "${LHR_LEGACY_DIST:?Set LHR_LEGACY_DIST to the saved pair of Functions}"
fi
stage=$(mktemp -d "${TMPDIR:-/tmp}/lhr-owui-gate.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/tools"
cp -R "$root/dist" "$stage/"
cp "$root"/tools/*.py "$stage/tools/"
cp -R "$root/tools/fixtures" "$stage/tools/"
set -- ${1:+"--mount" "type=bind,source=$1,target=/fixture" "-e" "LHR_MIGRATED_FIXTURE=1"}
if [ -n "${LHR_LEGACY_DIST:-}" ]; then
    set -- "$@" --mount "type=bind,source=$LHR_LEGACY_DIST,target=/legacy-dist,readonly"
fi
if [ -n "${LHR_GATE_CONTAINER:-}" ]; then
    set -- "$@" --name "$LHR_GATE_CONTAINER" -e PGATE_PROVIDER_URL=http://127.0.0.1:4000/v1 -e PGATE_PROVIDER_KEY
fi
network=none
browser_container=${LHR_BACKGROUND_GATE_CONTAINER:-${LHR_VISUAL_GATE_CONTAINER:-${LHR_LABELS_GATE_CONTAINER:-}}}
if [ -n "$browser_container" ]; then
    network=bridge
    set -- "$@" --name "$browser_container" -e LHR_BACKGROUND_GATE_CONTAINER -e LHR_VISUAL_GATE_CONTAINER -e LHR_LABELS_GATE_CONTAINER \
         -p 127.0.0.1::8080 -p 127.0.0.1::8768
fi
image=${LHR_LABELS_GATE_IMAGE:-ghcr.io/open-webui/open-webui:v0.13.5-slim}
docker run --rm --pull never --network "$network" "$@" \
    --mount "type=bind,source=$stage,target=/repo,readonly" \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo/tools:/app/backend \
    -e LHR_BACKGROUND_SMOKE -e LHR_MCP_TRACE -e LHR_LEGACY_CONTEXT_GATE \
    -w /app/backend --entrypoint sh "$image" -ec '
    export DATA_DIR=/tmp/lhr-parallel-gate/data
    export DATABASE_URL=sqlite:////tmp/lhr-parallel-gate/data/webui.db
    export WEBUI_SECRET_KEY=isolated-router-tests-only
    if [ "${LHR_MIGRATED_FIXTURE:-0}" = 1 ]; then
        export DATA_DIR=/fixture/data
        export DATABASE_URL=sqlite:////fixture/data/webui.db
        export WEBUI_SECRET_KEY=disposable-migration-fixture-only-2026
    fi
    mkdir -p /tmp/lhr-parallel-gate /tmp/lhr-acceptance
    cp /repo/tools/parallel_*.py /repo/tools/resource_acceptance.py /tmp/lhr-parallel-gate/
    cp /repo/tools/acceptance_server.py /repo/tools/acceptance_provider.py /tmp/lhr-acceptance/
    cp -R /repo/dist /tmp/lhr-parallel-gate/
    if [ -n "${LHR_LABELS_GATE_CONTAINER:-}" ]; then
        cp /repo/tools/labels_gate*.py /tmp/lhr-parallel-gate/
        python /tmp/lhr-parallel-gate/labels_gate_provider.py >/tmp/parallel-provider.log 2>&1 &
    elif [ -n "${LHR_VISUAL_GATE_CONTAINER:-}" ]; then
        cp /repo/tools/*visualizer*.py /tmp/lhr-parallel-gate/
        python /tmp/lhr-parallel-gate/native_visualizer_gate_provider.py >/tmp/parallel-provider.log 2>&1 &
    else
        python /tmp/lhr-parallel-gate/parallel_gate_provider.py >/tmp/parallel-provider.log 2>&1 &
    fi
    python /tmp/lhr-acceptance/acceptance_server.py >/tmp/mcp-provider.log 2>&1 &
    python - >/tmp/owui.log 2>&1 << "PY" &
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4
from native_environment import configure

secret = os.environ["WEBUI_SECRET_KEY"]
configure("data", Path(os.environ["DATA_DIR"]).parent)
os.environ["WEBUI_SECRET_KEY"] = secret
import uvicorn
from open_webui.main import app
from open_webui.models.config import Config

if os.environ.get("LHR_MCP_TRACE"):
    from open_webui.utils.mcp.client import MCPClient

    connect, disconnect = MCPClient.connect, MCPClient.disconnect
    lifecycle = Path("/tmp/lhr-acceptance/mcp-sessions.jsonl")

    def trace(action, identifier):
        with lifecycle.open("a") as log:
            log.write(json.dumps([action, identifier]) + "\n")

    async def tracked_connect(self, *args, **kwargs):
        await connect(self, *args, **kwargs)
        self.fixture_session_id = uuid4().hex
        trace("open", self.fixture_session_id)

    async def tracked_disconnect(self):
        await disconnect(self)
        if identifier := getattr(self, "fixture_session_id", None):
            trace("close", identifier)
            self.fixture_session_id = None

    MCPClient.connect = tracked_connect
    MCPClient.disconnect = tracked_disconnect

async def serve():
    await Config.upsert({
        "openai.enable": True, "openai.api_base_urls": ["http://127.0.0.1:8766/v1"],
        "openai.api_keys": ["local-test"], "ollama.enable": False,
        "chat.context_compaction.enable": False,
    })
    browser_gate = any(os.environ.get(key) for key in
                       ("LHR_BACKGROUND_GATE_CONTAINER", "LHR_VISUAL_GATE_CONTAINER", "LHR_LABELS_GATE_CONTAINER"))
    host = "0.0.0.0" if browser_gate else "127.0.0.1"
    await uvicorn.Server(uvicorn.Config(app, host=host, port=8080)).serve()

asyncio.run(serve())
PY
    trap "tail -n 45 /tmp/owui.log /tmp/parallel-provider.log /tmp/mcp-provider.log" EXIT
    cd /tmp/lhr-parallel-gate
    python - << "PY"
import json
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen

base = "http://127.0.0.1:8080"

def request(path, value=None):
    body = json.dumps(value).encode() if value else None
    with urlopen(Request(base + path, data=body, headers={"Content-Type": "application/json"}), timeout=5) as response:
        return json.load(response)

for _ in range(120):
    try:
        version = request("/api/version")["version"]
    except OSError:
        time.sleep(0.25)
        continue
    assert version == "0.13.5", version
    break
else:
    raise AssertionError("Disposable Open WebUI did not start")

provider = os.environ.get("PGATE_PROVIDER_URL")
if provider:
    for _ in range(240):
        try:
            auth = {"Authorization": "Bearer " + os.environ["PGATE_PROVIDER_KEY"]}
            with urlopen(Request(provider + "/models", headers=auth), timeout=2) as response:
                assert "pgate-router" in {item["id"] for item in json.load(response)["data"]}
            break
        except OSError:
            time.sleep(0.25)
    else:
        raise AssertionError("Disposable LiteLLM Proxy did not start")

if os.environ.get("LHR_MIGRATED_FIXTURE") == "1":
    account = request("/api/v1/auths/signin", {
        "email": "migration-admin@example.test", "password": "DisposableMigrationFixture-Only!",
    })
else:
    account = request("/api/v1/auths/signup", {
        "email": "parallel-admin@example.test", "password": "DisposableParallelGate-Only!", "name": "Gate admin",
    })
assert account["role"] == "admin"
token = Path("admin-token")
token.touch(mode=0o600)
token.write_text(account["token"])
PY
    python parallel_gate.py setup
    if [ -n "${LHR_BACKGROUND_SMOKE:-}" ] ||
        [ -z "${LHR_LABELS_GATE_CONTAINER:-}${LHR_VISUAL_GATE_CONTAINER:-}${LHR_LEGACY_CONTEXT_GATE:-}" ]; then
        python parallel_background_smoke.py
        if [ -n "${LHR_BACKGROUND_GATE_CONTAINER:-}" ]; then
            while [ ! -e browser.finished ]; do sleep 1; done
        fi
        exit 0
    fi
    if [ -n "${LHR_LABELS_GATE_CONTAINER:-}" ]; then
        python labels_gate.py
        printf "%s\n" "Tool labels gate ready"
    elif [ -n "${LHR_VISUAL_GATE_CONTAINER:-}" ]; then
        python native_visualizer_gate.py
        printf "%s\n" "Native visualizer gate ready"
    fi
    if [ -n "${LHR_LABELS_GATE_CONTAINER:-}${LHR_VISUAL_GATE_CONTAINER:-}" ]; then
        while [ ! -e browser.finished ]; do sleep 1; done
        trap - EXIT
        exit 0
    fi
    cp /legacy-dist/lite_handoff_router.py /legacy-dist/router_preparation.py dist/
    python resource_acceptance.py install
    if [ -n "${PGATE_PROVIDER_URL:-}" ]; then
        python parallel_context_gate.py
        trap - EXIT
        exit 0
    fi
    python resource_acceptance.py check
    python resource_acceptance.py lifecycle
    python resource_acceptance.py controls
    python - << "PY"
import parallel_acceptance as product
import parallel_gate as gate

config = gate.api("/api/v1/configs/export")
try:
    gate.api("/api/v1/configs/import", {"config": {"tools.output_max_chars": 80}})
    report = product.finish(product.start("parallel product"))
    message = report["message"]
    assert "OWUI truncated a routing Tool result" in str(message.get("error")), message
    names = [item.get("name") for item in message["output"]]
    assert names.count("delegate_task") == 4 and "lite_delegate" not in names, names
    assert len(report["children"]) <= 4, report["children"]
finally:
    gate.api("/api/v1/configs/import", {"config": config})
print("Truncated routing receipts surfaced a visible error with no retry or downstream handoff")
PY
    python parallel_context_gate.py
    trap - EXIT
'

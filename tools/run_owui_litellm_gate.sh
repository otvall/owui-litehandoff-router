#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
image=${LHR_LITELLM_IMAGE:?Set LHR_LITELLM_IMAGE to a local LiteLLM Proxy image or digest}
fixture=$(mktemp -d "${TMPDIR:-/tmp}/lhr-owui-litellm.XXXXXXXX")
name=${fixture##*/}
proxy="$name-proxy"
key="sk-$(openssl rand -hex 32)"
cleanup() {
    docker rm -f "$proxy" "$name" >/dev/null 2>&1 || :
    rm -rf "$fixture"
}
trap cleanup EXIT

{
    printf 'model_list:\n'
    for model in pgate-router pgate-a pgate-b pgate-c; do
        printf '  - model_name: %s\n    litellm_params:\n      model: openai/%s\n' "$model" "$model"
        printf '      api_base: http://127.0.0.1:8768/v1\n      api_key: local-fixture\n'
    done
    printf 'router_settings:\n  num_retries: 0\n'
} > "$fixture/config.yaml"

PGATE_PROVIDER_KEY="$key" LHR_GATE_CONTAINER="$name" sh "$root/tools/run_owui_parallel_gate.sh" &
runner=$!
for attempt in $(seq 1 80); do
    if [ "$(docker inspect --format '{{.State.Running}}' "$name" 2>/dev/null || :)" = true ]; then
        break
    fi
    kill -0 "$runner"
    sleep 0.25
done
LITELLM_MASTER_KEY="$key" docker run -d --pull never --name "$proxy" --network "container:$name" \
    --mount "type=bind,source=$fixture/config.yaml,target=/gate-config.yaml,readonly" \
    -e LITELLM_MASTER_KEY -e LITELLM_LOCAL_MODEL_COST_MAP=True -e LITELLM_TELEMETRY=False \
    "$image" --config /gate-config.yaml --host 127.0.0.1 --port 4000 >/dev/null
if ! wait "$runner"; then
    docker logs --tail 80 "$proxy"
    exit 1
fi

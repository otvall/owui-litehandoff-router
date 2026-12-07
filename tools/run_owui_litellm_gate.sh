#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
image=${LHR_LITELLM_IMAGE:?Set LHR_LITELLM_IMAGE to a local LiteLLM Proxy image or digest}
fixture=$(mktemp -d "${TMPDIR:-/tmp}/lhr-owui-litellm.XXXXXXXX")
name=${fixture##*/}
proxy="$name-proxy"
vector="$name-vector"
vector_image=${LHR_PGVECTOR_IMAGE:-pgvector/pgvector:0.8.7-pg17}
vector_password=$(openssl rand -hex 16)
printf 'scenario=litellm-current-context proxy_image=%s\n' "$image"
key="sk-$(openssl rand -hex 32)"
cleanup() {
    docker rm -f "$proxy" "$vector" "$name" >/dev/null 2>&1 || :
    rm -rf "$fixture"
}
trap cleanup EXIT

cat > "$fixture/config.yaml" <<'YAML'
general_settings:
  pass_through_endpoints:
    - path: /lhr-context/models
      target: http://127.0.0.1:8768/v1/models
      methods: [GET]
      auth: true
    - path: /lhr-context/chat/completions
      target: http://127.0.0.1:8768/v1/chat/completions
      methods: [POST]
      auth: true
YAML

LHR_CONTEXT_GATE=1 PGATE_PROVIDER_KEY="$key" LHR_GATE_CONTAINER="$name" \
    PGATE_PROVIDER_URL=http://127.0.0.1:4000/lhr-context \
    PGVECTOR_DB_URL="postgresql://postgres:$vector_password@127.0.0.1:5432/postgres" sh "$root/tools/run_owui_parallel_gate.sh" &
runner=$!
for attempt in $(seq 1 80); do
    if [ "$(docker inspect --format '{{.State.Running}}' "$name" 2>/dev/null || :)" = true ]; then
        break
    fi
    kill -0 "$runner"
    sleep 0.25
done
POSTGRES_PASSWORD="$vector_password" docker run -d --rm --pull never --name "$vector" --network "container:$name" \
    --tmpfs /var/lib/postgresql/data:rw,size=256m -e POSTGRES_PASSWORD "$vector_image" \
    -c listen_addresses=127.0.0.1 >/dev/null
LITELLM_MASTER_KEY="$key" docker run -d --pull never --name "$proxy" --network "container:$name" \
    --mount "type=bind,source=$fixture/config.yaml,target=/gate-config.yaml,readonly" \
    -e LITELLM_MASTER_KEY -e LITELLM_LOCAL_MODEL_COST_MAP=True -e LITELLM_TELEMETRY=False \
    "$image" --config /gate-config.yaml --host 127.0.0.1 --port 4000 >/dev/null
if ! wait "$runner"; then
    docker logs --tail 80 "$proxy"
    exit 1
fi

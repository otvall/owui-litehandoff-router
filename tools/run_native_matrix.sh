#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
image=ghcr.io/open-webui/open-webui@sha256:f5c36d2d6c39fa6dac100ef6907d741b9571ab3d7be2368a06fa6fc13c35e25f
printf 'scenario=native-release image=%s\n' "$image"
docker run --rm --pull never --network none \
    --mount "type=bind,source=$root,target=/repo,readonly" \
    --tmpfs /tmp:rw,exec,size=1024m \
    -e PYTHONPATH=/app/backend -e PYTHONDONTWRITEBYTECODE=1 \
    -w /app/backend --entrypoint sh "$image" -ec '
        mkdir /tmp/checkout
        cp -R /repo/src /repo/tests /repo/tools /repo/dist /repo/docs /repo/openspec \
            /repo/README.md /repo/pyproject.toml /tmp/checkout
        python /tmp/checkout/tools/run_native_tests.py --suite full --data-root /tmp/native --expect-version 0.13.5
    '

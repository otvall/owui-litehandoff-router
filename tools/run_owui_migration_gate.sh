#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
fixture=$(mktemp -d "${TMPDIR:-/tmp}/lhr-owui-migration.XXXXXXXX")
trap 'rm -rf "$fixture"' EXIT

old_image=ghcr.io/open-webui/open-webui:v0.13.3-slim
new_image=ghcr.io/open-webui/open-webui:v0.13.5-slim

run_fixture() {
    version=$1
    image=$2
    directory=$3
    mode=$4
    docker run --rm --network none --pull never \
        --mount "type=bind,source=$root,target=/repo,readonly" \
        --mount "type=bind,source=$directory,target=/fixture" \
        -e PYTHONPATH=/app/backend -e PYTHONDONTWRITEBYTECODE=1 -e "LHR_EXPECT_VERSION=$version" \
        -w /app/backend --entrypoint python "$image" /repo/tools/owui_migration_fixture.py "$mode"
}

mkdir "$fixture/source" "$fixture/restored" "$fixture/upgraded"
run_fixture 0.13.3 "$old_image" "$fixture/source" seed
# Copy the complete stopped SQLite instance, including any WAL and the upload.
cp -R "$fixture/source/." "$fixture/restored"
cp -R "$fixture/source/." "$fixture/upgraded"
run_fixture 0.13.3 "$old_image" "$fixture/restored" probe
run_fixture 0.13.5 "$new_image" "$fixture/upgraded" upgrade
if [ "${LHR_MIGRATION_PARALLEL:-0}" = 1 ]; then
    sh "$root/tools/run_owui_parallel_gate.sh" "$fixture/upgraded"
fi

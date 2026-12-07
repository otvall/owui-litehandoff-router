#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
source_dir=$(CDPATH= cd -- "${1:?Pass the patched and built Open WebUI checkout}" && pwd)
image=${2:-owui-local:0.13.5-lhr-background}

cd "$source_dir"
git apply --reverse --check "$root/patches/owui-0.13.5-background-chats-read-only.patch"

stage=$(mktemp -d "${TMPDIR:-/tmp}/lhr-owui-image.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/build" "$stage/backend/open_webui/routers" "$stage/backend/open_webui/utils"
cp -R build/_app "$stage/build/"
cp build/index.html "$stage/build/"
cp backend/open_webui/main.py "$stage/backend/open_webui/"
cp backend/open_webui/routers/chats.py "$stage/backend/open_webui/routers/"
cp backend/open_webui/utils/subagents.py "$stage/backend/open_webui/utils/"
docker build --file "$root/Dockerfile.owui-background" --tag "$image" "$stage"

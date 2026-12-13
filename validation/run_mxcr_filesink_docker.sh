#!/usr/bin/env bash
# Exercise one or six measured MXCR sources through the pinned FileSink runtime.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ ( $# != 3 && $# != 4 ) || $3 != result/* ]]; then
  echo 'Usage: run_mxcr_filesink_docker.sh FILESINK_IMAGE one|six|CONFIG.json result/NEW_DIR [SPEED]' >&2
  exit 2
fi
image=$1
mode=$2
out=$3
speed=${4:-1}
cd "$repo"
test ! -e "$out"
case "$mode" in
  one|six) cfg="mosaixReplayer/configs/mxcr_run540_${mode}.json" ;;
  *.json) cfg=$mode ;;
  *) echo 'Expected one, six or a source JSON config' >&2; exit 2 ;;
esac
test -f "$cfg"
sender_image=${TESTBENCH_IMAGE:-eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05}
container=$(docker run -d -v "$repo:/work" -w /work --entrypoint /opt/conda/bin/python   "$image" -B -m mosaixReplayer.mxcr_filesink capture "$cfg" "$out"   --binary /opt/nestdaq/bin/FileSink --timeout 60)
trap 'docker rm -f "$container" >/dev/null 2>&1 || true' EXIT
deadline=$((SECONDS + 60))
while [[ ! -f "$out/ready" ]]; do
  if (( SECONDS >= deadline )) || [[ $(docker inspect --format '{{.State.Running}}' "$container") != true ]]; then
    docker logs "$container" >&2
    exit 1
  fi
  sleep 0.1
done
docker run --rm --network "container:$container" --platform "${TESTBENCH_PLATFORM:-linux/amd64}"   -v "$repo:/work" -w /work "$sender_image"   bash -lc 'exec python3 -B -m mosaixReplayer.mxcr_filesink send "$1" --data-only --speed "$2"' pilot "$cfg" "$speed"   > "$out/send.json"
test "$(docker wait "$container")" = 0
test -f "$out/receipt.json"
cat "$out/receipt.json"

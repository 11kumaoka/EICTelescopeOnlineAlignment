#!/usr/bin/env bash
# Offline evaluation. No online run controller, MXCR replayer, TF builder or web server.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
inputs=${INPUT_DIR:-$repo/input/offline_alignment}
results=${RESULT_DIR:-$repo/result/offline_alignment}
py=${STUDY_PY:-${MOSAIX_PYTHON:-python3}}
plotpy=${PLOT_PY:-$py}
mode=${1:-help}
if [[ $# -gt 0 ]]; then shift; fi

usage() {
  cat <<'EOF'
  bash studies/offline_alignment/offline.sh history                                保存済み外部周回をROOT化
  bash studies/offline_alignment/offline.sh fit --repeats 5 --sizes 50 100 500 1000  4軸の線形診断
  bash studies/offline_alignment/offline.sh pede --repeats 5 --pede-iterations 3    固定Geometryで実Pede
  bash studies/offline_alignment/offline.sh plan --tracks 100 --set-index 0         保存済み入力区間を確認
  bash studies/offline_alignment/offline.sh loop --tracks 100 --iterations 12 --pede-iterations 3
  bash studies/offline_alignment/offline.sh compare --timed result/offline_alignment/loop.*/trial --at-outer 2 --at-inner 1
fit, pede では --sizes の省略時に 50 100 500 1000、--repeats の省略時に 5 を使います。
pede と loop は固定EICイメージとDockerが必要です。loop だけが再Trackingします。
EOF
}
fail() { echo "$*" >&2; exit 2; }
case "$mode" in
  help|-h|--help) usage; exit 0 ;;
  history|fit|pede|plan|loop|compare) ;;
  *) usage; exit 2 ;;
esac
# Reject ambiguous options before creating an output directory.
if [[ "$mode" == fit || "$mode" == pede ]]; then
  expect_limit=0
  for arg in "$@"; do
    if [[ "$expect_limit" == 1 ]]; then
      [[ "$arg" =~ ^[1-9][0-9]*$ ]] || fail 'pede の --pede-iterations は正の整数で指定してください。'
      expect_limit=0
    elif [[ "$arg" == --pede-iterations* ]]; then
      [[ "$mode" == pede ]] || fail '実Pedeを使う場合は bash studies/offline_alignment/offline.sh pede を使ってください。'
      if [[ "$arg" == --pede-iterations ]]; then
        expect_limit=1
      else
        [[ "$arg" =~ ^--pede-iterations=[1-9][0-9]*$ ]] || fail 'pede の --pede-iterations は正の整数で指定してください。'
      fi
    fi
  done
  [[ "$expect_limit" == 0 ]] || fail 'pede の --pede-iterations が未指定です。'
fi
if [[ "$mode" != compare ]]; then
  [[ -d "$inputs" ]] || fail "INPUT_DIR に保存済みの入力を指定してください  $inputs"
  inputs=$(cd "$inputs" && pwd -P)
  # A full --debug capture is usable in place. Legacy bundles put the
  # acquisition, calibration and final tracks in separate directories.
  run=run
  capture=capture
  alignment=capture/set_alignment
  final=final
  if [[ -f "$inputs/configured.json" ]]; then
    id=$("$py" -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$inputs/configured.json")
    [[ "$id" =~ ^run-[a-zA-Z0-9_-]+$ ]] || fail 'Invalid capture run ID'
    run="runs/$id"
    capture=.
    alignment="$run/set_alignment"
    if [[ -f "$inputs/set_alignment/initial.json" ]]; then alignment=set_alignment; fi
    final="$alignment/debug/set-000000/final"
  fi
  if [[ "$mode" == fit || "$mode" == pede ]]; then
    [[ -f "$inputs/$final/mille/v0.bin" ]] || fail "Missing final Mille records. Use a --debug capture or a prepared input directory."
  fi
fi
if [[ "$mode" == plan ]]; then
  exec "$py" -B "$here/timed_replay.py" "$inputs/$run" --plan "$@"
fi
"$plotpy" -B -c 'import numpy, uproot; assert hasattr(uproot,"as_TGraph")' ||
  fail 'PLOT_PY に NumPy と uproot 5.6.9 を使える Python の絶対パスを指定してください。'
mkdir -p "$results"
results=$(cd "$results" && pwd -P)
out=$(mktemp -d "$results/$mode.XXXXXX")
echo "OUTPUT  $out"
plot() {
  "$plotpy" -B "$here/make_plots.py" "$out/analysis.root" "$@"
}

# Outside network access is disabled. Only the fresh result directory is writable on the host.
container() {
  local image=${TESTBENCH_IMAGE:-eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05}
  local prefix="$repo/external/current"
  if [[ ! -d "$prefix" ]]; then prefix="$repo/external/install"; fi
  [[ -x "$prefix/bin/pede" ]] || fail "Pedeが見つかりません  $prefix/bin/pede"
  docker run --rm --pull=never --network none --platform linux/amd64 \
    -e TESTBENCH_IMAGE="$image" -e PYTHONDONTWRITEBYTECODE=1 \
    --mount "type=bind,source=$repo,target=/work,readonly" \
    --mount "type=bind,source=$inputs,target=/inputs,readonly" \
    --mount "type=bind,source=$out,target=/out" \
    -w /tmp "$image" bash -lc 'cd /work && exec python3 -B "$@"' offline "$@"
}

case "$mode" in
  history)
    plot --capture "$inputs/$capture"
    ;;
  fit|pede)
    # Later flags override these defaults in argparse.
    scan=(--sizes 50 100 500 1000 --repeats 5 "$@")
    if [[ "$mode" == fit ]]; then
      "$py" -B "$here/fixed_scan.py" "$inputs/$alignment" "$out/probe.csv" \
        --final "$inputs/$final" "${scan[@]}" --pede-iterations 0
    else
      container /work/studies/offline_alignment/fixed_scan.py "/inputs/$alignment" /out/probe.csv \
        --final "/inputs/$final" --pede-iterations 3 "${scan[@]}"
    fi
    plot --fixed "$out/probe.csv" --at-inner 1
    ;;
  loop)
    [[ -f "$inputs/policy.json" ]] || fail '入力に policy.json がありません。'
    [[ -x "$repo/build/step1/streaming_zeromq/MosaixMxtfSender" && -f "$repo/result/libalgorithms_tracking.so" ]] ||
      fail 'EICrecon用のビルドがありません。この作業ツリーでビルドしてください。'
    container /work/studies/offline_alignment/timed_replay.py "/inputs/$run" /out/trial --policy /inputs/policy.json "$@"
    plot --timed "$out/trial"
    ;;
  compare)
    [[ $# -gt 0 ]] || fail '比較する試験フォルダを --timed またはCSVを --fixed で指定してください。'
    plot "$@"
    ;;
esac

#!/usr/bin/env bash
# Run from /work in the pinned image. Use a fresh result directory.
set -euo pipefail
if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage: bash validation/mosaix_geometry/run_six.sh BUILD_DIR NEW_RESULT_DIR [CONFIG_JSON]" >&2
  exit 64
fi
build=$(realpath -m "$1")
result=$(realpath -m "$2")
case "$build" in
  /work/build/*) ;;
  *) echo "Use a build directory in /work/build/" >&2; exit 64 ;;
esac
fixture_args=("$result")
if [[ $# == 3 ]]; then
  fixture_args+=(--config "$3")
fi
python3 -B -m validation.mosaix_geometry.fixture_six "${fixture_args[@]}"

status=0
bash validation/mosaix_geometry/run.sh "$build" "$result/regression" \
  >"$result/regression.log" 2>&1 || status=1
export LD_LIBRARY_PATH="$build/baseline:${LD_LIBRARY_PATH:-}"
for pose in nominal corrected repeated; do
  "$build/MosaixGeometryAudit" "$result/$pose.xml" "$result/$pose.json" 6 \
    >"$result/$pose.log" 2>&1 || status=1
done
python3 -B -m validation.mosaix_geometry.compare_six "$result" \
  2>&1 | tee "$result/rigid.log" || status=1

# A crash, an absent report, or an unrelated failure does not pass the negative test.
if "$build/MosaixGeometryAudit" "$result/invalid.xml" "$result/invalid.json" 6 \
  >"$result/invalid.log" 2>&1; then
  echo "Invalid placement was accepted" >&2
  status=1
else
  python3 -B - "$result/invalid.json" <<'PY' || status=1
import json
from pathlib import Path
import sys

report = json.loads(Path(sys.argv[1]).read_text())
if report.get("conversion_passed") is not False or report.get("error") != (
    "Sensitive Tile protrudes from Air module"
):
    raise SystemExit(f"Unexpected invalid-geometry result: {report.get('error')}")
print("Invalid placement correctly rejected by the Air module containment check")
PY
fi
exit "$status"

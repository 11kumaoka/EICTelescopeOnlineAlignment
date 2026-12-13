#!/usr/bin/env bash
# Run from /work inside the pinned container. Use a fresh result directory.
set -euo pipefail
if [[ $# -ne 2 ]]; then
  echo "Usage: bash validation/mosaix_geometry/run.sh BUILD_DIR NEW_RESULT_DIR" >&2
  exit 64
fi
build=$(realpath -m "$1")
result=$(realpath -m "$2")
case "$build" in
  /work/build/*) ;;
  *) echo "Use a build directory in /work/build/" >&2; exit 64 ;;
esac
python3 -B -m validation.mosaix_geometry.fixture "$result"
python3 -B -m geometry.prepare --initialize-metadata --output-dir "$result/baseline"
cmake -S validation/mosaix_geometry -B "$build" 2>&1 | tee "$result/configure.log"
cmake --build "$build" --target TelescopePhysicalGeometryAudit -j2 \
  2>&1 | tee "$result/baseline-build.log"
export LD_LIBRARY_PATH="$build/baseline:${LD_LIBRARY_PATH:-}"
status=0
"$build/baseline/TelescopePhysicalGeometryAudit" "$result/baseline/nominal.xml" "$result/baseline.json" \
  >"$result/baseline.log" 2>&1 || status=1
cmake --build "$build" --target MosaixGeometryAudit -j2 \
  2>&1 | tee "$result/mosaix-build.log"
for pose in nominal corrected; do
  "$build/MosaixGeometryAudit" "$result/$pose.xml" "$result/$pose.json" \
    >"$result/$pose.log" 2>&1 || status=1
done
python3 -B -m validation.mosaix_geometry.compare "$result/nominal.json" "$result/corrected.json" \
  2>&1 | tee "$result/rigid.log" || status=1
exit "$status"

#!/usr/bin/env bash
# Run inside the pinned image from /work.
set -euo pipefail
pwd -P
git rev-parse --show-toplevel HEAD --git-common-dir
test "$(git rev-parse --show-toplevel)" = /work
test -r "$(git rev-parse --git-common-dir)/HEAD"
printf 'TESTBENCH_IMAGE=%s\n' "$TESTBENCH_IMAGE"
printf 'CMAKE_PREFIX_PATH=%s\n' "${CMAKE_PREFIX_PATH:-}"
for tool in npsim eicrecon root-config geant4-config; do
  command -v "$tool"
done
root-config --version
geant4-config --version
# Search the image's active installation tree and common fallback locations.
IFS=: read -r -a prefixes <<< "${CMAKE_PREFIX_PATH:-}"
for prefix in "${prefixes[@]}" /opt /usr/local; do
  if [[ -n $prefix && -d $prefix ]]; then
    find -H "$prefix" -type f \( -iname '*configversion.cmake' -o -iname '*-config-version.cmake' \)
  fi
done | sort -u | while IFS= read -r config; do
  case "${config##*/}" in
    [Dd][Dd]4[Hh]ep*|Acts*|EICrecon*|Geant4*|EDM4*|JANA*|jana*)
      printf '%s\n' "$config"
      awk '/set\(PACKAGE_VERSION[[:space:]]/ { print; exit }' "$config"
      ;;
  esac
done
python3 -B - <<'PY'
from research_common import prefix
try:
    print(f"Mille/Pede prefix = {prefix()}")
except FileNotFoundError as exc:
    print(exc)
PY

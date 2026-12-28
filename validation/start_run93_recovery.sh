#!/usr/bin/env bash
# Host launcher for the isolated Run 93 replay. The original data stay read-only.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$repo"
python="${RUN93_PYTHON:-$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3}"
if [[ ! -x "$python" ]]; then python=python3; fi
if ! "$python" -B -c 'import numpy' 2>/dev/null; then
  echo 'Run 93 requires Python with NumPy. Select it with RUN93_PYTHON.' >&2
  exit 1
fi
prior="$repo/../Run93NavigationRecovery/result/run000093/navigation-nbgyetmw/runs/run-93-392076b0c95d41d0b3a7c463d24d2843"
if [[ $# -gt 1 ]]; then echo "Specify at most one mode." >&2; exit 2; fi
case "${1:-}" in
  ""|--check|--freeze) ;;
  --compare)
    if [[ ! -f "$prior/verification.json" ]]; then
      echo 'Missing verified Navigation replay. Use --coarse-from with the Python module.' >&2
      exit 1
    fi
    # The same input and v0 for all variants. Keep one EIC process active at a time.
    for profile in navigation layers geometry seeds backward combined recovery; do
      echo "Frozen Run 93 comparison · $profile"
      if [[ "$profile" == navigation ]]; then
        "$python" -Bu -m validation.replay_mosaix_run93 --profile "$profile" --freeze --no-monitor --compare-with "$prior"
      else
        "$python" -Bu -m validation.replay_mosaix_run93 --profile "$profile" --freeze --no-monitor --coarse-from "$prior"
      fi
    done
    exit 0 ;;
  *) echo 'Usage: bash validation/start_run93_recovery.sh [--check|--freeze|--compare]' >&2; exit 2 ;;
esac
if [[ -d "$prior" ]]; then
  exec "$python" -Bu -m validation.replay_mosaix_run93 --profile recovery --coarse-from "$prior" "$@"
fi
echo 'No prior child journal. Using the validated Run 93 preset for this exact geometry.'
exec "$python" -Bu -m validation.replay_mosaix_run93 --profile recovery "$@"

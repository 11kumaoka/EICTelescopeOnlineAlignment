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
args=(--repo "$repo")
profile=sets
compare=0
while (( $# )); do
  case "$1" in
    --check|--first-set|--debug|--no-monitor|--compare-tracking) args+=("$1"); shift ;;
    --freeze) profile=direct; args+=("$1"); shift ;;
    --direct) profile=direct; shift ;;
    --compare) compare=1; shift ;;
    --tracks|--set-seconds|--jobs|--iterations|--search-cut|--from-run)
      if (( $# < 2 )); then echo "Missing value for $1" >&2; exit 2; fi
      args+=("$1" "$2"); shift 2 ;;
    *) echo 'Usage: bash validation/start_run93_recovery.sh [--tracks N] [--set-seconds S] [--jobs N] [--iterations N] [--search-cut X] [--from-run DIR [--first-set]] [--no-monitor] [--check] [--debug] [--compare-tracking] [--direct|--compare|--freeze]' >&2; exit 2 ;;
  esac
done
launch=("$python" -Bu -m validation.replay_mosaix_run93)
if [[ "$profile" == direct ]]; then
  if (( compare )); then echo 'Use --direct or --compare separately.' >&2; exit 2; fi
  exec "${launch[@]}" --profile direct "${args[@]}"
fi
if (( ! compare )); then
  exec "${launch[@]}" --profile direct --iterative "${args[@]}"
fi
if [[ ! -f "$prior/verification.json" ]]; then
  echo 'No time sample. Use --direct, or --profile survey --freeze followed by --profile cold --coarse-from RUN_DIR.' >&2
  exit 1
fi
if (( compare )); then
  for mode in navigation layers geometry seeds backward combined recovery cold; do
    echo "Frozen Run 93 comparison · $mode"
    input=--coarse-from
    if [[ "$mode" == navigation ]]; then input=--compare-with; fi
    "${launch[@]}" --profile "$mode" --freeze --no-monitor "$input" "$prior" "${args[@]}"
  done
  exit 0
fi

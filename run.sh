#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"
if [[ ! -x "$python" ]]; then python=python3; fi
exec "${MOSAIX_PYTHON:-${RUN93_PYTHON:-$python}}" -Bu -m calibration.mosaix_run "$@"

#!/usr/bin/env bash
# Run inside the fixed EIC container. The receiver and sender share loopback.
set -euo pipefail
run=${1:?expected prepared run directory}
build=${2:-build/mosaix_step62}
rate=${3:-25}
test -f "$run/frames.jsonl" && test ! -e "$run/receiver" || exit 2
set -o noclobber
python3 -Bu -m validation.monitor_measured_mxtf receive "$run" --build "$build" >"$run/eicrecon.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for i in {1..1200}; do
  if test -f "$run/receiver/ready.json"; then break; fi
  kill -0 "$pid" || { tail -30 "$run/eicrecon.log"; exit 1; }
  sleep 0.1
done
test -f "$run/receiver/ready.json"
python3 -Bu -m validation.monitor_measured_mxtf send "$run" --build "$build" --rate "$rate"
wait "$pid"
trap - EXIT
python3 -B -m validation.monitor_measured_mxtf verify "$run" | tee "$run/verification.json"

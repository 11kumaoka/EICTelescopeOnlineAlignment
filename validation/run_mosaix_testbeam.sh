#!/usr/bin/env bash
# Run inside the pinned container, from /work. Existing inputs are never regenerated in place.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="${MILLEPEDE_PREFIX:-/work/external/install}/lib:${LD_LIBRARY_PATH:-}"
action=${1:?expected simulate, prepare, run or compare}
src=${2:?simulation directory}
out=${3:-}
geometry=()
if [[ $action == simulate && -n $out ]]; then
  geometry=(--config "$src/geometry.json")
fi

simulate() {
  local d=$1 n=$2
  mkdir "$d"
  python3 - "$d" "$n" <<'PY'
import json, sys
from pathlib import Path
cfg = Path('simulation/config')
out, n = Path(sys.argv[1]), int(sys.argv[2])
a = json.loads((cfg/'mosaix_timeframe_fixed_multiplicity.json').read_text())
a.update(tf_count=n, tf_duration_ps=600000000)
a['arrival']['particles_per_tf'] = 1
t = json.loads((cfg/'mosaix_timeframe_timing_assumed.json').read_text())
t['board'].update(period_ticks=24000, nominal_hz=40000000)
t['frame_count'] = n
t['sensors'] = [dict(t['sensors'][0], source_id=f'layer{i}', sync_period_ticks=2000) for i in range(6)]
for key, obj in [('arrival', a), ('timing', t)]:
    (out/(key+'.json')).write_text(json.dumps(obj, indent=2)+'\n')
PY
  python3 -B -m simulation.generate_beam --events "$n" --beam-profile simulation/config/mosaix_closure.json --output-dir "$d/beam"
  python3 -B -m simulation.mosaix_geant4 "${geometry[@]}" --generated-beam "$d/beam" --output-dir "$d/sim"
  digitize "$d"
  python3 -B -m simulation.timeframe_composer --input "$d/sim/events.edm4hep.root" \
    --geometry "$d/sim/geometry.xml" --beam-profile "$d/sim/beam_profile.json" \
    --config "$d/arrival.json" --output-dir "$d/composer"
  python3 -B -m simulation.timeframe_response --input "$d/composer/sim_timeframes.root" \
    --geometry "$d/sim/geometry.xml" --config simulation/config/mosaix_timeframe_response.json \
    --timing "$d/timing.json" --output-dir "$d/response"
  python3 -B -m validation.check_periodic_mxcr "$d"
}

digitize() {
  python3 -B -m simulation.mosaix_digitization --geometry "$1/sim/geometry.xml" \
    --input "$1/sim/events.edm4hep.root" --build build/digi --output-dir "$1/digi"
}

evaluation_sample() {
  local d=$src/$1
  mkdir "$d"
  sed "s/12345/$2/" simulation/config/mosaix_closure.json > "$d/profile.json"
  python3 -B -m simulation.generate_beam --beam-profile "$d/profile.json" --events "$3" --output-dir "$d/beam"
  python3 -B -m simulation.mosaix_geant4 "${geometry[@]}" --seed "$4" --generated-beam "$d/beam" --output-dir "$d/sim"
  digitize "$d"
}

case "$action" in
  simulate)
    mkdir "$src"
    if [[ -n $out ]]; then cp "$out" "$src/geometry.json"; fi
    simulate "$src/small" 32
    simulate "$src/full" 7200
    evaluation_sample evaluation 538144 14400 751993
    evaluation_sample second 168274 9600 952951
    python3 -B -m validation.check_mosaix_lifecycle --root "$src" --mode prepare --mxtf
    ;;
  prepare)
    mkdir "${out:?new output directory}"
    python3 -B -m validation.export_hit_planes "$src/full/response" "$out/hit-planes"
    python3 -B -m validation.check_mosaix_podio --frames "$src/small/built/frames.jsonl" --output "$out/probes"
    ;;
  run)
    mode=${4:-periodic-trigger}
    workers=${5:-4}
    extra=()
    case "$mode" in
      periodic-trigger) name=periodic ;;
      hit-correlation) name=hit; extra=(--hit-planes "${out:?}/hit-planes") ;;
      *) echo "Unknown sync mode $mode" >&2; exit 2 ;;
    esac
    python3 -B -m validation.check_mosaix_lifecycle --root "$src" --mode convergence \
      --mxtf --monitor --stream-podio --workers "$workers" --output "${out:?}/$name$workers" "${extra[@]}"
    ;;
  compare)
    for other in periodic4 hit1 hit4; do
      python3 -B -m validation.mosaix_stream "${out:?}/periodic1" "$out/$other"
    done
    python3 -B -m validation.mosaix_stream_metrics "$out"/{periodic,hit}{1,4}
    ;;
  *) exit 2 ;;
esac

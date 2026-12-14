# MOSAIX Beamtest simulation and MXCR replay

Run from the `feature/mosaix-beamtest` worktree. Use a fresh directory under
`result/` every time. The standard simulation chain uses the pinned EIC
Docker image in `environment/run.sh`. The receiver uses the separate pinned
FileSink runtime described in the [MXCR guide](../mosaixReplayer/docs/mxcr.md).

| Stage | Input | Output within the run directory |
| --- | --- | --- |
| KEK Beam Generator | KEK beam-profile JSON | `generation/primaries.hepmc3`, beam profile, generation receipt |
| MOSAIX Geant4 | Saved beam generation and common MOSAIX Geometry | `transport/events.edm4hep.root`, `geometry.xml`, transport receipt |
| TF Composer | Geant4 ROOT, compact XML, beam profile, arrival JSON | `composer/sim_timeframes.root` |
| Readout Response | Composed ROOT, compact XML, response and timing profiles | `response/digitized_timeframes.root`, timing snapshot |
| MXCR export | Digitized ROOT, exact timing snapshot, MXCR simulation profile | `export/layer0.mxcr` through `layer5.mxcr`, `manifest.json`, `sync-observations.jsonl`, private sender index |
| Readback comparison | Digitized ROOT, timing snapshot, profile, MXCR export | `root-comparison.json` with tile, pixel, window and empty-window checks |
| Synchronization adapter | Six MXCR files, public sidecar and export manifest | `sync/observations.jsonl`, `sync/acquisition.json` |
| MXCR replay | MXCR export and source endpoints | `received/layer*.dat`, restored `layer*.mxcr`, send and capture receipts |

The example forces five Geant4 events into a common window so the output
contains multiple hits and multiple Regions per layer. The indices refer
to the 32-event sample generated with the checked-in KEK profile and default
simulation seeds. Independent source clocks, wraps, observed resets and a
missing layer-2 periodic pulse are exercised by the timing configuration.

```bash
r=result/mosaix_replayer_NEW
mkdir "$r"
cat > "$r/arrival.json" <<'JSON'
{"schema":"simulation-timeframe-arrival-v1","tf_duration_ps":1000000000,"tf_count":5,"allow_reuse":true,"arrival":{"model":"explicit","times_ps":[1010000000,1010000000,1010000000,1010000000,1010000000],"entries":[3,5,20,4,24]}}
JSON
python3 - "$r" <<'PY'
import json
from pathlib import Path
import sys

config = json.loads(Path('simulation/config/mosaix_timeframe_timing_assumed.json').read_text())
config['board'].update(width_bits=20, initial_counter=(1 << 20) - 50000,
                       counter_resets=[{'time_ps': 1450000003, 'value': 50}])
config['sensors'][0].update(width_bits=18, initial_counter=(1 << 18) - 400,
                            counter_resets=[{'time_ps': 1009999500, 'value': 10}])
config['sensors'][2]['missed_periodic_ids'] = [2]
config['physics_triggers'] = [{'time_ps': 1300000000, 'pattern': 5}]
(Path(sys.argv[1]) / 'timing.json').write_text(json.dumps(config, indent=2) + '\n')
PY

unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
bash environment/run.sh bash -ec '
r=$1
python3 -B -m simulation.generate_beam --events 32 \
  --beam-profile simulation/config/kek_pfar_dec2026.json --output-dir "$r/generation"
python3 -B -m simulation.mosaix_geant4 --generated-beam "$r/generation" \
  --output-dir "$r/transport"
python3 -B -m simulation.timeframe_composer --input "$r/transport/events.edm4hep.root" \
  --geometry "$r/transport/geometry.xml" --beam-profile "$r/transport/beam_profile.json" \
  --config "$r/arrival.json" --output-dir "$r/composer"
python3 -B -m simulation.timeframe_response --input "$r/composer/sim_timeframes.root" \
  --geometry "$r/transport/geometry.xml" --config simulation/config/mosaix_timeframe_response.json \
  --timing "$r/timing.json" --output-dir "$r/response"
root=$r/response/digitized_timeframes.root
timing=$r/response/timing_config.json
profile=mosaixReplayer/configs/mxcr_simulation.json
python3 -B -m mosaixReplayer.mxcr_export --input "$root" --timing "$timing" \
  --profile "$profile" --output "$r/export"
python3 -B -m validation.check_mxcr_root_export "$root" "$timing" "$profile" "$r/export" \
  > "$r/root-comparison.json"
python3 -B -m mosaixReplayer.mxcr_sync "$r/export" "$r/sync"
' integration "$r"
```

Run the existing replay validation after building the FileSink image described
in the MXCR guide. The chosen loopback ports are scoped to the containers'
shared network namespace.

```bash
python3 - "$r" <<'PY'
import json
from pathlib import Path
import sys

export = Path(sys.argv[1]) / 'export'
config = json.loads((export / 'manifest.json').read_text())
for source in config['sources']:
    source.update(method='connect', endpoint=f"tcp://127.0.0.1:{28120 + source['layer']}")
with (export / 'filesink-sources.json').open('x') as stream:
    json.dump(config, stream, indent=2)
PY
bash validation/run_mxcr_filesink_docker.sh local/mosaix-filesink:native \
  "$r/export/filesink-sources.json" "$r/received"
for layer in 0 1 2 3 4 5; do
  cmp "$r/export/layer$layer.mxcr" "$r/received/layer$layer.mxcr"
done
```

The simulation profile uses empirically verified Run 540 checksums for
TRU status zero. Hardware mapping, other TRU status values and non-DATA RAW
records remain unverified. The public sidecar uses observed counters and
physical packet references. The adapter does not consume Simulation Truth
or sender timing. The workflow ends at restored MXCR and normalized
observations.

## Integration verification

The merge preserved the existing Geometry, generator, Geant4 and Composer
source byte for byte. Four add/add conflicts in timing, response, export
and the timing test were resolved by selecting the Replayer versions.
Against the integration parent these add MOSAIX reset observations,
sidecar-compatible response handling, and the corresponding timing test.
The common simulation remains a single implementation.

- The fixed-image end-to-end run generated 32 beam events. The selected
  arrivals yielded 30 emitted pixels, including two multi-hit, multi-Region
  packets per layer. All six MXCR files matched the digitized ROOT, including
  empty windows. The adapter produced 1,273 public observations from 1,275
  sidecar rows with two observed resets. The six restored FileSink bodies
  matched their input with `cmp`.
- Geometry Python regression passed 12 tests, Beam and timeframe regression
  passed 50, and Replayer regression passed 42. There were no skips.
- The single-layer and legacy seven-layer Geometry runtime audits passed.
  The six-layer runtime audit passed all 21 navigation cases using the
  documented small-rotation profile and rejected the invalid containment
  case. The full default-rotation diagnostic returned its documented
  baseline result of 19/21, with the same corrected and repeated
  `row_edge_inside` candidate loss at L4/T2. See the
  [existing Phase 2 Geometry record](../validation/mosaix_geometry/PHASE2.md).
  This known limitation remains open.

Local reports are under `result/mosaix_replayer_merge_01/` and
`result/mosaix_replayer_merge_regression_01/`. Geometry, transport and
replay artifacts are kept outside Git.

The regression commands, with fresh output and build paths, are:

```bash
bash environment/run.sh python3 -B -m unittest \
  validation.mosaix_geometry.test_fixture validation.mosaix_geometry.test_fixture_six \
  validation.mosaix_geometry.test_common
bash environment/run.sh python3 -B -m unittest \
  validation.test_beam_profile validation.test_geant4 validation.test_hepmc3_writer \
  validation.test_saved_beam validation.test_timeframe_composer \
  validation.test_timeframe_response validation.test_timeframe_root validation.test_timeframe_timing
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests -v
bash environment/run.sh bash validation/mosaix_geometry/run_six.sh \
  build/mosaix_replayer_geometry_NEW result/mosaix_replayer_geometry_small_NEW \
  validation/mosaix_geometry/phase2_small_rotation.json
```

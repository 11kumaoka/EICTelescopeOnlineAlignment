# MOSAIX Beamtest simulation, MXCR replay and EICrecon parent TFs

## Mixed MXCR replay with in-band observations

Use the pinned EIC runtime and a fresh directory under `result/`. This path
produces six independent MXCRAW01 v2 file streams, one per layer. Each stream
contains DATA, TRIGGER, HEARTBEAT and READOUT_STATUS. A PULL receiver identifies
its layer by the configured endpoint. The sender schedule and manifest stay
local. The payload contains the MXCR header and records in file order.

### Generate and verify

The example runs 1.2 s of simulated acquisition across four Composer TFs.
Five same-time particles produce hit packets, and the quiet period exercises
continued Trigger, status and Heartbeat generation.

```bash
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
r=$(mktemp -d result/mosaix_mixed_NEW.XXXXXX)
cat > "$r/arrival.json" <<'JSON'
{"schema":"simulation-timeframe-arrival-v1","tf_duration_ps":300000000000,"tf_count":4,"allow_reuse":true,"arrival":{"model":"explicit","times_ps":[1010000000,1010000000,1010000000,1010000000,1010000000],"entries":[3,5,20,4,24]}}
JSON
bash environment/run.sh bash -ec '
r=$1
profile=mosaixReplayer/configs/mxcr_mixed_simulation.json
python3 -B -m simulation.generate_beam --events 32 \
  --beam-profile simulation/config/kek_pfar_dec2026.json --output-dir "$r/generation"
python3 -B -m simulation.mosaix_geant4 --generated-beam "$r/generation" --output-dir "$r/transport"
python3 -B -m simulation.timeframe_composer --input "$r/transport/events.edm4hep.root" \
  --geometry "$r/transport/geometry.xml" --beam-profile "$r/transport/beam_profile.json" \
  --config "$r/arrival.json" --output-dir "$r/composer"
python3 -B -m simulation.timeframe_response --input "$r/composer/sim_timeframes.root" \
  --geometry "$r/transport/geometry.xml" --config simulation/config/mosaix_timeframe_response.json \
  --timing simulation/config/mosaix_timeframe_timing_mixed_mxcr.json --output-dir "$r/response"
root=$r/response/digitized_timeframes.root
timing=$r/response/timing_config.json
python3 -B -m mosaixReplayer.mxcr_mixed --input "$root" --timing "$timing" \
  --profile "$profile" --output "$r/mixed"
python3 -B -m validation.check_mxcr_mixed_export "$root" "$timing" "$profile" "$r/mixed" \
  > "$r/root-comparison.json"
for layer in {0..5}; do
  python3 -B -m mosaixReplayer.mxcr "$r/mixed/layer$layer.mxcr" \
    --profile plane0-20261217 --verify-checksum --pixel-limit 10 > "$r/decoder-$layer.json"
done
' mixed "$r"
```

`root-comparison.json` checks tile, window and pixel identity against emitted
ROOT signals, plus Trigger IDs and local ticks, status and Heartbeat cadences.
It uses the sender index to check modeled arrival times locally, including
across counter wraps. The local decoder reports record and checksum counts and
EOF independently of that schedule.

### Configure the model

Copy the [timing JSON](../simulation/config/mosaix_timeframe_timing_mixed_mxcr.json)
to set each sensor's `nominal_hz`, `sync_period_ticks`, `sync_phase_ticks`,
`phase_ps` and `drift_ppb`, and the board's `period_ticks`. Run the response
with the edited timing file and pass the response's exact timing snapshot to
the exporter. The default sensor settings are 40 MHz and 2,000 cycles
(50 µs nominal). The common board pulse is every 60,000 ticks at 100 MHz
(600 µs nominal), starting at time zero. This is a design setting for future
DAQ TF splitting. The measured Trigger intervals were variable.

Copy the [mixed export profile](../mosaixReplayer/configs/mxcr_mixed_simulation.json)
to change these assumptions.

| Setting | Default and behavior |
| --- | --- |
| `triggers` | `{"mode":"periodic"}` uses the common board clock. `{"mode":"explicit","times_ps":[100,200,200]}` takes an ordered list of timestamps in picoseconds within the run. Each occurrence has a common ID, starting at 1. A Trigger on a local boundary belongs to the window starting there. |
| `layers[].initial_window` | 0 in each layer. This numbers the window containing run start in the wire fields. The physical phase comes from the timing JSON. SYNC index is the local absolute window plus 1. |
| `emit_empty` | `false` omits hit-free DATA. `true` writes one DATA record per tile per complete window. Partial endpoint windows follow the existing response policy. |
| `data_delay_ps_by_gta` | Twelve deterministic delays added after a window closes. Packets are ordered by modeled send time, so a Trigger can precede DATA from an older window and GTA order can change. Queued DATA is drained after acquisition stops. |
| `heartbeat_interval_ps`, `heartbeat_field16` | 1 s and raw zero. Heartbeat starts after one interval and carries the current local SYNC index and number of common Triggers observed through that time. |
| `readout_status_interval_windows`, `readout_status_word_high_bytes` | 240 and `[156,240]`. Emit for all 12 tiles on closure of each interval's last local window. The upper bytes replicate an observed sample as an assumption. |
| Wrapper and mapping | `info_high=1`, `field=0`, `flags=0`, sequence modulo 256 across DATA and status, identity logical tile-to-GTA map. These are simulation settings. |

Integration windows remain continuous across Composer TFs. The common Trigger
schedule is independent of Composer TF boundaries. A reset of a timestamp
counter in the legacy observation model does not reset the oscillator or
renumber the mixed stream. Likewise, the legacy missed-pulse simulation does
not remove a common Trigger ID from a mixed stream. At equal modeled times,
Trigger precedes Heartbeat, DATA, then status. The measured layouts, tag rule,
checksum and window relations are described separately from the hardware
unknowns in the [MXCR notes](../mosaixReplayer/docs/mxcr.md).

### Send six streams and replay a measured file

The harness binds independent loopback PULL sockets and exercises the existing
FileSink-compatible PUSH sender. It compares captured files against references
after reception. The receiver uses only endpoint and expected byte extent for
this test. It gets no synchronization sidecar, sender timestamps or truth.

```bash
bash environment/run.sh python3 -B -m validation.check_mxcr_streams \
  --export "$r/mixed" --output "$r/received" > "$r/mixed-transport.json"
for layer in {0..5}; do
  cmp "$r/mixed/layer$layer.mxcr" "$r/received/layer$layer.mxcr"
done

cp "$HOME/Downloads/plane0_20261217_104918.mxcr" "$r/measured.mxcr"
bash environment/run.sh python3 -B -m validation.check_mxcr_streams \
  --file "$r/measured.mxcr" --output "$r/received-measured" > "$r/measured-transport.json"
cmp "$r/measured.mxcr" "$r/received-measured/layer0.mxcr"
```

To send to existing PULL receivers, create a source JSON from the export
manifest in the mixed directory. Add an `endpoint` and `method` to each source
and run `bash environment/run.sh python3 -B -m mosaixReplayer.mxcr_filesink send "$cfg"`
without the legacy `--data-only` flag. The paths are relative to that source
JSON. For opaque measured replay a source entry needs only the layer, chip,
file, method and endpoint. The sender reads and transmits the original file
bytes including its header. File chunks are transport boundaries.

The mixed stream has no new RAW fields for Trigger classification or simulated
hit truth. The role of READOUT_STATUS as a hardware completion signal, exact
hardware latency, real NestDAQ acceptance and mixed-stream ingestion by
TF Builder or EICrecon remain unverified.

## Legacy DATA-only and Sidecar replay

Run from the `feature/mosaix-beamtest` worktree. Use a fresh directory under
`result/` every time. The standard simulation chain uses the pinned EIC
Docker image in `environment/run.sh`. After export, choose either or both
of the following checks. The [FileSink check](../mosaixReplayer/docs/mxcr.md)
uses its own runtime. The [parent JEvent check](#eicrecon-parent-jevents)
runs in the pinned EIC image and reads the six MXCR files and sidecar
directly from the same export.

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
| Online TF builder → EICrecon | MXCR export and sync sidecar | `builder/`, `sent.jsonl`, `parents.jsonl`, ready and EOS receipts |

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

### 入射粒子数を指定して実行する

上の Composer コマンドの `--config "$r/arrival.json"` を次のいずれかに差し替える。
各設定例は 1 ms × 5 TF で、32イベントの輸送 ROOT をそのまま利用できる。
新しい出力名を使えば、生成・輸送の結果を再利用して Composer から実行できる。

- 固定 2 粒子/TF。[`simulation/config/mosaix_timeframe_fixed_multiplicity.json`](../simulation/config/mosaix_timeframe_fixed_multiplicity.json)
- 0・1・2・3 粒子/TF を確率 0.1・0.5・0.3・0.1 で選ぶ。[`simulation/config/mosaix_timeframe_multiplicity_distribution.json`](../simulation/config/mosaix_timeframe_multiplicity_distribution.json)

`composer/arrival_ledger.jsonl` の `kind: "arrival"` を `owner_tf` ごとに集計すると
実際の入射数を確認できる。TF 内の Hit 数には、前の TF の入射に由来する Hit も含まれる。
設定の検証と `allow_reuse` の詳細は [到着モデル](SIMULATION_TIMEFRAMES.md#到着モデル) を参照。

検証では、固定モデルで 0、1、2、5、10、100 粒子/TF を確認した。
分布モデルの 40,000 TF（seed 12345）では、0〜3 粒子の TF 数が順に
4,016、20,189、11,781、4,014 だった。期待値 4,000、20,000、12,000、4,000
に対する Pearson の統計量は 5.896（自由度 3）。粒子数と TF 内時刻の10区間の
各度数はテストの許容幅（期待値から5標準偏差）内だった。

固定 Docker で新規生成した KEK ビームの32イベントを使い、両設定例で
Composer → Readout Response → 6層 MXCR → ROOT 照合 → 同期変換を実行した。
5 TF の入射数は固定モデルで `[2, 2, 2, 2, 2]`、分布モデルで
`[1, 2, 2, 1, 1]`。両ケースで 24 ピクセルと空 window が ROOT と MXCR で一致した。
ローカルの実行結果は `result/mosaix_arrival_multiplicity_20261216_01/` にある。
既存の全 validation 324 件、Geometry 12 件、Replayer 68 件も通過した。
全 validation では固定イメージに対応する既存の Mille/Pede インストールのコピーを
`MILLEPEDE_PREFIX` で指定した。回帰ログは
`result/mosaix_arrival_multiplicity_regression_20261216_01/` にある。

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
or sender timing. The restored files and normalized observations
are independent checks of the export.

## EICrecon parent JEvents

Build the targets in the [parent TF guide](../mosaixReplayer/docs/eicrecon-parent.md#build-and-verify)
once in this checkout. To do this from the host, run

```bash
bash environment/run.sh bash -ec '
cmake -S localDetEICrecon/experimental/telescope -B build/tf \
  -DCMAKE_BUILD_TYPE=Release -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
cmake --build build/tf -j4 --target TelescopeStreaming MosaixTimeframeSender \
  MosaixParentAudit TelescopeTimeframeSerializationTest TelescopeZmqEventSourceTest \
  TelescopeZmqTransportTest TelescopeRootEventComparisonTest
ctest --test-dir build/tf --output-on-failure
python3 -m validation.check_mosaix_parent --saved-fixture
python3 -m validation.check_mosaix_parent --frames 1000 --rate 1000
'
```

Keep `r` set to the fresh run directory from the simulation example above.
Run all three processes in one container so the TCP loopback endpoints
are shared. The input interval controls replay pacing. The TF builder
publishes on watermark or timeout. The example's legacy physics row is
ignored for synchronization and occupancy. No event splitter is loaded.

```bash
bash environment/run.sh bash -ec '
r=$1
export JANA_PLUGIN_PATH="$PWD/build/tf:${JANA_PLUGIN_PATH:-}"
eicrecon -Pplugins_to_ignore=default \
  -Pplugins=log,TelescopeStreaming,MosaixParentAudit -Pnthreads=1 \
  -Pmosaix_audit:output="$r/parents.jsonl" \
  -Ptelescope_zmq_source:run_id=beamtest-42 \
  -Ptelescope_zmq_source:ready_file="$r/ready.json" \
  -Ptelescope_zmq_source:eos_file="$r/eos.json" \
  mosaix-tf-ack:tcp://127.0.0.1:5569 >"$r/eicrecon.log" 2>&1 &
receiver=$!
for i in {1..600}; do
  if test -f "$r/ready.json"; then break; fi
  kill -0 "$receiver"
  sleep 0.1
done
test -f "$r/ready.json"
python3 -m mosaixReplayer.online_tf_zmq build \
  --output-dir "$r/builder" --run-number 42 \
  --etfb-sender build/tf/streaming_zeromq/MosaixTimeframeSender \
  --capture-parents "$r/sent.jsonl" >"$r/builder.log" 2>&1 &
builder=$!
python3 -m mosaixReplayer.online_replay --input "$r/export" --interval-ms 1
wait "$builder"
wait "$receiver"
' integration "$r"
python3 - "$r" <<'PY'
import json, sys
from pathlib import Path
from itertools import zip_longest
r = Path(sys.argv[1])
count = hits = 0
with (r / "sent.jsonl").open() as sent, (r / "parents.jsonl").open() as received:
    for i, (a, b) in enumerate(zip_longest(sent, received)):
        if not a or not b:
            raise SystemExit("Parent count mismatch")
        event, run, ns, weight, raw, metadata = json.loads(b)
        if metadata + "\n" != a or event != i or run != 42:
            raise SystemExit(f"Parent {i} changed")
        count += 1
        hits += len(raw)
        print(i, json.loads(metadata)["frame"]["occupancy"], len(raw))
eos = json.loads((r / "eos.json").read_text())
expected = sum(row["pixels"] for row in json.loads((r / "root-comparison.json").read_text()))
if not count or count != eos["data_messages_emitted"] or hits != expected:
    raise SystemExit("EOS count or total hit count mismatch")
print(count, "parents,", hits, "hits")
PY
```

### TF builder integration check

The merge of `456bfc4` into `feature/mosaix-beamtest` preserved the
Geometry and simulation sources. With the 32-event input above, all six
FileSink reconstructions matched byte for byte. EICrecon processed all
five Timeslice parents and all 30 hits. The metadata captured before
ETFB serialization matched the received Frame parameter for every TF.

| TF | Hits | Occupancy | Coverage |
|---:|---:|---|---|
| 0 | 10 | nonempty | complete |
| 1 | 20 | nonempty | missing layer2 periodic marker |
| 2 | 0 | unknown | missing layer2 periodic marker |
| 3 | 0 | empty | complete |
| 4 | 0 | unknown | open windows at end of input |

A zero-hit TF with incomplete coverage remains distinguishable from a
confirmed empty TF. Inspect `eicrecon.log`, `eos.json` and the
[metadata contract](../mosaixReplayer/docs/eicrecon-parent.md#parent-contract)
when checking another input. The table applies only to this example.

## Earlier Replayer integration verification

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

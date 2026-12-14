# Experimental replay: status and restart

## Status

The development chain runs from saved KEK primaries through MOSAIX Geant4,
Composer, window response, observation export and seven-source loopback replay.
The saved HepMC3 already uses global axes. Geant4 consumes it directly and
checks the persisted primary vertex, momentum and time. Composer checks the
transport receipt against the input ROOT, compact XML and beam profile. Its
canonical SimTrackerHits enter the shared window response directly.

The assumed response maps each logical layer to a source and retains each
Tile, column and row. It integrates energy per pixel and physical window across
particle entries and simulation TFs. Different pixels in the same layer and
window produce separate DATA records. Timing observations continue through
empty windows and entirely empty periods. Partial windows retain offline
dispositions. The development acquisition uses a 540 eV threshold, 25 μs
nominal sensor windows, a 1 ms board period and independent model clocks.
The development format carries finite observed counters and pixel coordinates.

The starting timing reference was commit `44e8d6777a52ae862fca431f23fa9db36238838d`.
All five original timing reference paths were present. Four matched HEAD
byte-for-byte and the README had existing Replay documentation changes. There
were no tracked deletions. The 35 Beam and 31 Geometry paths in
[dependency_snapshot.json](../dependency_snapshot.json) were disjoint and
matched their recorded SHA-256 before edits. The recorded hashes also match
the Beam worktree files and the Geometry commit blobs. The manifest preserves
those original hashes. Local integration edits to imported files are confined
to `simulation/geant4.py`, `simulation/mosaix_geant4.py`,
`simulation/timeframe_composer.py`, `simulation/timeframe_response.py` and
`simulation/timeframe_export.py`.

## Run the MOSAIX development chain

Run from the repository root with a fresh run directory. This deterministic
arrival fixture selects hit-bearing KEK entries and an empty entry, with
arrivals near a simulation TF boundary and empty periods after the burst.

```bash
bash environment/run.sh bash -ec '
  r=result/mosaix_run_NEW
  python3 -B -m simulation.generate_beam --events 32 \
    --beam-profile simulation/config/kek_pfar_dec2026.json --output-dir "$r/generation"
  python3 -B -m simulation.mosaix_geant4 --generated-beam "$r/generation" \
    --output-dir "$r/transport"
  python3 -B -m simulation.timeframe_composer --input "$r/transport/events.edm4hep.root" \
    --geometry "$r/transport/geometry.xml" --beam-profile "$r/transport/beam_profile.json" \
    --config simulation/config/mosaix_timeframe_arrival.json --output-dir "$r/composer"
  python3 -B -m simulation.timeframe_response --input "$r/composer/sim_timeframes.root" \
    --geometry "$r/transport/geometry.xml" --config simulation/config/mosaix_timeframe_response.json \
    --timing simulation/config/mosaix_timeframe_timing_assumed.json --output-dir "$r/response"
  python3 -B -m simulation.timeframe_export --mosaix --input "$r/response/digitized_timeframes.root" \
    --acquisition "$r/response/acquisition.json" --output-dir "$r/export"
  python3 -B -m mosaixReplayer.opaque_replay prepare --observations \
    --input-dir "$r/export" --output-dir "$r/prepared"
  python3 -B -m mosaixReplayer.opaque_replay receive --output-dir "$r/received" --base-port 27900 &
  receiver=$!
  python3 -B -m mosaixReplayer.opaque_replay send --input-dir "$r/prepared" \
    --base-port 27900 --metrics "$r/send-metrics.json"
  wait "$receiver"
  for s in layer{0..5} trigger-board; do cmp "$r/export/observed/$s.jsonl" "$r/received/$s.raw"; done
'
```

The MOSAIX export includes the compact SHA-256 and a separate
`sender-schedule/` directory bound by hashes to the per-source JSONL.
Preparation checks sequence, bounds, counts, and hashes. It writes JSONL
bytes verbatim into development `.raw` files and generates sender-only indexes
using window close times and model timing emission times. Default conversion
floors picoseconds to nanoseconds. `--schedule-quantum-ns 1000000` rounds times
up to a 1 ms grid, capped by run end, and groups records at the same deadline.
The sender waits until the modeled end before EOS, including trailing quiet
time. Select a receive timeout larger than the longest paced gap. Offline
truth, schedule, and simulation TF identifiers stay off the wire.

## Fixed environment and fixture

The commands below use the repository's pinned Docker image and new output
paths. A failed operation may leave an incomplete output directory; use a new
name on retry, not an existing directory. Run from the repository root.

```bash
bash environment/run.sh python3 -B mosaixReplayer/timing_model.py \
  --config mosaixReplayer/configs/timing_assumed.json \
  --out-dir result/replay_fixture_NEW
bash environment/run.sh python3 -B -m mosaixReplayer.opaque_replay prepare \
  --observations --input-dir result/replay_fixture_NEW \
  --output-dir result/replay_prepared_NEW --chunk-size 256
```

`--observations` accepts the seven-source timing-reference or Beam observation
export schema, checks exact record fields and sequences, and copies only the
seven observed streams. The existing five-sensor Beam export is rejected rather
than silently dropping a required source. Unknown fields, including truth, are
rejected. The original manifest, truth and injection settings are not copied.
Source files are checked against a pre-copy digest. These JSONL bytes remain
JSONL, not hardware RAW. For opaque streams, omit `--observations` and supply
`layer0.raw` ... `layer5.raw` and `trigger-board.raw`; that mode cannot inspect
or remove truth from payloads, so the operator must establish their provenance.

The prepared directory contains source byte files, source index JSONL and
`run.json`. The index records byte offset, length and `scheduled_ns` internal to
the sender. `--interval-ns` assigns an artificial interval **per chunk**;
default 0 sends without pacing. It is not inferred from counters, ROOT entries,
or simulation truth, and is not sent to the receiver. Rechunking may change the
synthetic schedule. The synthetic reference and opaque preparation modes use this fixed-chunk schedule.

For a local test both sides must run inside the same container network namespace:

```bash
bash environment/run.sh bash -ec '
  python3 -B -m mosaixReplayer.opaque_replay receive \
    --output-dir result/replay_received_NEW --base-port 27900 &
  receiver=$!
  python3 -B -m mosaixReplayer.opaque_replay send \
    --input-dir result/replay_prepared_NEW --base-port 27900
  wait "$receiver"
  for s in layer0 layer1 layer2 layer3 layer4 layer5 trigger-board; do
    cmp "result/replay_fixture_NEW/observed/$s.jsonl" \
        "result/replay_received_NEW/$s.raw"
  done
'
```

The receiver output contains reconstructed bytes and `receipt.json`. A receipt
is written only after all seven workers finish with the same session. A sender
checks the per-source acknowledged byte count, chunk count and SHA-256 against
the prepared run. Receiver files are closed and flushed before acknowledgement,
but **not fsynced**. On timeout, disconnect, index error, corrupt input or full
queue the operation fails; incomplete outputs must not be interpreted as a
normal empty stream. No automatic reconnect or retry is provided.

## Provisional transport contract

One sender process has a central scheduler and seven bounded queues; each
source worker owns a ZeroMQ PAIR socket. The sender binds TCP loopback ports
`base-port` through `base-port+6` in layer order then board; one receiver PAIR
connects per source. Only one receiver per source is supported. This local test
protocol is not authenticated, encrypted, or a NestDAQ protocol.

Every multipart message has exactly two frames: UTF-8 JSON header and opaque
bytes. Integers are JSON decimal numbers; no binary header or byte-order
assumption is made. Maximum payload is 1 MiB. The receiver first sends an empty
`ready` message with schema, kind and source. All seven must be ready before
the sender starts. Data headers have exactly `schema`, `source`, `session`
(random 32-digit hex), `kind` (`data`), zero-based `sequence`, and `length`.
The end message has `kind=eos`, the next sequence, zero length and empty bytes.
The receiver replies with `kind=ack`, the same source/session/sequence/length,
plus `bytes`, `chunks`, `sha256` after closing the file. The sender verifies
all acknowledgements. EOS proves only this test transport drained, not hardware
readout completion. Message, record, window and TF boundaries are unrelated.
Queue and ZeroMQ high-water marks bound buffering; timeout is an explicit
failure instead of dropping data to maintain rate.

## Event-based ROOT inspection

`python3 -B -m mosaixReplayer.inspect_rawhits --input INPUT.root --output NEW.json`
must run in the fixed environment. It preserves empty events and all hits,
validates CellIDs using `geometry.mosaix.decode`, and groups by the six logical
layers. Its output is offline-only and includes event grouping; do not feed it
to DAQ synchronization or interpret its event timestamps as local counters.

Four existing Geometry producer outputs were copied to ignored `result/` only
after checking the ROOT and QA hashes in their completion receipts. In the
pinned Docker image their decoded hits matched the QA records: Tile 0 and Tile
11 each 6 (one/layer), gap 0 (one event retained), and multi-hit 12 (two/layer).
This validates the reader and mapping, not streaming window behavior.

## Validation and performance

The fixed image ran the baseline 29 tests (8 Replay and 21 timing reference)
and 49 Beam tests without skips. After integration, 32 Replay and timing
tests and 49 Beam tests passed without skips. The three added cases cover
MOSAIX windows and schedule tampering, all-layer-empty byte-for-byte replay
with EOS, and disconnect after DATA. The Beam suite covers profiles, Geant4
configuration and QA, HepMC3, saved inputs, Composer, response, timeframe ROOT,
and the timing adapter. The existing Replay suite covers pacing and empty
streams, missing receivers, bad bytes, truncated indexes, duplicate sequences,
a slow worker with bounded-queue backpressure, and truth-field rejection.

The saved timing reference receipt was checked against 122,949 bytes and 485
chunks across seven sources. All seven observed files matched the received
bytes. Four ROOT fixtures were reread and checked against their receipt hashes.
Tile 0 and Tile 11 had one hit per layer, the gap retained its single empty
event, and the multi-hit fixture had two hits per layer.

The real transport produced 84 MosaixHits in 32 events. The five-TF short run
selected three hit-bearing arrivals and one empty arrival. Its response
processed 18 hits, including 10 across Composer TF ownership, and emitted 13
pixel DATA records. A layer 2 missed periodic pulse left 1,242 timing records.
All seven streams matched the received bytes. A separate run using entries
0, 1, 0 produced 1,243 timing records and zero DATA, with seven byte-identical
received streams.

The benchmark reused the same transport ROOT and cycled its 32 entries
(`entry = i % 32`) at `i * 1000000000 + 100000000` ps for 1,000
1 ms TFs. It emitted 2,628 DATA and 247,009 timing records, totaling
41,981,138 bytes. The pinned linux/amd64 Docker image ran on an arm64 host.
The runs used loopback, 64 KiB maximum payload and queue capacity 8 per
source. The measured interval starts after READY and ends after all ACKs. Lag buckets give upper bounds from scheduled send deadline to ZeroMQ
send return. The lag metric starts at the quantized deadline for batched runs.
Rounding adds up to 1 ms of modeled time before that deadline.

| Schedule | Messages | Time to all ACKs | TF equivalents/s | Largest per-source p95 / p99 lag bounds | Max sampled queue depth |
|---|---:|---:|---:|---:|---:|
| Emission time, speed 1 | 246,008 | 11.104 s | 90.1 | 17.180 s / 17.180 s | 8 |
| 1 ms batching, speed 1 | 7,007 | 1.020 s | 980.2 | 1.049 ms / 2.097 ms | 3 |
| 1 ms batching, speed 1.1 | 7,007 | 0.927 s | 1,078.7 | 4.194 ms / 8.389 ms | 4 |

Each run produced a receipt for seven byte-identical streams. The 1.1× run
exceeded 1,000 TF equivalents/s for this one-second modeled load. At 1×,
including the final ACKs, the measured rate was 980.2. Receiver-side latency,
long-duration stability and operation across physical nodes remain unmeasured.

## Hardware inputs and scope

Hardware GTA/UTA/Region routing, pixel orientation, MXCR/board RAW encoding,
empty/readout-complete and late-data semantics require the actual bridge and
firmware revision, versioned decoder/bitfields, measured mapping, and golden
bytes. The output format is development JSONL. The Geometry project's ACTS
navigation result remains 19/21. TF Builder, NestDAQ and Tracking are outside
this integration.

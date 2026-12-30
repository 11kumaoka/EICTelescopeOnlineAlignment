# TF Builder for direct MXCR streams

The direct path accepts by default six MXCRAW01 v2 byte streams on separate ZeroMQ PULL
endpoints. Each configured input has a layer number and a GTA-to-logical-tile
permutation. The Step 3 Decoder validates the header, records and in-scope DATA
checksums, including records that span messages. One connection per layer
preserves that source's byte order. The finite Replayer run adds an empty
ZeroMQ message at the end of each stream when invoked with `--end-marker`.
That message is transport framing outside MXCR. The builder receives no
Sidecar, sender index, truth information or physical event identifier.

For sparse MXTF runs set `"active_layers": [0, 1, 2, 4]` in the input
configuration and provide only those four entries in `layers`, in that
order. Omission retains the six-layer requirement. Only participating
planes establish boundaries, coverage and progress. Their physical IDs
survive projection and the mask is included even when no plane has hits.
The legacy ETFB output still requires six layers. See the
[measured profile and comparison](mxcr-193254.md).

For the separate trigger-independent local Window resolver and measured
checks, see [local time reconstruction](mxcr-local-time.md). The default mode below uses periodic boundaries.
For `--sync-mode hit-correlation`, see [trigger-free MXTF](hit-mxtf.md).

## Observations and synchronization

| Observation | Use in the direct builder |
| --- | --- |
| DATA | Decode tile, pixels, explicit EMPTY packet and Window16. Validate hit checksums with the measured `plane0-20261217` tag convention. |
| TRIGGER | Use Trigger ID and `SYNC index - 1`. Validate Window16 against the absolute window. |
| HEARTBEAT | Treat the observed 64-bit SYNC-like field as an absolute Window anchor with the same one-based convention. Its raw counter fields carry no ownership or completion semantics. |
| READOUT_STATUS | Validate the wrapper Window16 against the two payload low bytes and resolve its modulo counter against the same anchors. This validates and counts the observation. |
| Header | Use a layer's nominal `sync_interval_cycles / clock_hz` to derive its Window duration. |

### Start of a measured stream

In the 2026-12-17 19:32:54 capture, **all DATA for each starting
Window followed its layer's first Trigger**. The builder relies on this
ordering. Until that layer accepts a Trigger, count and discard DATA after
framing, without decoding pixels or checking chip checksums. Use the
separate MXCR audit for full-file integrity and TRU/counter anomalies.
Keep one example offset per distinct Window16 between anchors (at most
65,536 per layer), carrying equality across repeated anchors. Report
`start_window_before_trigger` or `prefix_window_unresolved` as a quality
issue if the assumption fails or cannot be established under the anchor
model below. Discarded hits cannot be recovered. No counters or TRU bits
are corrected.

The `pre_trigger_data` audit rows give counts by layer, including streams
ending without a valid Trigger. HEARTBEAT and READOUT_STATUS retain their
raw bytes (hex), layer and offset in the audit and follow normal resolution.
Once a layer starts, its DATA follows the bounded buffering policy even
while other layers are waiting. Records preceding the first common origin
after local startup remain subject to the ordinary pre-sync audit.
Published windows count distinct DATA packets, including empty ones,
in `data_packets`.

Sub-window tick has no role in synchronization, ownership, time projection
or publication. The first common Trigger ID supplies each layer's origin.
For a DATA record between two accepted absolute anchors A and B, the
candidate range is `[max(0, A - counter_lag_windows), B]`. Before the first
anchor the lower bound is zero. This assumes a packet in the stream cannot
describe a window later than its following anchor. Accept a single candidate
congruent to Window16 modulo 65,536. Audit zero or multiple candidates.
An anchor that moves backwards and a repeated or decreasing Trigger ID
are audited. Resets of these counters require a separately established epoch.
Records after the last anchor have no upper bound and stay in the
`unbracketed_tail` audit. READOUT_STATUS cannot establish an absolute epoch
by itself. The bracket and its lag allowance are development assumptions.

For each consecutive common pair N and N+1, a layer owns
`[window(N), window(N+1))`. Each layer can have a different range and
Window count. A Trigger at the next boundary starts the next TF. A layer
whose boundary does not advance contributes an empty range and an issue.
If all active ranges have zero width, the pair is recorded in the audit and
no JEvent is emitted. A gap in common IDs leaves the corresponding
intervals unassigned. The audit retains individual observed IDs and
their per-layer windows. Data before the first common Trigger and data in
unassigned or still-open windows are audited. EOS never invents a closing
Trigger.

## Publication and quality

A common end Trigger establishes the bounds. Publication under the
development policy requires both a minimum elapsed receive wait
(`--wait-ms`, default 4 ms) and an absolute anchor at or beyond each
layer's end plus `--progress-windows` (default 2). An unresolved pending
DATA record that could fall before a layer's end delays publication.
The builder publishes an already bounded TF at `--timeout-ms` or EOS if
those conditions have not been established. The reported reasons are
`grace`, `timeout` and `eos`. The list of pending layers accompanies the
publication. READOUT_STATUS and HEARTBEAT never certify complete DATA
delivery. A single-source input stall is also bounded by a configurable
record limit. An idle timeout or a structural decode error is logged and
makes the receive command fail after any already bounded TFs are sent.

An observed hit in a window older than the preceding local Trigger is
stored separately as late DATA. Packets resolved to a published interval
are audited with their pixel values and do not modify the JEvent. An exact
repetition of the raw packet within a layer/window is treated as a duplicate
and audited. Repeated pixels in distinct packets are retained. With sparse
DATA, a hit-free TF has occupancy `unknown`. A hit-free TF is reported as
`empty` only when all owned windows have explicit Empty DATA for every
tile and the grace conditions are met.

If the MXCR header specifies `tiles`, each resolved DATA packet from an
unlisted GTA is counted and audited as `unconfigured_tile`, including Empty
DATA. The audit records the raw GTA, logical tile, layer, offset and absolute
Window. The builder retains the hits under the usual duplicate and lateness
rules. Omitting `tiles` leaves all twelve GTAs enabled.

For per-layer quality, `duplicate_data` and `unconfigured_tile` follow their
resolved Window, even when DATA arrives late. Diagnostics without a resolved
Window, such as `window_unresolved`, follow the local Trigger interval in which the
record was received. The audit field `receipt_trigger_id` identifies its
opening Trigger. Issues from skipped or unclosed intervals remain in the
audit and do not flag earlier TFs waiting for publication.

## Timeslice output contract

### Replay filter for reversed WindowID

The `mosaixReplayer.direct_mxcr_zmq` CLI defaults to `--skip-reversed-stf` for
periodic-trigger MXTF output. Use `--no-skip-reversed-stf` to reproduce unfiltered streams.
Periodic ETFB requires explicit opt-in. Hit correlation does not support the filter.
The filter applies to each layer, GTA and packet type (DATA or
READOUT_STATUS) independently in the original byte-stream order, using
the existing MXCR audit rule: `(current - previous) % 65536 >= 32768`.
Equal IDs and forward 16-bit wrap are valid. A large forward jump of at
least half the modulus is ambiguous under this rule and is also flagged.

If any active layer flags a transition, mark the common Trigger ID interval
[N, N+1) containing its receipt (after that layer's accepted Trigger N),
and discard the whole parent TF for **all** active layers. The offending
DATA packet is excluded at reception, including when it would otherwise be
assigned to an older TF. Already published TFs are never retroactively
changed. The other packets in the marked interval are discarded together
when the common parent closes. Trigger records and the local synchronization
are retained; no gaps are introduced into transmitted TF IDs or EOS counts.
This is a replay-quality filter, not a counter correction or a clock
calibration. It does not modify the MXCR files.

The Builder's `summary.json` reports `skipped_reversed_stf`; the
`audit.jsonl` contains each flagged transition and one skipped-STF entry
with Trigger IDs, affected and discarded layers, layer bounds, and buffered
hit discard counts (excluding the offending packet already dropped).
Skipped TFs are absent from `parents.jsonl`, acquisition and Window
monitoring logs, and the MXTF stream. Trigger-free hit-correlation mode is
not supported by this option.

The existing ETFB v2, acknowledged sender and `mosaix-tf-ack:` source carry
one Timeslice JEvent per emitted interval. Direct parents use the JSON schema
`mosaix-parent-mxcr-v1` with `time_basis: nominal_window`. The legacy
board-time parent continues to use `mosaix-parent-tf-v1`.

- `EventHeader` holds the sequential emitted TF index, supplied run number
  and weight 1. Timestamp 0 represents unavailable board time in the direct
  schema.
- `MosaixRawHits` holds CellID and the existing EDM fields. Charge 1 is a
  binary hit indication. Its signed 32-bit timestamp is the nominal window
  start relative to the **owning layer's start window in this TF**, in ps,
  or INT32_MIN on overflow.
- `MosaixTimeframeInfo` holds the original Trigger ID pair and a nominal
  window structure for each hit. The structure contains the local absolute
  window, relative window and exact rational start and duration in seconds.
  A hit uses `relative_window = absolute_window - first_trigger_window`
  and start time `relative_window * sync_interval_cycles / clock_hz`. The
  current per-layer calibration offset is zero. The explicit per-layer
  coordinate leaves room for a future external calibration without using
  sub-window ticks.
- The PODIO Frame parameter `MosaixTimeframe` retains the full JSON,
  including per-layer bounds, nominal clocks, quality, observed tiles and
  the coordinates needed for a later ±1 Window query. It is checked
  against the EDM collections on decoding.

The timestamp represents the nominal start of a discrete integration window
(typically 50 µs wide). It provides no estimate of particle arrival time or
precise physical alignment among layers. `MosaixTimeframeInfo::complete`
remains false for direct parents because the hardware has not provided a
confirmed completion signal.

## Run and verify in the fixed EIC environment

Build the C++ targets using the [parent JEvent guide](eicrecon-parent.md).
Generate the six files using the [mixed Replayer guide](../../docs/MOSAIX_BEAMTEST_REPLAYER.md#mixed-mxcr-replay-with-in-band-observations).
All processes with loopback/IPC endpoints must run in the same container.

The automated E2E check runs the existing Replayer, six direct PULL inputs,
the acknowledged C++ sender and actual EICrecon. It compares every JEvent
with both the sender metadata and an independent check of the fixture's
Window and pixel contents.

```bash
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
r=$(mktemp -d result/direct_mxcr_NEW.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_direct_mxcr \
  --export "$export_dir" --build "$build_dir" --output "$r/events"
bash environment/run.sh python3 -B -m validation.check_direct_mxcr \
  --tick-invariance "$export_dir" --output "$r/mutated"
bash environment/run.sh python3 -B -m validation.check_direct_mxcr \
  --benchmark 30000 --build "$build_dir" --output "$r/benchmark"
cp "$HOME/Downloads/plane0_20261217_104918.mxcr" "$r/measured.mxcr"
bash environment/run.sh python3 -B -m validation.check_direct_mxcr --measured "$r/measured.mxcr"
```

For separate processes, start EICrecon as in the parent guide, then run
`python3 -m mosaixReplayer.direct_mxcr_zmq --input-config "$input_cfg" --output-dir "$out" --etfb-sender "$sender" --output-endpoint "$endpoint"`.
The input config is a JSON object with `layers` containing six objects
with `layer`, `endpoint` and `gta_to_logical_tile`. Set the six sender
endpoints to match those PULL binds, then run
`python3 -m mosaixReplayer.mxcr_filesink send "$sender_cfg" --end-marker`.
The sender alone can use a schedule for pacing. The tick-invariance test uses
a virtual receiving clock with identical arrivals across three variants.
It compares the full emitted documents, boundary-observation times and audit.
The benchmark uses late DATA at 600 µs cadence and measures boundary-observed
to JANA audit latency. Throughput and peak RSS describe that workload.

The measured input is one layer. Neither six-layer hardware synchronization
nor hardware counter resets, true readout completeness, direct NestDAQ
compatibility or high-occupancy hardware performance has been established.

## Common MXTF output (Step 6-4)

Choose either the existing `--etfb-sender` or the new pair
`--mxtf-sender` and `--mxtf-ready`. Both consume the same published intervals.
The builder retains the original `parents.jsonl` and `audit.jsonl` with
Trigger IDs, absolute windows, synchronization, quality and late-data diagnostics.
Only the TF index and the ordered hits go to the MXTF sender over stdin.
The C++ sender uses `MosaixZmqSender` to serialize one MXTF FlatBuffer per
ETZ1 DATA request. ACK confirms validated reception. Check the EICrecon
parent audit for processed JEvents.

The TF index becomes `timeframe_id`. The logical tile already includes the
GTA mapping. Pixel X and Z become column and row. Each window contributes
`hits` followed by `late_hits`, retaining repeated pixels. A hit-free TF
has an empty vector. Publication decisions stay in DirectTFBuilder.

For every TF compute the minimum of `window_begin - first_trigger_window`
over all active layers, including layers without hits. Subtract this single
origin from every hit's `relative_window`. For example, starts 5 through 10
and hits at relative windows 7 through 12 give MXTF windows 2 through 7.
With a 50 µs width, the first and last nominal times are 100 and 350 µs.
ETFB RawTrackerHit uses elapsed time from each layer's own start and gives
100 µs for both. The common coordinate preserves the five-window separation.
Absolute timing and late flags remain available in the builder logs. No
sub-window tick is used.

Supply the current run's newly created ready receipt to the builder.
The advertised endpoint must match the output endpoint exactly. The builder
checks MXTF mode, run number and the EICrecon integration width. Each layer
must satisfy `sync_interval_cycles * 10^12 == clock_hz * integration_window_ps`.
Nonzero calibration offsets, inconsistent bounds and windows outside uint32
are unsupported. A stale receipt for the same endpoint and run cannot be
distinguished automatically. Use a new directory for each run.

### Reproduce the six-stream comparison

From the host, after configuring the telescope build with the parent guide:

```bash
d=build/mosaix_step62
bash environment/run.sh cmake --build "$d" -j 3 --target TelescopeStreaming \
  MosaixParentAudit MosaixTimeframeSender MosaixMxtfSender
r=$(mktemp -d result/mxtf64.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_direct_mxtf \
  --build "$d" --output "$r/direct"
```

This launches the six-input Replayer, builder, sender and EICrecon in one
container. It writes the input configurations, parent and hit records,
EICrecon receipts and process logs below the output directory. The cases
include Window16 wrap, different bounds, repeated pixels, changed Trigger
ticks and a packet sent 500 ms after the initial batch.

### Run with separate processes in the same container

Use a new run directory and the input and replay configs described above.
The following commands share the same shell variables. Wait for each ready
file before starting its upstream producer.

```bash
d=build/mosaix_step62
export JANA_PLUGIN_PATH="$PWD/$d:$JANA_PLUGIN_PATH"
r=$(mktemp -d result/direct-mxtf.XXXXXX)
endpoint=tcp://127.0.0.1:5569
eicrecon -Pplugins_to_ignore=default -Pplugins=log,TelescopeStreaming,MosaixParentAudit \
  -Pnthreads=1 -Pmosaix_audit:output="$r/events.jsonl" \
  -Ptelescope_zmq_source:run_id=direct-mxcr -Ptelescope_zmq_source:run_number=42 \
  -Ptelescope_zmq_source:integration_window_ps=50000000 \
  -Ptelescope_zmq_source:ready_file="$r/ready.json" \
  -Ptelescope_zmq_source:eos_file="$r/eos.json" "mosaix-mxtf-ack:$endpoint" &
eic=$!
until test -f "$r/ready.json"; do kill -0 "$eic" || exit 1; sleep 0.1; done
python3 -B -m mosaixReplayer.direct_mxcr_zmq --input-config "$input_cfg" \
  --output-dir "$r/builder" --run-number 42 --output-endpoint "$endpoint" \
  --mxtf-ready "$r/ready.json" --mxtf-sender "$d/streaming_zeromq/MosaixMxtfSender" &
builder=$!
until test -f "$r/builder/ready.json"; do kill -0 "$builder" || exit 1; sleep 0.1; done
python3 -B -m mosaixReplayer.mxcr_filesink send "$sender_cfg" --end-marker
wait "$builder" && wait "$eic"
```

## Measured six-plane regression (2026-12-17 19:32:54)

Read each original file from its header through Trigger 1001 inclusive.
Advance one Trigger at a time per layer using a logical clock and zero
grace duration, retaining the standard progress requirement and buffer
limits. This checks record ownership without testing real-time pacing.
The first 999 TFs published with progress, the last at EOS. Trigger 1001
also opens an unclosed interval which is audited and never published.
All 36 HEARTBEAT and 40,108 READOUT_STATUS observations were logged and
all status windows resolved. No start-window conflict was reported.

| Plane | Excluded DATA | First Window | DATA in = out | Pixels in = out |
| --- | ---: | ---: | ---: | ---: |
| 0 | 1,460,352 | 121696 | 144,000 | 6,340 |
| 1 | 1,337,160 | 121560 | 132,000 | 745 |
| 2 | 1,457,052 | 121421 | 144,000 | 7,480 |
| 3 | 1,461,156 | 121763 | 144,000 | 1,369 |
| 4 | 1,338,755 | 121705 | 132,000 | 2,065 |
| 5 | 1,216,130 | 121613 | 120,000 | 29,270 |
| Total | 8,270,605 | | 816,000 | 47,269 |

The independent input count uses Window16 displacement from Trigger 1.
Each layer spans 12,000 windows, well within one modulus. Require one
packet per configured GTA per window, including empty packets. Compare
packet and pixel counts by plane and window before projecting to MXTF,
which carries hits only. The intermediate frames.jsonl is sender input.
The C++ sender serializes each TF as MXTF and waits for its ZeroMQ ACK.
EICrecon reads the 50 µs windows with validation run number 42.
The identity GTA mapping and repository geometry are provisional.
Reconstruction checks cover RawHit cell ID, charge and time, RecHit
position finiteness and the association to the corresponding RawHit.
With `MosaixSplitting:reconstructOnly=1` and `mosaix_audit:check_rec_hits=1`,
the receiver confirmed EOS sequence 1,000 and processed 1,000 Timeslices,
47,269 RawHits and 47,269 RecHits. The parent-only mode leaves PhysicsEvent
unfolding disabled for this check. This does not calibrate the physical
plane mapping or alignment.

To reproduce with a new output directory and a read-only capture mount:

```bash
d=build/measured
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B "$d" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON
bash environment/run.sh cmake --build "$d" -j3 --target TelescopeStreaming \
  MosaixParentAudit MosaixSplitting MosaixMxtfSender
r=$(mktemp -d result/measured.XXXXXX)
docker run --rm --platform linux/amd64 -v "$PWD:/work" \
  -v "$HOME/Downloads/MOSAIX_20261217_193254:/capture:ro" -w /work/result/.environment \
  eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05 \
  bash -lc 'cd /work && python3 -B -m validation.check_measured_mxtf --source /capture --build "$1" --output "$2"' \
  testbench "$d" "$r/data"
```

### Periodic Trigger-synchronized replay of measured files

Independent byte-stream producers can advance at very different trigger rates
when the layers have different occupancy or pre-trigger payload sizes. For
large measured runs, choose the new replay mode (builder options unchanged):

```bash
python3 -Bu -m mosaixReplayer.mxcr_filesink send "$sender_cfg" \
  --trigger-synchronized --chunk-size 32768 --hwm 1 \
  --timeout-ms 120000 --end-marker
```

The Replayer scans each original mixed MXCR stream up to its next increasing
Trigger ID. It sends the original byte ranges for the smallest pending ID from
all layers containing that ID before proceeding to the next ID. Missing IDs
are not fabricated. File headers, pre-trigger records, duplicate triggers,
DATA, HEARTBEAT, READOUT_STATUS and trailing bytes are preserved in file order.
Trigger ID regression or a source without any trigger is rejected explicitly.
A Window16 wrap does not affect the ordering. Original files are not edited.
No normal end marker is emitted until all transmitted bytes pass size and
SHA-256 verification. The existing independent/scheduled mode is unchanged;
this new mode does not accept `--data-only`, schedule indexes or `--speed`
overrides. The reported common/incomplete rounds describe sender-side
progress, not TF publication. A PUSH send is still enqueue-only, not a
receiver acknowledgement; keep HWM small and verify Builder/EICrecon EOS.
Long gaps, counter resets, or prolonged downstream stalls may still cause
Builder errors. This mode does not repair malformed DATA or window reversals.

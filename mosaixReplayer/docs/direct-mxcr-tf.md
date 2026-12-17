# TF Builder for six direct MXCR streams

The direct path accepts six MXCRAW01 v2 byte streams on separate ZeroMQ PULL
endpoints. Each configured input has a layer number and a GTA-to-logical-tile
permutation. The Step 3 Decoder validates the header, records and DATA
checksums, including records that span messages. One connection per layer
preserves that source's byte order. The finite Replayer run adds an empty
ZeroMQ message at the end of each stream when invoked with `--end-marker`.
That message is transport framing outside MXCR. The builder receives no
Sidecar, sender index, truth information or physical event identifier.

## Observations and synchronization

| Observation | Use in the direct builder |
| --- | --- |
| DATA | Decode tile, pixels, explicit EMPTY packet and Window16. Validate hit checksums with the measured `plane0-20261217` tag convention. |
| TRIGGER | Use Trigger ID and `SYNC index - 1`. Validate Window16 against the absolute window. |
| HEARTBEAT | Treat the observed 64-bit SYNC-like field as an absolute Window anchor with the same one-based convention. Its raw counter fields carry no ownership or completion semantics. |
| READOUT_STATUS | Validate the wrapper Window16 against the two payload low bytes and resolve its modulo counter against the same anchors. This validates and counts the observation. |
| Header | Use a layer's nominal `sync_interval_cycles / clock_hz` to derive its Window duration. |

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
If all six ranges have zero width, the pair is recorded in the audit and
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

## Timeslice output contract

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

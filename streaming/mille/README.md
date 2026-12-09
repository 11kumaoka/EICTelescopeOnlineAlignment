# Mille record streaming

This directory adds an optional output backend to the existing native
alignment calculation. It does not change ACTS propagation, measurement
selection, whitening, residuals, derivative labels, row order, Pede settings,
Geometry correction, or convergence policy.

The shared boundary is the official `Mille::MilleRecord` API:

- file mode (the default) keeps `Mille::spawnMilleRecord(path, true, false)`;
- ZeroMQ mode receives the same `addData()` calls in the same order;
- one accepted track becomes one `EMIL` FlatBuffers DATA payload;
- the Collector replays the official encoded buffer through a one-record
  `Mille::IMilleReader`, `MilleRecord::copyRecord()`, and `writeRecord()`.

Using `copyRecord()` is important. A writer already has the next record's
leading `(0,0)` marker after `writeRecord()`; appending with `copyToBuffer()`
would duplicate that marker from the second track onward.

## Wire mapping

`MilleTrackRecord.fbs` preserves one complete official buffer. No EDM or ACTS
value is recalculated by the serialization layer.

| `TrackRecord` field | Source / validation |
| --- | --- |
| `wire_schema_version` | EMIL application schema, currently 1 |
| `stream_id`, `sequence` | Must exactly match the ETZ1 transport envelope |
| `run_number`, `event_number` | Current JANA event identity; duplicate pairs are refused in the current one-track-per-event scope |
| `model_id` | SHA-256 of the compiled `NativeMilleModel` gate |
| `configuration_id` | SHA-256 of the exact alignment configuration file |
| `geometry_id` | SHA-256 of the active compact Geometry XML |
| `precision` | Official Mille storage precision; Telescope native alignment uses Float64 |
| `scalar_measurements` | 10 for the validated five-layer, two-coordinate track |
| `integer_buffer` | Official positional labels, including all zero delimiters and the leading record marker |
| `value_buffer` | Corresponding official float/double values represented as FlatBuffers doubles; Float32 values must round-trip exactly |

The deserializer verifies the FlatBuffers identifier/schema, identities,
vector lengths, finite values, leading marker, and the expected number of
measurement delimiters. The Collector also verifies consecutive stream
sequence, constant precision and scientific identities, unique event identity,
the configured accepted-track count for every batch, and that EOS occurs only
at a batch boundary. Batch sequence is derived from the validated stream
sequence and `accepted_tracks_per_batch`; no scientific value is recalculated.

## Delivery and publication

Mille uses ETZ1 protocol v3 with payload encoding `EMIL=2`. The sender's ZeroMQ
socket is constructed, used, and destroyed on one dedicated I/O thread, so
JANA lifecycle thread changes cannot violate ZeroMQ socket affinity. Each
`commitRecord()` waits for its ACK and propagates a send failure to EICrecon.

The Collector enables deferred application ACK. For every DATA record it:

1. validates EMIL and all identities;
2. replays it through the official Mille API;
3. flushes, checks the exact canonical byte count, and calls `fsync`;
4. only then acknowledges the transport sequence.

For a configured `accepted_tracks_per_batch=N`, DATA number N is also the
batch-completion marker. Before ACKing that record, the Collector closes and
reopens the batch binary with the official reader, publishes the binary, report
and completion marker with no-replace links, and fsyncs their directory. A
long-lived EICrecon producer may then continue with the next independent batch;
producer EOS is not required for an already complete batch.

Two data-use scopes are deliberately distinct. A long-lived producer has one
immutable Geometry ID and must use `disjoint_accepted_tracks`: a run/event pair
may occur in only one Batch in that stream. The automatic correction Controller
uses `replay_frozen_events_across_geometry`, but only with exactly one Batch per
Collector session; it restarts EICrecon/Collector for the next Geometry and
checks that the same ordered frozen events were reconstructed again. The
Collector refuses the replay policy with zero/unbounded or more than one
expected Batch because a single session cannot cross a Geometry boundary.

EOS terminates the transport session and is valid only between batches. EOS
with a nonempty partial batch is an error and cannot publish that batch or
trigger Pede. Pede is started only after the Controller validates the durable
completion marker, exact accepted-track count, official ten-row record decode,
run/event audit, and the expected model, configuration, data and Geometry IDs.
Producer liveness alone is neither a success nor failure condition for a batch.

The Collector's `--timeout-ms` is one ZeroMQ receive/ACK poll interval. The
optional `--maximum-consecutive-timeouts` controls its idle deadline and
defaults to 10; zero disables that deadline for receiver-first operation. In
that mode the Run Control supervisor, rather than the scientific Collector,
owns startup, interruption, and post-EOS finalization deadlines.

Failed attempts retain their uniquely named partial file and never publish a
completion marker. There is no in-place partial-batch resume; a supervised
Controller retry uses a new stage. Loss of the ACK for the threshold DATA can
still make the producer report failure after the Collector has durably
published the complete batch. The Controller requires the sealed batch
identity and does not infer success from an ambiguous transport outcome.

## Controller use

Existing runs remain file-based. Select the Collector explicitly:

```bash
python3 -B -m calibration.controller start \
  --run result/NEW_RUN \
  --raw result/INPUT/raw/projection/channels.root \
  --input-provenance result/INPUT/raw/provenance.json \
  --geometry result/INPUT/preparation/initial.xml \
  --config calibration/alignment/config/l1_global_y.json \
  --build build/streaming_integration \
  --events 63 --chi2-cut 1000 \
  --mille-transport zeromq \
  --accepted-tracks-per-batch 63 \
  --data-reuse-policy replay_frozen_events_across_geometry \
  --validation-mode diagnostic --geometry-aware-holes \
  --minimum-corrections 1 --maximum-corrections 1
```

The Collector binds only to an ephemeral `127.0.0.1` TCP endpoint and publishes
that resolved endpoint in a ready receipt. No machine-specific path is stored
in source or build configuration. Every batch has its own binary, report,
completion marker and Geometry ID. Multiple batches produced by one EICrecon
process necessarily use that process's unchanged Geometry and are independent
statistical batches, not correction iterations.

At the protocol level, `(stream_id, batch_sequence)` is the transport-local
Batch key. The Controller additionally computes a SHA-256 `batch_id` from the
immutable scientific/data identities, correction index, exact track count and
ordered event-identity digest, then binds that ID to the binary and completion
artifact hashes before Pede.

In the automatic Controller, `data_id` is the SHA-256 of the frozen ordered
run/event identities together with the selected RawHit payload digest. It is
therefore stable across Geometry restarts without depending on a machine path
or ROOT file metadata. A standalone Collector caller must supply and preserve
an equivalent lowercase SHA-256 identity for its own immutable input selection.

The automatic correction workflow uses the explicit
`replay_frozen_events_across_geometry` policy: it replays the same sealed Raw
run/event identities after each Geometry update, but regenerates tracks, Mille
equations, Pede results and Geometry audits. A correction therefore starts a
fresh EICrecon process so DD4hep and ACTS contexts are rebuilt with the new
Geometry ID; no in-process Geometry mutation is claimed. Existing Pede,
independent Schur checks, Geometry correction/audits, checkpoint sealing, and
the convergence loop remain unchanged. `maximum_corrections=N` permits at most
N applied updates plus one final fresh fit that certifies the last candidate.

The present automatic correction Controller intentionally consumes one Batch
from one EICrecon process per Geometry iteration and waits for EICrecon's final
audit artifacts and session EOS before starting Pede. The standalone Collector
and its CTest already finalize multiple disjoint Batches while one producer
continues running; concurrent Controller consumption/Pede while that producer
is still running is a separate orchestration step and is not claimed here.

For a fresh clone, configure the optional serialization, transport, and Mille
targets together. The paths below are repository-relative and do not encode a
developer-specific installation:

```bash
cmake -S localDetEICrecon/experimental/telescope \
  -B build/streaming_integration \
  -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON
cmake --build build/streaming_integration -j2
ctest --test-dir build/streaming_integration --output-on-failure
python3 -B -m unittest \
  validation.test_mille_collector_controller \
  validation.test_calibration_controller
```

The dependency setup and `MILLEPEDE_PREFIX` selection remain the repository's
standard ones described in [`docs/QUICKSTART.md`](../../docs/QUICKSTART.md).

`TelescopeMilleStreamingTest` compares the existing official file writer with
the real dedicated-thread ZMQ sink and Collector byte for byte, and exercises
multiple threshold-completed batches on one producer stream. The Controller
tests require a valid durable batch before Pede/reconstruction completion and
preserve the file-mode command contract.

## Current scope

- The maintained workflow deliberately runs EICrecon with `-Pnthreads=1`, so
  transport order is the canonical file order. A future multi-worker producer
  needs explicit event/track reordering before byte-order equivalence can be
  claimed.
- The present telescope contract is one accepted track per event. Supporting
  multiple tracks per event requires a `track_index` identity.
- One running EICrecon process has one immutable Geometry ID. A later batch may
  use a new Geometry only after a controlled process restart/reload boundary.
- The final Pede C-binary uses the local official library's native ABI. Mixed
  endianness or non-32-bit `int` hosts are outside this prototype.
- The loopback transport is unauthenticated. Remote deployment requires a
  separate authentication and authorization design.
- Deliberate deferred-ACK-loss fault injection is not yet covered; ordinary
  retry/duplicate suppression and durable two-record collection are tested.

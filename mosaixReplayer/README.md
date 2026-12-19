# MOSAIX RAW Replayer

[統合版の起動手順と同期方式の選択](../docs/MOSAIX_TESTBEAM.md)

## Status and scope

Updated 2026-12-12. The MOSAIX development chain connects saved KEK beam,
Geant4, Composer, six-layer window response and byte-preserving seven-source
replay. It uses assumed periodic triggers, independent source clocks and finite
counters. The hardware codec and mapping remain open. See the
[run instructions, validation and benchmark](docs/implementation-status.md) and
the [timing contract](docs/timing-model.md).

See [MXCR DATA, FileSink pilot and ROOT export](docs/mxcr.md) for the measured
prefix and the six-source pilot configuration.

For the integrated workflow, see [MOSAIX Beamtest simulation and MXCR replay](../docs/MOSAIX_BEAMTEST_REPLAYER.md).

For trigger-free MXCR, see [local Window recovery](docs/mxcr-local-time.md),
[hit-based inter-plane time calibration](docs/hit-time.md),
[initial buffering and ordered release](docs/hit-buffer.md), and
[fixed-width hit timeframes](docs/hit-tf.md).
See [hit correlation over ZeroMQ](docs/hit-mxtf.md) for the integrated MXTF and EICrecon run.

## Run the timing reference

From the repository root (the tests also require pyzmq):

```bash
python3 mosaixReplayer/timing_model.py \
  --config mosaixReplayer/configs/timing_assumed.json \
  --out-dir output/mosaix_timing

bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests -v
```

The first command creates a new output directory and refuses an existing one.
`observed/` contains seven source streams. `truth.jsonl` and `manifest.json`
contain validation information, including the true clock/fault configuration;
they are not DAQ inputs. The example is explicitly an assumed profile, not a
validated hardware configuration.

## Intended integration

The intended workflow is:

1. Compose simulation timeframes and digitize offline.
2. Eventually encode the continuous-readout observations into one verified
   hardware-compatible RAW stream per MOSAIX layer and a separate trigger-board
   stream. The current development profile does not perform this encoding.
3. Replay the prepared bytes using a common playback scheduler and independent
   source workers, initially through ZeroMQ over TCP.
4. Record and build DAQ timeframes in a separate application, with an adapter for
   the actual NestDAQ input contract.

The initial detector configuration has six layers. Source IDs, active tiles,
endpoints, and the presence of the trigger-board source belong to the explicit
run configuration. They must not be inferred solely from files or peers that
happen to be present.

## RAW and metadata ownership

- Preserve the existing hardware/bridge payload, including timing, trigger,
  status, and empty-window information that the actual format carries.
- Confirm the format revision, byte layout, counter semantics, and empty-window
  representation against the real specification, decoder, and sample data before
  implementing an encoder. File extension alone does not establish compatibility.
- Keep transport metadata outside the sensor payload. Its proposed responsibilities
  are source/session identity, sequence, byte framing, and transport integrity.
  This document does not define a new hardware field or a final wire layout.
- Create common TF identifiers, alignment quality, completeness, and missing-source
  metadata in the DAQ layer from observed data and run configuration.
- Create reconstruction EventHeader information in the DAQ-to-EICrecon adapter.
- Keep MC truth, original simulation event IDs, true arrival times, and true clock
  parameters in offline validation data. They must not be inputs to DAQ alignment
  or reconstruction decisions.

Replay indexes may contain file offsets and release times for scheduling. A
simulation TF ID or a truth-derived boundary in that index must not become an
authoritative TF label for the hardware-equivalent builder.

The existing
[version-1 FlatBuffers prototype](https://github.com/11kumaoka/EICTelescopeOnlineAlignment/blob/a524bc56999fad339372aad1be991ca5740873eb/streaming/serialization/README.md)
supports EventHeader and RawTrackerHit collections and rejects arbitrary PODIO
GenericParameters. New DAQ quality, clock correspondence, and trigger metadata
require an explicit schema extension or a separate DAQ envelope and adapter.

## Empty periods and completion

Never remove a timeframe or compress the frame numbering because a layer has no
hits. All layers may be empty and the trigger board may have no physics triggers
while the periodic boundary sequence continues.

The builder must distinguish these proposed software states:

| State | Meaning |
|---|---|
| `complete_with_hits` | Relevant readout is complete and contains hits |
| `complete_empty` | Relevant readout is complete and contains zero hits |
| `incomplete` / `missing` | Part of the readout, or an entire expected source, is absent |
| `not_expected` | The source is explicitly outside the run configuration |

Alignment quality (`confirmed`, `estimated`, `unknown`) is a separate dimension.
Readout live time and hardware errors also remain distinct from transport
completeness. Dead pixels or an angled track do not make an active layer
`not_expected`.

A boundary marker is not automatically a readout-completion watermark. The
protocol may deliver a marker before the data associated with that boundary.
Maintain separate `boundary_seen` and `readout_complete` state. The completion
condition must be justified by the actual format and ordering guarantees,
including active tile/window coverage and error information where available.
Silence, a later clock snapshot, or a timeout must not be converted into
`complete_empty` without such a guarantee.

If the actual RAW protocol cannot prove completion, retain an unknown/incomplete
state or define an explicit bridge/DAQ completion contract. Do not invent an
`EMPTY` hardware record or borrow an opcode from a synthetic format.

Generate the frame series from established periodic boundaries, not from the first
hit. Retain partial intervals at run boundaries, including empty partial tails.
Distinguish a normal drained end of run from a truncated file or failed worker.
Preserve late data for an incomplete frame; do not move it into the next frame.

## Independent clocks and periodic triggers

Model each sensor/readout clock independently. A periodic pulse observed by all
sources provides correspondence points; it does not establish a common clock
phase or frequency.

Keep these identifiers and domains separate:

- Canonical periodic boundary index, established by DAQ alignment.
- Each source's local trigger count and window counter.
- Trigger-board physics-trigger identifiers and board clock counters.
- Transport sequence and run/session epoch.
- Simulation truth time and playback host time.

A missed periodic pulse can change a sensor's subsequent local trigger count.
Matching equal local counts or joining the next message from each source is
therefore insufficient. Establish a startup anchor and a documented matching
rule using observed counters, timestamps, and bounded clock behavior. Uniform
periodic pulses alone can leave an integer-period ambiguity when the startup
epoch is unknown. Mark ambiguous alignment rather than silently shifting it.

Counter wrap, reset, reconnect, and long gaps must be distinguishable under the
supported acquisition conditions. A decreasing counter alone is not proof of a
wrap. Do not join unrelated epochs.

Digitization/readout modeling must use the source-specific clock and integration
windows. Changing timestamps only after digitization can produce inconsistent
pixel merging. ROOT entry boundaries must not reset detector state or clocks.

A readout window may cross a common TF boundary. Preserve the whole observation,
its local identity, and its supported time interval under a documented ownership
rule. Reconstruction may need adjacent frames and duplicate suppression. Do not
create per-hit timing finer than the detector observed, and do not assume a fixed
one-frame search margin without validation.

Observed physics-trigger patterns and times may inform event identification.
Do not assume one generated particle equals one recorded physics trigger;
acceptance, coincidence, thresholds, dead time, and busy behavior belong to the
trigger-response model.

## Replay and transport

Online replay should read prepared bytes and perform scheduling, bounded
buffering, sending, and accounting. Particle arrival generation, pileup,
digitization, hardware mapping, and RAW encoding belong offline.

Replay speed must not change RAW values or observed timestamps. For complete,
loss-free replay, it must not change alignment results either; timeout or buffer
failures must be reported separately. Physical event rate, simulation TF width, periodic-trigger interval,
transport chunk size, replay rate, and latency are separate quantities.

Preserve order within each source. A slow worker must cause an explicit policy
such as backpressure or a reported failed replay, never silent source omission.
Intentional loss injection must be separately configured and recorded.

ZeroMQ usage alone does not establish NestDAQ compatibility. Agree on payload,
framing, source identifiers, headers, completion semantics, and start/stop behavior
with the receiving adapter. For byte-stream inputs, handle partial and combined
records independently of socket receive boundaries.

Verify receive-side bytes, sequences, and digests. A successful send is not proof
of receiver persistence. Stop the source, drain pending data, confirm completion,
and then stop the sink according to the adapter contract.

## Implementation order

1. Implement and validate the explicitly assumed timing/periodic model. Use the
   sandbox architecture for the pre-EICrecon path while documenting model limits.
2. Prepare independent replay/recording and observed-data frame building; keep the
   temporary builder in its separate application. Establish finite-counter
   interpretation before applying the sandbox's monotonic-time frame matcher.
3. Confirm the real RAW and trigger-board contracts, including empty periods,
   boundary ordering, completion evidence, reset, and wrap semantics. This gates
   hardware-compatibility claims, not development of the assumed model.
4. Integrate offline ROOT-to-RAW encoding and validate with the real decoder, then
   connect the temporary online builder and the NestDAQ adapter.
5. Connect EICrecon and measure throughput, latency, and reconstruction behavior.

Initially prefer correct failure/unknown reporting over speculative recovery of
missing boundaries. Automatic interpolation requires explicit, tested bounds.

## Minimum acceptance cases

| Case | Required behavior |
|---|---|
| One or all layers empty | Frame series retained; empty is not missing |
| No physics triggers | Periodic boundary progression still represented |
| Marker before delayed data | No premature closure or shift into the next TF |
| Independent offsets/drifts | Alignment uses observed data, not truth parameters |
| Missed periodic pulse | No permanent silent index shift |
| Lost or duplicate fragment | Detect loss; duplicates do not satisfy distinct-source coverage |
| Missing entire source | Detected against the expected-source configuration |
| Reset, wrap, reconnect | Epoch and counter interpretation remain explicit |
| Busy/readout pause | Acquisition gaps are not counted as normal empty exposure |
| Partial start/end or truncated input | Partial/incomplete state retained |
| Changed playback rate | Payload and reconstructed temporal relationships unchanged |
| Truth unavailable | DAQ and reconstruction results unchanged |
| Target 1,000 TF/s | Receiver integrity and latency measured at representative byte rates |

## Public reference implementation and limits

The inspected
[test-beam-sandbox revision](https://github.com/BongHwi/test-beam-sandbox/tree/319c599c406967ad348dfb684796345a29ea15ba)
models independent clocks, periodic triggers, missing pulses, a separate trigger
board, and offline frame building. Its synthetic `MSRAWV01` format, `TICK`
records, and virtual clock constants are not definitions of real MOSAIX `.mxcr`
or of the physical trigger board.

- [Clock model](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/clock.py)
- [Periodic pulses](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/periodic.py)
- [Empty-period writer behavior](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/rawstream.py)
- [Offline framebuilder and its matching assumptions](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/nestdaq_mode/framebuilder.py)
- [NestDAQ connection and shutdown notes](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/docs/nestdaq.md)

The inspected
[NestDAQ TimeFrameBuilder](https://github.com/spadi-alliance/nestdaq-user-impl/blob/e3fae4b05200e2649dbca9d1f0f768d8322be98e/TimeFrameBuilder.cxx)
supports TF identifiers and optional incomplete-frame output. Its defaults and
peer-count-derived source count must be checked against this project's explicit
expected-source and incomplete-frame policy.

The [TempTF builder](docs/temp-tf.md) converts the seven MOSAIX observation streams into common timeframes and verifies a ZeroMQ round trip.
The [EICrecon parent TF runbook](docs/eicrecon-parent.md) covers six-layer
Periodic Trigger synchronization, ETFB v2, acknowledged ZeroMQ transport,
one Timeslice JEvent per TF and measured throughput with hits.

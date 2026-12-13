# Timing, periodic triggers, and finite counters

Updated: 2026-12-12. This contract extends the replay design with an explicitly
assumed timing model. It is not a statement of the deployed MOSAIX or trigger-board
firmware format.

## Development policy

Use the public `test-beam-sandbox` as the architectural reference before EICrecon:
independent sensor clocks, a shared periodic source, a separate trigger-board
stream, continuous readout progress, recording, and observed-data frame building.
The project timing model extends that reference with explicit finite counters and
counter resets. Hardware codecs remain separate adapters.

The inspected sandbox supports a wrapped 16-bit synthetic window counter and its
reconstruction, but its general clock and trigger timestamps do not model arbitrary
finite-width rollover or mid-run hardware resets. Its frame matcher expects
already-monotonic local timestamps and has bounded initial-offset and drift
assumptions. Consequently, finite-counter interpretation precedes periodic matching.
Unknown wrap/reset histories must remain unknown rather than being filled from
simulation truth.

References:

- [Clock](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/clock.py)
- [Window representation and reader](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/rawstream.py)
- [Periodic source](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/msensor/periodic.py)
- [Frame matcher](https://github.com/BongHwi/test-beam-sandbox/blob/319c599c406967ad348dfb684796345a29ea15ba/nestdaq_mode/framebuilder.py)

## Three representations of time

| Representation | Meaning | Owner |
|---|---|---|
| Integer, run-relative truth time in ps | Monotonic simulation reference | Composer and offline validation |
| Local finite counters and readout observations | Values observable from a source under the selected model | Digitization / readout emulation / encoder |
| TF- or candidate-relative reconstructed time | Derived from observed counters and established alignment | DAQ-to-EICrecon adapter |

Playback host time is only a scheduling clock. It is not any of these detector
timestamps. Changing the playback rate must not change generated counter values.

## Periodic-trigger assumption

The project discussion proposes periodic triggers for MOSAIX frame boundaries and
a separate board record of physics-trigger patterns and times. Implement this as
one board-side periodic schedule distributed to all sensors. Do not generate six
independent periodic schedules from their local SYNC counters.

The initial assumed example uses:

| Parameter | Example | Evidence status |
|---|---|---|
| Trigger-board nominal clock | 100 MHz | Assumed counter clock for this profile |
| Period | 100,000 board ticks = 1 ms nominally | Selected test value |
| Sensor nominal readout clock | 40 MHz | Assumed model parameter |
| Local SYNC interval | 1,000 sensor ticks = 25 microseconds nominally | Selected test value |
| Period/SYNC ratio | 40 at nominal rates | Within the requested 20 to 50 range |
| Sensor clock drift and phase | Independent per source | Synthetic test settings |
| Counter widths and initial values | Explicit in configuration | Synthetic, not hardware claims |
| Reset on periodic trigger | Disabled | No such action is specified by the boundary proposal |
| Mid-run counter resets / missed pulses | Disabled in the normal example; injectable | Fault-test assumptions |

Independent sensor clocks mean that a board interval need not contain exactly 40
local windows. The ratio describes the nominal settings, not a per-layer matching
rule. A board drift also changes the physical time corresponding to a fixed number
of board ticks.

Each sensor captures the common pulse using its own modeled local clock and
advances a local received-trigger counter. A missed pulse changes the subsequent
local count. Board periodic identifiers must not be inserted as oracle identifiers
into sensor observations.

Physics events belong to the board source only in this model. Their times/patterns
are inputs from a future trigger-response stage; a particle is not automatically a
physics trigger. A zero-physics run still contains periodic boundary records.

A simulation startup marker establishes an explicit reference boundary. It is an
assumption of this test profile, not proof that real hardware provides the same
startup anchor. N intervals require N+1 boundary markers in this representation.
A closing marker is not a readout-completion guarantee for a real data path.

## Rollover, reset, and entry boundaries

For an N-bit counter, represent the observable value as

```text
raw_counter = extended_counter modulo 2**N
```

Use exact integer/rational arithmetic for oscillator ticks. One useful counter
model within a reset epoch is

```text
raw(t) = [value_at_reset + oscillator_ticks(t)
          - oscillator_ticks(reset_time)] modulo 2**N
```

This expression preserves oscillator phase across a counter-only reset. A physical
oscillator reset, a window-counter reset, and readout-buffer loss are different
operations; they require separate confirmed or explicitly assumed behavior.

In the reference, `phase_ps > 0` advances oscillator edges. The oscillator is
`floor(effective_hz * (time_ps + phase_ps) / 10**12)`. Local SYNC phase is a
separate `sync_phase_ticks` parameter within one SYNC period. Sensor SYNC edges
are actual local-clock edges; a partial window can already be open at t=0.
The board's artificial startup periodic marker does not reset that window.

| Operation | True time | Oscillator | Selected counter |
|---|---|---|---|
| Natural rollover | Continues | Continues | Wraps modulo its width |
| Counter-only reset | Continues | Continues | Set to the configured value |
| Periodic trigger | Continues | Continues | Observed, not reset |
| Next ROOT entry | Continues | Continues | Continues |

Clock counters, window counters, periodic-trigger counts, and physics-trigger
counts have different increment rules and may have different widths/reset domains.
Do not infer all widths from `RawTrackerHit.timeStamp` or from the synthetic
sandbox's 16-bit window field.

Maintain unwrapped window identity internally when digitizing. Pixel integration
must distinguish source, pixel, extended window, and relevant reset state. Two
windows with the same wrapped number in different cycles must not merge.

## Truth boundary

Keep true time, true wrap counts, injected reset epochs, true phase/drift, and the
correct shared marker correspondence in validation data only. An unannounced
counter reset must not become a reset notification in the observation stream.
Run-control information can be used by DAQ only when that information is genuinely
available under the selected acquisition contract.

A finite counter does not uniquely determine an absolute time. Modular difference
is sufficient only under an independently justified bound on the elapsed ticks.
Long gaps, several wraps, or a possible reset may make the correspondence ambiguous.
The future DAQ adapter must expose that ambiguity.

## Composer ROOT proposal

These are proposed simulation collections, not raw fields:

| Collection | Proposed type and size |
|---|---|
| `SimTFId` | `podio::UserDataCollection<uint64_t>`, one value |
| `SimTFStartTimePs` | `podio::UserDataCollection<int64_t>`, one value |
| `SimTFDurationPs` | `podio::UserDataCollection<int64_t>`, one value |
| `<SimHitCollectionName>TruthTimePs` | `UserDataCollection<int64_t>`, one value per corresponding SimTrackerHit |

Use `[start, end)` intervals. Store SimTrackerHit.time in its ns unit relative to
the simulation TF start, while the parallel integer collection is the canonical
time for precision-sensitive processing. Check collection lengths and preserve
their shared ordering. Verify the input Geant4 time origin before adding particle
arrival time to avoid applying it twice. Converting an already-rounded float to
integer ps does not recover lost precision.

Use the same explicitly documented time origin for MCParticle creation times.
A proposed convention is TF-relative ns in MCParticle.time and a parallel integer
truth-creation-time collection. A particle created before the TF can have a
negative relative time. Preserve original provenance and object relations.

The inspected
[EDM4hep schema](https://github.com/key4hep/EDM4hep/blob/main/edm4hep.yaml)
uses float/ns for SimTrackerHit.time. Run-long absolute time in that field can lose
more precision than a local offset. Integer storage is also not a claim of 1 ps
detector resolution.

The inspected PODIO
[GenericParameters](https://github.com/AIDASoft/podio/blob/a752422e0368dd6dfac7b2531fb8edcb0eed94f8/include/podio/GenericParameters.h)
supports int, float, string, and double, while
[UserDataCollection](https://github.com/AIDASoft/podio/blob/a752422e0368dd6dfac7b2531fb8edcb0eed94f8/include/podio/UserDataCollection.h)
supports 64-bit integers. Do not assume `putParameter<int64_t>` is supported.
Validate collection I/O with the actual PODIO version in the beam-simulation
environment. These collections are a proposed contract, not a completed ROOT
writer in this directory.

The existing project FlatBuffers v1 prototype does not transport arbitrary new
collections or GenericParameters. Simulation metadata must not be silently pushed
through that schema, and truth collections must not become DAQ alignment inputs.

## EICrecon conversion

The EDM4eic
[RawTrackerHit field](https://github.com/eic/EDM4eic/blob/main/edm4eic.yaml)
is an int32 TDC value. The inspected
[SiliconTrackerDigi](https://github.com/eic/EICrecon/blob/07b08925d762bce8c5468861d1d8cbaff7f9d69b/src/algorithms/digi/SiliconTrackerDigi.cc)
quantizes to ps and
[TrackerHitReconstruction](https://github.com/eic/EICrecon/blob/07b08925d762bce8c5468861d1d8cbaff7f9d69b/src/algorithms/tracking/TrackerHitReconstruction.cc)
divides by 1000 to obtain ns. This is an algorithm convention, not a declaration
that the physical MOSAIX raw counter uses ps or has a 32-bit width.

After observed-data alignment, an adapter can create TF- or candidate-relative
ps values with a checked conversion to int32. Its positive range is
2,147,483,647 ps (about 2.147 ms). A nominal 1 ms interval fits, but padding,
adjacent-frame context, and a larger interval must be checked too. Overflow is an
error to handle, not a hardware rollover to reproduce in this EDM field.

When the detector observation is an integration window, retain that interval and
uncertainty. A representative timestamp must not imply an exact per-hit time.

## Implementation scope and validation

The reference Python model exercises clock arithmetic, finite counters, an assumed
periodic source, physics inputs, missing periodic observations, and counter-only
resets. Its synthetic JSONL is an inspection/contract format. It is neither a
hardware MXCR encoder nor a binary MSRAW-compatible source.

The configured timestamp width is `width_bits`. Independent widths are required
for `window_counter_bits` and `trigger_counter_bits` on sensors and
`periodic_counter_bits` and `physics_counter_bits` on the board. The example uses
32-bit timestamps and 16-bit event/window counters, all explicitly assumed. All
five kinds wrap independently; only timestamp counters support injected resets
in this first implementation. Transport `sequence` is a software record sequence.

`ClockReading.unwrapped_counter` and `true_wrap_count` are relative to the latest
timestamp-counter reset epoch. They are not run-global monotonic values. The
monotonic reference is the separate `truth_time_ps`.

### Reproduce the example

From the repository root:

```bash
python3 mosaixReplayer/timing_model.py \
  --config mosaixReplayer/configs/timing_assumed.json \
  --out-dir output/mosaix_timing

python3 -m unittest discover -s mosaixReplayer/tests -v
```

The output directory must be new. The example generates three nominal 1 ms
intervals with four board periodic markers and three supplied physics triggers.
It produces seven observation files: board 7 records, layer0 125 records, and
layer1 through layer5 124 records each. The differences reflect the independent
local SYNC phases, not missing-source behavior.

The `observed/` records contain only this reference model's source observations
and software sequences. `truth.jsonl` and `manifest.json` are validation data.
In particular, `manifest.truth_only_configuration` contains true phase/drift and
injected fault schedules and is not a DAQ input. A later DAQ adapter must receive
the declared acquisition configuration (such as nominal units and counter widths)
through a separate contract that excludes those truth-only fields.

At tied timestamps, reset is applied before sampling, then board periodic,
sensor periodic, sensor SYNC, and physics events are ordered. Physics inputs lie
in `[0, final_boundary)`. Records are never sorted by their wrapped counter value.
The final boundary stops this reference schedule; readout drain and the final
partial window's completion are not modeled or guaranteed by that marker.

ROOT composition/digitization, hardware byte encoding, measured hardware capture
latency, jitter, busy behavior, network replay, and a finite-counter DAQ decoder
require the following integration stages. Unknown hardware details do not block
the assumed timing model; they block claims of hardware-format compatibility.

Validate rollover near the maximum value, explicit reset at a non-rollover point,
independent drift, missing pulses, empty physics input, tied boundaries, nonzero
initial counters, and equivalent results across ROOT processing partitions.
Observed records must not contain true times, true reset epochs, or oracle common
IDs for sensor triggers.

The initial reference passes 21 standard-library unit tests covering these
arithmetic, configuration, observation-separation, and file-output contracts.
Partition testing samples the same clock across separate batches; it is not a
ROOT I/O or digitization equivalence test.

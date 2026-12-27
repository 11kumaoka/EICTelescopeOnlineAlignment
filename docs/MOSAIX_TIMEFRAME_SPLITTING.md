# MOSAIX Timeframe Splitting

## Scope and style

The time-clustering branch starts from DecKekBT `c82e04a`. The default
`time` mode builds children before spatial seeding. Select `track` to
reproduce the earlier one-child-per-candidate comparison.

The directory `localDetEICrecon/experimental/telescope/splitting/` follows
the user's EICrecon `src/global/splitting/` style (local
`timeframe_splitting_dev`, inspected commit `950408c84`):

- `splitting.cc`: plugin registration and level wiring, as in EICrecon.
- `TimeframeSplitter.h/.cc`: `ConfigT`, `ParameterRef`, named
  `*_inCol`/`*_outCol`, `child_idx`, `m_NewEventCount`,
  `m_physicsEventMap`, `SetParentLevel(Timeslice)`,
  `SetChildLevel(PhysicsEvent)`, and JEventUnfolder return values.
- `TrackCandidateFinder.h/.cc`: dependency-free algorithm, tested separately.
- `tools/MosaixChildAudit.cc`: optional child-stream validation sink.

## Data flow

```text
Timeslice parent (TelescopeStreaming)
  MosaixRawHits: RawTrackerHit
  MosaixTimeframeInfo: per raw hit layer, exact window interval in board clock,
                       packet sequence, closed/late flags, TF identity
  EventHeader: actual run number, TF index, TF start timestamp
      |
  TrackerHitReconstruction (parent Timeslice factory, DD4hep geometry)
      |
  MosaixRecHits: edm4eic::TrackerHit (global x,y,z in mm; cell ID retained)
      |
  TimeframeSplitter: TrackCandidateFinder -> PhysicsEventMap
      |
  0..N PhysicsEvent children, one per time region (or per legacy candidate)
      EventHeader: actual run, process-local serial event number
      MosaixRawHits and MosaixRecHits: cloned independently into each child;
        RecHit raw association points to the child's RawTrackerHit
      PODIO Frame parameter MosaixPhysicsEvent (JSON):
        tfID, eventID (child ordinal), physicsEventNumber, original TF bounds,
        exact per-selected-hit window bounds and original parent hit indices,
        time peak and recovery flag, or legacy path identities and residual
      |
  Optional MosaixSeeds -> ACTS CKF -> resolved ACTS tracks
  Optional alignment snapshot inherited from the Timeslice
```

Empty/no-candidate parents yield no child. The parent's TF identity is
never replaced by a guessed event time. The child's `EventHeader` timestamp
retains the TF start; the candidate has interval metadata, not a precise
particle time. The child RecHit time is the start of the observed integration window in ns.
The board-time path uses the TF start as origin. Direct MXCR uses the nominal
window coordinate relative to the first shared Trigger ID, with the original
Trigger ID pair and exact rational start and duration preserved in the child.
The MXTF conversion supplies a third explicit `tf_relative_window` time
basis: its nominal start is the synchronized TF-relative window multiplied by
the configured integration width. Child metadata does not claim an absolute
window, board time, packet sequence or Trigger ID for this basis. Use the
`mosaix-mxtf-ack:` source for these Timeslices.
`MosaixMxtfUnfolderTest` feeds converted MXTF and synthetic RecHits to the
actual JANA splitter, including an empty TF and relative windows 1 and 2,
and verifies the child associations, times and missing absolute provenance.
The child RecHit timeError is the window width. Exact start and
end are preserved in metadata. No external trigger information is fabricated.

Standard TrackerHitReconstruction uses the raw hit CellID and DD4hep to
produce global position (three coordinates, not a scalar distance), local
surface covariance, timestamp/1000 in ns, configured timing resolution,
and collected-energy field from raw charge; no charge is invented by this
splitter. For MOSAIX the dedicated parent metadata is authoritative for
window timing even when the raw int32 ps timestamp cannot represent it.
The parent's standard RecHit factory initially has a nominal 50,000 ns
timeResolution, but the algorithm uses the exact window length and the
child RecHit uses its own window width.

The beam axis in the development geometry is global X (six layer positions
250,300,...,500 mm), so spatial residual is transverse in Y/Z. Pixel CellIDs
are not used as an identifier across windows; the parent collection index
and the raw relation distinguish repeated pixels.

## Optional MOSAIX pixel clustering

Pass `-PMosaixSplitting:MosaixHitReconstruction:enableClustering=1` to
EICrecon. The default value 0 dispatches directly to the installed SVT
`TrackerHitReconstruction::process`. Both paths work with
`-PMosaixSplitting:reconstructOnly=1` or with the Unfolder enabled.

The existing Timeslice factory in `splitting.cc` follows the SVT
`TrackerHitReconstruction_factory.h` lifecycle. Its local config extends
`TrackerHitReconstructionConfig`. The upstream process method is final.
`MosaixHitReconstruction.h/.cc` overload it with the TF metadata and
membership table, reusing the installed pixel conversion internally.
Only the resulting RecHits are published. No additional factory runs.

Within one TF the algorithm keys pixels by layer, tile and exact readout
window. It uses nominal window numbers and rational start/duration for
direct MXCR and MXTF, and the original rational tick bounds for board
data. Late and ordinary data remain separate to preserve exclusion policy.
A packet sequence or a clipped RawHit timestamp cannot identify a window.
Following LGADHitClustering, union-find connects neighbors transitively.
Eight-connected pixels include corner contacts. Repeated samples of a
pixel retain all indices and contribute one center to the unweighted
mean. DD4hep supplies double-precision global centers. MosaixClusterLinks
stores the nominal centroid in mm for each RecHit. For a corrected surface
the parent factory maps that centroid through the inverse nominal and
forward aligned ACTS transforms before converting to EDM float precision.
The representative pixel selects the surface only. Child audits use the
parent inputs captured during Unfold to avoid concurrent lazy lookups
on a parent shared by multiple PhysicsEvents.

See [integrated beamtest checks](MOSAIX_BEAMTEST_ALIGNMENT.md) for
the static/dynamic comparison and per-version dashboard validation.

The first input in each component supplies the CellID, standard RawHit
relation, time, energy field and single-pixel covariance. Charge has no
role in membership or position. The energy field is not a cluster charge
estimate. Cluster-size dependent resolution requires separate calibration.
The representative CellID identifies a real pixel and its surface. Use
the RecHit position for the centroid.

The parent JANA object `MosaixClusterLinks` with tag `MosaixClusterLinks`
maps each RecHit index to a vector of parent RawHit indices in input
order. This table is transient. In each child's PODIO `MosaixPhysicsEvent`,
`hits[i].parentRawHitIndices` identifies all constituents and
`hits[i].firstChildRawHitIndex` starts the corresponding contiguous range
of cloned child RawHits of the same length. The singular indices and
relations still point to the first member. Hit monitoring counts
reconstructed clusters and checks raw data quality on the original inputs.

Run the integration test after building the MOSAIX plugins, both audit
plugins, monitoring and both senders. Set `provider` to the aligned ACTS
library path inside the container as for the tracking regression.
Append `--measured path/to/frames.jsonl` to verify the four-layer Step 3
sample against an independent flood fill and the Python pixel geometry.

```sh
r=$(mktemp -d result/clustering.XXXXXX)
bash environment/run.sh python3 -Bu -m validation.check_mosaix_clustering \
  --build build/mosaix_step62 --aligned-provider "$provider" --output "$r/check"
```

## Time clustering (default)

The local plugin wires the same Timeslice inputs and PhysicsEvent outputs
as before. As in EICrecon `src/global/splitting/TimeframeSplitter.cc`,
`Unfold` builds the event map at `child_idx == 0`. The existing
`TrackCandidateFinder` implements event identification. No additional
JANA factory or persistent collection is required.

1. Use the selected parent RecHits and their original window starts in ns.
   Selection, pixel masking, optional clustering, late/open-window flags and
   tracking layer selection precede the time search. Repeated pixels and
   clustered members cannot inflate the distinct layer count.
2. Sort by time and parent RecHit index. For each distinct hit time, count
   layers in the inclusive interval ±`search_time_ns`. Two moving boundaries
   avoid copying the full hit list for every candidate.
3. Accept five or more layers by time alone. For four layers, try lines in
   global X–Z through pairs of hits on the outermost occupied layers. At
   least one hit on **each** intermediate layer must be within the configured
   Z residual of the same line. There is no Y or slope cut for recovery.
   The default recovery floor excludes three layers and below.
4. Prefer peaks meeting the timing threshold at the central timestamp,
   then more layers in the interval, more central layers, more central hits,
   more hits in the interval, and finally earlier times. Accepted peaks
   claim every remaining RecHit in their fixed window. Suppress anchors
   already claimed and recheck layer support and recovery on unused hits.
   This avoids transitive window growth and duplicate parent RecHits.
5. Emit children in peak-time order. A child keeps every selected RecHit
   and its complete RawHit membership in parent collection order. Frame
   metadata adds `eventIdentification`, `peakTimeNs`, `searchTimeNs` and
   `recoveredZ` in place of the legacy directional path fields.
6. If requested, `MosaixSeed_factory` searches this child's spatial paths
   using the existing forward/backward finder without another timing gate.
   Unique paths yield seeds. A child can have zero, one or several resolved
   tracks. No association is made between separate parent TFs.

### Legacy track identification (`event_identification=track`)

1. Each hit in each of the six layers can start a forward or backward
   search, including starts in later layers if earlier hits are missing.
2. Search only the anchor hit's time neighborhood: start-time difference <=
   `search_window_range` times the larger of the two measured window
   lengths. No sliding time anchor. For same-phase equal-width windows this
   is the current and neighboring windows. Layer phases may differ; this is
   a coarse time compatibility rule, not exact coincidence.
3. Take the nearest candidate in the next eligible layer; allow a missing
   layer. First step uses transverse distance with an initial slope gate;
   later steps use transverse residual to line extrapolation from first
   and most recent accepted hits. Reject candidates outside the gate.
4. Retain paths with >= 3 distinct layers. Match directions with >= 3
   identical **parent RecHit indices in distinct layers**.
5. Union the hit indices from both directions; do not discard alternatives
   in the same layer. Common core spatial residual and time neighborhood
   must pass. Score by number of common hits, number of covered layers,
   total directional span, straight-line core residual; deterministic ties.
6. Suppress pairs with reused directional paths, a hit set contained in a
   selected candidate, or >=3 identical common core hits in distinct layers. Allow shared 1–2 hits across otherwise
   ambiguous candidates; do not interpret this as proof of particle identity.
7. Emit one PhysicsEvent per candidate. Parent raw-hit indices and
   per-hit interval provenance remain accessible.

This is preliminary greedy event identification, not full pattern
recognition. Nearby/crossing tracks, pixel clusters, noise, inter-TF
boundary events and high occupancy need quantitative validation. Pixel
clustering is optional and disabled by default. Timing resolution is not hardcoded to 50 us:
the measured window interval (e.g., 25 or 50 us) is used. By default late hits and incomplete board-time windows are excluded. Closed
windows from a partial TF and direct MXCR hits with a valid nominal window
remain usable. Direct MXCR keeps the original unconfirmed completion flag. If incomplete windows are explicitly enabled, open
intervals with unknown end use the configured fallback and retain null
end in provenance.

### Runtime parameters (prefix `MosaixTimeframeSplitter:`)

| Parameter | Default | Unit/meaning |
|---|---:|---|
| event_identification | time | time or track |
| search_time_ns | 50000 | inclusive half-width in ns, use 55000 for ±55 µs |
| min_coincident_layers | 5 | distinct layers for timing-only acceptance |
| recovery_min_layers | 4 | minimum for Z recovery, 3 through min_coincident_layers |
| recovery_max_residual_z_mm | 1.0 | largest allowed absolute Z residual on each intermediate layer |
| min_track_hits | 3 | distinct layers for seed paths or legacy candidates, minimum floor 3 |
| min_common_hits | 3 | exact matched hits in distinct layers, minimum floor 3 |
| search_window_range | 1 | legacy mode only, forward/backward neighbor count |
| timeResolution_MOSAIX | 50000 | ns, fallback only when an open window is explicitly accepted |
| max_initial_slope | 0.10 | transverse mm / beam-axis mm (provisional) |
| max_residual | 1.0 | transverse mm (provisional) |
| include_late_hits | false | no post-publication data by default |
| include_incomplete_windows | false | no incomplete windows by default |

The spatial defaults are engineering choices pending simulation efficiency,
purity, noise and alignment studies, not measured sensor resolutions.

## Validation

`validation/check_mosaix_clustering.py` compares both modes on identical MXTF
parents through ACTS and PODIO. The simultaneous two-track fixture produces
one child with two resolved tracks in time mode and two children in track
mode. It also covers separated peaks, four-layer recovery, three layers,
and a five-layer coincidence without a track. Historical candidate counts
in the examples below refer to track mode.

The standalone component builds with a C++20 compiler, no JANA, PODIO,
DD4hep or ZeroMQ. From repository root:

```bash
cmake -S localDetEICrecon/experimental/telescope/splitting -B build/mosaix-splitting-unit
cmake --build build/mosaix-splitting-unit
ctest --test-dir build/mosaix-splitting-unit --output-on-failure
```

Or without CMake:

```bash
c++ -std=c++20 -O2 -Wall -Wextra -Werror \
  localDetEICrecon/experimental/telescope/splitting/TrackCandidateFinder.cc \
  localDetEICrecon/experimental/telescope/splitting/TrackCandidateFinderTest.cc \
  -o /tmp/mosaix_candidate_test
/tmp/mosaix_candidate_test
```

10 checks were run successfully in the host C++ compiler: inclined six-layer
track, exactly 3 distinct layers with gaps, multiple pixels in only 2
layers rejected, two spatially separate tracks, deterministic ordering,
time-separated tracks, neighboring windows, 25 us actual window width,
no chaining through time, alternate-layer hit retention, plus empty and
malformed input checks.

### Fixed EIC container integration

The plugin is opt-in at build time (default OFF). The pinned image uses
JANA 2026.2.0 and EICrecon `195966d4`. The MOSAIX factory explicitly
registers at Timeslice level and serializes the DD4hep position conversion
across parent factories. The child event processors can run in parallel.

```bash
bash environment/run.sh bash -ec '
cmake -S localDetEICrecon/experimental/telescope -B build/mosaix-splitting \
  -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON \
  -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON
cmake --build build/mosaix-splitting -j4 --target TelescopeStreaming \
  MosaixTimeframeSender MosaixParentAudit MosaixSplitting MosaixChildAudit \
  MosaixTracking MosaixTrackCandidateFinderTest MosaixAlignmentSelectionTest
ctest --test-dir build/mosaix-splitting -R "Mosaix(TrackCandidateFinder|AlignmentSelection)Test" --output-on-failure
'
```

Run the deterministic six-file fixture in the same fixed environment:

```bash
r=$(mktemp -d result/mosaix-splitting.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --build build/mosaix-splitting --output "$r/check"
```

The fixture runs the direct MXCR Replayer, TF Builder and acknowledged
ETFB sender. It audits parents
in a dedicated EICrecon pass, then audits the child flow at one and four
threads. On the pinned JANA version the standalone parent audit is kept out
of the folding topology. The child checks cover zero children from an empty
TF, one from a single track, two from a two-track TF, a three-layer track
and both alternatives in one layer. The checks also cover header IDs,
child RawHit relations, parent raw indices, global coordinates and exact
window metadata. The stable identity is `(run, tfID, eventID)`.
`physicsEventNumber` is unique within the process and follows JANA's parent
dispatch order.

The standalone C++ test, 84 MOSAIX Replayer tests, 27 Timeframe tests and
the existing sidecar replay to JANA Timeslice passed in the pinned runtime.
Track candidates require at least three layers. The existing ACTS CKF
minimum of four measurements is an independent track acceptance cut.

### MOSAIX Track Seeding

Enable the optional child factory with `-Pmosaix_seed_tracks=1`.
It emits `MosaixSeeds` and `MosaixSeedParameters`. Each distinct directional
path produces a straight-line fit in global coordinates with one hit per
layer. If both directions select the same hits they share one seed. If they
choose different hits in a layer each path has its own seed and the child
keeps both hits. The position starts 1 mm upstream of the first contributing
plane. The signed beam momentum parameter is a prior, default −1 GeV⁻¹,
and can be set with `MosaixSplitting:MosaixSeeds:beamQOverP`.

The fixed EIC fixture at one and four threads produced six seeds for five
PhysicsEvents. This includes a three-layer seed and two seeds for the child
with alternative hits. The audit checked child RecHit indices, one hit per
layer, and seed-to-parameter PODIO relations.

### ACTS Tracking

Build `MosaixTracking` and include it after `MosaixSplitting` in the plugin
list. Load the fixed EIC services `log,dd4hep,evaluator,acts,algorithms_init,beam`,
use the MOSAIX compact with ACTS metadata, and enable `mosaix_seed_tracks`.
The plugin uses the telescope measurement and CKF factories with distinct
`MosaixMeasurements`, `MosaixActsStates` and `MosaixActsTracks` names.
The command above accepts `--acts` to exercise this path with an empty
material map and the development geometry.

The fixture produced five accepted CKF tracks before ambiguity resolution
at both thread counts. All five had six measurements. The three-layer
child still had a seed but yielded zero tracks under the CKF minimum of
four measurements. The child containing two directional alternatives
yielded two accepted tracks before ambiguity resolution.

### Ambiguity resolution

`MosaixTracking` passes the CKF results through EICrecon's ACTS ambiguity
solver, with a maximum of two shared measurements and the same minimum of
four measurements. The resolved collections are `MosaixResolvedActsStates`
and `MosaixResolvedActsTracks`. Raw CKF results and child candidate hits
remain available. The fixed fixture resolved five CKF tracks to four at
both thread counts. For the child with two fits, the lower-χ² fit survived.
The solver operates within a child; overlaps across PhysicsEvents and
across TF boundaries still require a study.

### Six-plane alignment selection

The PhysicsEvent factory `MosaixAlignmentTrackSelection` consumes
`MosaixResolvedActsTracks`, `MosaixResolvedActsStates` and `MosaixMeasurements`.
It checks the smoothed measurement states and their source links, then reads
the layer from each linked TrackerHit using the DD4hep `MosaixHits` decoder.
It requires one measurement per layer 0–5 and no outliers. There is no refit
or χ² cut. Each accepted track and its states are copied to
`MosaixAlignmentActsTracks` and `MosaixAlignmentActsStates`. SourceLink indices
still refer to the original PhysicsEvent's `MosaixMeasurements`. A downstream
consumer must use that event's `TelescopeAlignment` context when enabled.

JANA runs the factory when a consumer requests an output. The optional
`mosaix_tracking_audit:output` processor requests the selection and records
`alignmentTracks` and `alignmentDecisions`. The latter mirrors
`MosaixAlignmentDecisions` in resolved input order. Each track gets one
decision, with rejection priority `outlier`, `invalidState`, `measurementCount`,
then `duplicateLayer`. An empty resolved container yields empty outputs.

For a 1 and 4 worker regression, save the original `MosaixTracking.so` in
`result/original/` before rebuilding the plugin. Use the splitting build
above and the [MOSAIX digitization build](../geometry/mosaix/README.md).
Run inside the pinned container from `/work` with fresh output directories.

```bash
python3 -B -m simulation.mosaix_geant4 --events 4 --output-dir result/sim
python3 -B -m simulation.mosaix_digitization --geometry result/sim/geometry.xml \
  --input result/sim/tile0/events.edm4hep.root --build build/mosaix_digitization \
  --output-dir result/digi
python3 -B -m validation.check_mosaix_alignment_selection \
  --build build/mosaix-splitting --baseline result/original \
  --digitization result/digi/digitization_qa.json --output result/comparison
```

The test replays digitized pixel addresses with deterministic MXCR timing.
It also repeats the first shot with layer 5 removed. It compares the ordinary
CKF and resolved track audits against the original plugin and checks the
selected tracks, including state residuals and hit indices.

For a separate multi-track check, use the deterministic six-file fixture
with the EICrecon argument
`-PMosaixTracking:MosaixAmbiguitySolver:maximumSharedHits=7`.
This test override keeps both fits of TF 4 in the same PhysicsEvent.
Both should be copied in order. TF 3 should have empty outputs. The
standard shared-hit limit remains two.

### Online Alignment input

Use the patched ACTS geometry provider from the
[Online Alignment build instructions](ONLINE_ALIGNMENT_CHECKPOINT.md#実-eicrecon-への接続).
Enable `MosaixSplitting:eventAlignment` and configure the source with an
ordered correction plan or an alignment mailbox. A mailbox run also uses
`MosaixSplitting:alignmentConfig` for the configuration digest. The
receiver checks the run and configuration identity before accepting a
candidate. Each TF gets its snapshot in input sequence order. RecHit
reconstruction uses that snapshot before candidate finding. Every child
inherits the same snapshot for measurement conversion and CKF and records
the input sequence and alignment version.

Use a new output directory for either fixed-runtime check:

```bash
r=$(mktemp -d result/mosaix-alignment.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --acts --aligned-provider "$provider" --output "$r/ordered"
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --acts --aligned-provider "$provider" --mailbox --output "$r/mailbox"
```

The ordered test changes one tile by +0.005 mm in global Y from TF 2.
The mailbox test publishes a fixture candidate before the first DATA. The
checks compare the corrected RecHit positions, child metadata, active
receipt and ACTS context at one and four threads. The mailbox test uses an
externally supplied correction. A MOSAIX Mille/Pede profile, derivative
closure and automated candidate validation still need their own detector
validation.

### Simulation identification evaluation

The evaluation replays mixed MXCR and observes the unfolded PhysicsEvents.
After replay, it joins each child's absolute Window number and CellID to
the response ROOT contributions. It checks the ROOT, timing and profile
hashes against the mixed-export manifest. Truth is used only by the evaluator.

A primary is eligible when it contributes to at least three distinct
published layers in the same TF. A child matches a unique primary when
that primary has the most supporting layers and contributes to at least
three. Efficiency is the fraction of eligible primaries found; event
purity is the fraction of children with a unique match. Duplicate rate is
the number of excess matches to the same primary divided by the number
of matched children. The report also includes mean hit purity and
published versus emitted pixel counts.

```bash
bash environment/run.sh python3 -B -m validation.evaluate_mosaix_identification \
  --response "$response_root" --timing "$timing_json" \
  --profile mosaixReplayer/configs/mxcr_mixed_simulation.json \
  --export "$mixed_export" --compact "$mosaix_compact" \
  --threads 4 --output "$new_output"
```

| Geant4 / Readout fixture | Published TFs | Identified / eligible | Event purity | Duplicate rate | TF/s | PhysicsEvents/s |
|---|---:|---:|---:|---:|---:|---:|
| Saved sparse mixed export | 1,999 | 5 / 5 (100%) | 100% | 0% | 1,399 | 3.5 |
| 16 injected particles per 600 µs TF | 59 | 372 / 411 (90.5%) | 100% | 0% | 101 | 638 |
| 48 injected particles per 600 µs TF | 59 | 1,145 / 1,235 (92.7%) | 99.8% | 0% | 143 | 2,774 |

The occupancy tests recompose the same 32 Geant4 transport events with
the fixed-multiplicity arrival model, seed 12345 and entry reuse enabled.
Each has 60 simulated intervals and 59 pairs of transmitted Trigger IDs.
The rate covers paced MXCR reception through EICrecon exit, including
the audit, and measures the unfolding path. The samples establish an
initial baseline for this geometry and replay profile. The dense sample
has two children without a unique primary match.

## Direct MXTF versus ETFB through ACTS (Step 6-6a)

Use the fixed EIC runtime and the aligned provider described above. The telescope
build must include streaming serialization, ZeroMQ transport and EventSource,
and MOSAIX splitting. Rebuild the audit plugins and run from the repository root
with `provider` set to the patched library inside this checkout.

```bash
d=build/mosaix_step62
bash environment/run.sh cmake --build "$d" -j 3 --target TelescopeStreaming \
  MosaixTimeframeSender MosaixMxtfSender MosaixParentAudit MosaixSplitting \
  MosaixChildAudit MosaixTracking
r=$(mktemp -d result/mxtf66a.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --build "$d" --acts --aligned-provider "$provider" --compare-mxtf --output "$r/compare"
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --build "$d" --acts --aligned-provider "$provider" --compare-mxtf \
  --adjacent-windows --output "$r/adjacent"
```

Each command creates a single six-layer export and replays the same files
through both senders. The ETFB results are at the output root and MXTF results
under `mxtf/`. The MXTF receiver binds to `tcp://127.0.0.1:5569` by default.
The separate parent audit checks five Timeslices, including empty TF 0.
The full jobs at one and four threads each check child RawHit values and
RecHit positions against their live parents, and compare the actual parent
alignment snapshot with the context used in tracking. The fixed correction
takes effect at TF 2. The empty parent produces no children.

The original fixture has hits at TF window 2. The adjacent variant places
odd layers at 3 while keeping the search range unchanged. Each TF spans
12 windows of 50 µs. For this fixture, ETFB nominal hit times are measured
from the first synchronized trigger, and MXTF times from the current TF
origin. Validate the original windows, rational durations, RecHit timestamps
and provenance before subtracting 12 × TF ID windows from the ETFB times for
comparison. This offset is specific to the fixture. No offset is applied
to ACTS parameters. Child identity uses TF ID and child ordinal within run 42.
Global JANA numbering is checked for uniqueness and continuity per process.

In each `threads-1/` and `threads-4/` directory, `children.jsonl` records hit
ownership, times and directional seed paths. In `tracks.jsonl`, both the CKF
and ambiguity-resolved tracks include the six ACTS bound parameters at the
seed reference surface in order (loc0, loc1, phi, theta, q/p, time), chi²,
seed index and measurement states. Each state records the measurement index,
surface ID and local residual in mm, computed as the calibrated measurement
minus the projected smoothed state. These are biased residuals because the
fit includes the measurement. The comparison uses exact equality of the
decoded numeric results. It checks reproducibility on the fixture and does
not establish physical resolution or alignment accuracy.

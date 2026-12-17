# MOSAIX Hit Monitoring

`MosaixMonitoring` is an opt-in EICrecon plugin. It observes the parent JANA
Timeslice, including empty parents and parents that produce zero PhysicsEvents.
Load `MosaixSplitting` to provide the existing parent `MosaixRecHits` factory.
The monitor reads the run number and TF ID from EventHeader and verifies them
against the event and `MosaixTimeframeInfo`. It reads the parent alignment
assignment when present and uses the supplied RecHit positions. In the pinned
JANA release the monitor routes released parents from Fold into the same
Timeslice processor queue as zero-child parents.

The six-plane Geometry uses global +X as the beam direction. Monitoring
coordinates are (global Y, global Z, global X) in mm. Default transverse bounds
are −30 to +30 mm on each axis with 240 bins. The nominal tiled active area
fits inside those bounds, with room for placement shifts. Configure
`xBins`, `xMin`, `xMax`, `yBins`, `yMin`, `yMax` and `referenceLayer` with
the `MosaixMonitoring:` prefix.

## Histograms and timing

- `hit_xy_l0` through `hit_xy_l5` include all reconstructed parent hits.
- `corr_x_ref0_l1` and its counterparts contain one entry per pair whose
  half-open windows overlap within the same parent. The horizontal coordinate
  is from the reference layer. All such pairs contribute regardless of spatial
  separation. Both an X–X and a Y–Y histogram are created for each of the
  five other layers.
- Timing comes from the metadata entry indexed by the RecHit's RawHit
  relation, including the collection ID. Distinct RawHits sharing a CellID
  retain their own windows. Nominal windows use their rational start and
  duration. Board-time windows use their two rational endpoints in the common
  board clock. Late hits, unresolved times and incomplete board windows are
  counted and excluded from correlations.
- `timeframes` counts all parents, empty parents, incomplete parents and
  parents with unknown coverage. `layer_quality` distinguishes no raw hits
  from reported layer coverage issues, and counts late, incomplete-window
  and unknown-time hits. Categories can overlap.

ROOT histograms are detached from ROOT directories and filled under a
processor mutex. On normal shutdown they are written to a new
`monitoring.root` or the path supplied by `MosaixMonitoring:output`.

## Fixed Docker build and replay

Run from the repository root in a fresh results directory.

```sh
d=result/mosaix-monitoring
mkdir -p "$d"
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B "$d/build" \
  -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON \
  -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
bash environment/run.sh cmake --build "$d/build" -j4
bash environment/run.sh ctest --test-dir "$d/build" --output-on-failure
bash environment/run.sh python3 -B -m validation.check_mosaix_monitoring \
  --build "$d/build" --output "$d/check"
bash environment/run.sh python3 -B -m validation.check_mosaix_children \
  --build "$d/build" --acts --output "$d/reconstruction-check"
```

For an existing ETFB receiver command, append `MosaixMonitoring` to the
EICrecon plugin list and add `-PMosaixMonitoring:output=<new-file.root>`.
For example, the following receiver expects the existing TF sender to
connect to port 5569 from the same Docker network namespace. The replay
check above launches both processes in the same container.

```sh
bash environment/run.sh bash -ec '
export JANA_PLUGIN_PATH="$PWD/result/mosaix-monitoring/build:${JANA_PLUGIN_PATH:-}"
export LD_LIBRARY_PATH="$PWD/result/mosaix-monitoring/build:${LD_LIBRARY_PATH:-}"
eicrecon -Pplugins_to_ignore=default \
  -Pplugins=log,dd4hep,evaluator,acts,algorithms_init,beam,TelescopeStreaming,MosaixSplitting,MosaixMonitoring \
  -Pdd4hep:xml_files=result/mosaix-monitoring/check/shifted.xml -Pacts:MaterialMap= -Pnthreads=4 \
  -PMosaixMonitoring:output=result/mosaix-monitoring/monitoring.root \
  mosaix-tf-ack:tcp://127.0.0.1:5569
'
```

## Step 1.5 integration regression

Use the build above and set `provider` to the patched `libalgorithms_tracking.so`
described in [Online Alignment input](MOSAIX_TIMEFRAME_SPLITTING.md#online-alignment-input).
Use a new output directory on each invocation.

```sh
bash environment/run.sh python3 -Bu -m validation.check_mosaix_monitoring_tracking \
  --build "$d/build" --aligned-provider "$provider" --output "$d/integration"
```

The check runs both inputs with monitoring off and on at 1 and 4 workers.
All eight runs use one compact XML and the same reconstruction settings.
Run 42 uses alignment version 0 for TFs 0 and 1, then version 1 with a
+0.005 mm global Y correction to layer 4 tile 0 from TF 2 through 4.

| Input | Children per TF, IDs 0–4 | Seeds | CKF tracks | Resolved tracks |
| --- | --- | ---: | ---: | ---: |
| Six MXCR streams via ETFB | 0, 1, 2, 1, 1 | 6 | 5 | 4 |
| MXTF over acknowledged TCP | 0, 0, 0, 0, 1 | 1 | 1 | 1 |

The MXTF sender's `--tracking` mode preserves the four parent-test TFs
(10 hits, including adjacent windows, repeated cells and an empty TF).
It appends a six-layer straight track in one common window. Each X and Y
correlation histogram must contain exactly one pair. Both inputs require
identical ROOT bin contents for 1 and 4 workers.

The stable event key is `(tfID, eventID)`. JANA assigns `physicsEventNumber`
in unfold order. With four workers the order of ready parents can vary,
including between runs of the same configuration. The check prints this
mapping and requires a complete, unique range starting at zero. It compares
all remaining child and tracking records exactly, including seed paths,
parent hit relations, alignment, chi2, ACTS stored NDF and reference-surface
position (mm) and momentum (GeV). For both CKF and resolved tracks,
`hitIndices` follows measurement states in reverse traversal order through
their ACTS source links and Measurement2D relations to child RecHits.
Indexing the child's `hits` and `recHits` arrays gives the parent indices
and CellIDs even when multiple hits share a cell.

### Parent and child routing

With monitoring off, Unfold returns a zero-child parent directly to the
Timeslice pool. PhysicsEventMap2 processes children, including seeding
and tracking. Fold recycles each child and returns the parent to its pool
when the last child releases it.

With monitoring on, TimesliceMap2 must receive every parent once. In the
pinned JANA topology the default Fold wiring connects CHILD_OUT to the
TimesliceMap2 queue and PARENT_OUT to the parent pool. That would send
a recycled child to a parent processor and skip the released parent.
`routeParentTimeslices()` recognizes this wiring, returns CHILD_OUT to
the PhysicsEvent pool and directs PARENT_OUT to the same TimesliceMap2
queue used by Unfold for zero-child parents. PhysicsEventMap2 is unchanged.

Inspect the arrow table in each `eicrecon.log`. The optional
`MosaixTimeframeSplitter:parent_audit` records the first unfold call per
parent in `parents.jsonl`, including parents with no children. This avoids
adding a Timeslice processor to the off case. The on case independently
records run, TF and version in `monitored.txt` via `MosaixMonitoring:audit`.
The check requires exact parent and child lists, source EOS and successful
process exits within the replay timeouts.

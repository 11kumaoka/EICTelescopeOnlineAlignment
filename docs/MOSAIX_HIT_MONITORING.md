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

## Step 2a live ROOT snapshots

Load `MosaixMonitoring` as above. Add these arguments before the input URI
to enable snapshots. The same parameters work with ETFB and MXTF.

```sh
-PMosaixMonitoring:snapshotEnabled=1 \
-PMosaixMonitoring:snapshotIntervalSeconds=2 \
-PMosaixMonitoring:snapshotDirectory=monitoring \
-PMosaixMonitoring:snapshotRetentionSeconds=60
```

| MosaixMonitoring parameter | Default | Meaning |
| --- | --- | --- |
| `snapshotEnabled` | false | Start one dedicated writer per processor |
| `snapshotIntervalSeconds` | 2 | Wait between writes, from 0.001 to 86400 seconds |
| `snapshotDirectory` | `monitoring` | Directory for one active writer, relative to EICrecon's working directory or absolute |
| `snapshotRetentionSeconds` | 60 | Positive grace period after a snapshot is superseded |

Use a directory on a filesystem supporting hard links and atomic rename.
The writer clones the 18 detached histograms and copies counters under the
fill mutex at a TF boundary. Serialization, close, publication and cleanup
run outside that mutex. There is no request queue. A slow write delays the
next capture. Unchanged counts skip publication. At EOS the processor wakes
the writer, flushes any remaining changes and joins it before writing the
usual histogram-only `monitoring.root` at `MosaixMonitoring:output`.
A run with no processed TFs writes only the final histogram file.

### Reading a snapshot

Read `latest.json` and open its `file` relative to the snapshot directory.
The example runs inside the EIC environment while the receiver is running
or after it exits.

```sh
bash environment/run.sh python3 -c '
import json, pathlib, ROOT
directory = pathlib.Path("monitoring")
info = json.loads((directory / "latest.json").read_text())
with ROOT.TFile.Open(str(directory / info["file"])) as source:
    print(info["snapshot_id"], info["timeframes"], source.Get("hit_xy_l0").GetEntries())
'
```

Each `snapshot_000001.root`-style file also carries the same JSON as a
`TObjString` named `snapshot_metadata`. It records the numeric `snapshot_id`,
filename, capture time `captured_unix_ms` (UTC Unix milliseconds), source
`run_id`, TF counts by EventHeader run number in `run_numbers`, total
`timeframes`, `reference_layer`, TF counts by alignment version in
`alignment_versions` and ROOT GetEntries values in `entries`. The key
`"unassigned"` distinguishes a missing alignment from `"0"`. The run ID
comes from `telescope_zmq_source:run_id`. With no configured ID the writer
uses the single run number as a string, or an empty string for mixed runs.
The histogram named `timeframes` also counts quality categories, so use its
first bin or the JSON total for the number of processed parents.

The writer checks ROOT writes and close before linking the temporary file
to a new immutable name. It then atomically renames a closed temporary JSON
file over `latest.json`. A failed write leaves the previous index in place,
logs an error and allows the next capture to retry. IDs can have gaps.
The writer resumes above the highest existing snapshot ID. It only removes
its own superseded files at periodic wakeups or shutdown after the grace
period. Files still within that period at shutdown stay on disk. If a reader
delays opening a file past the grace period, reread the index and retry.
Use a separate directory per run to avoid seeing a previous run's index
before the first capture.

### Validation

Use the fixed build and aligned provider described above. Choose a fresh
output path. Omit `--benchmark 5000` to skip the optional timing runs.

```sh
bash environment/run.sh python3 -Bu -m validation.check_mosaix_snapshots \
  --build "$d/build" --aligned-provider "$provider" \
  --output "$d/snapshot-check" --benchmark 5000
```

The test pauses the MXTF fixture sender after 1, 3 and 5 TFs before EOS.
It reads snapshots in a separate process from EICrecon, checks metadata
and entries, reopens previous ROOT files during updates and verifies
retention and immutability. With 1 and 4 workers it compares the final
bins with the snapshot-disabled plugin and compares ACTS output with
monitoring off and on. A four-worker ETFB replay checks the final snapshot
and compares reconstruction with monitoring off. Additional runs cover
missing alignment, directory reuse, EOS before the first timer tick and
failure of the index rename.

Timing runs use 4 workers, 4 initial TFs and the requested number of
six-layer tracking TFs. The receiver FIFO holds the full burst. Each
configuration runs three times with monitoring and audit outputs enabled.
Rates include sender startup, transport, reconstruction, EOS, final ROOT
writes and receiver exit. They exclude receiver initialization.

## Step 2b browser dashboard

Run the following from the repository root. Prepare JSROOT once while the
pinned EIC Docker image is available. This copies JSROOT 7.10.1 and its
license from the image into `external/jsroot-7.10.1/`. The installer and
server check the SHA-256 of the standalone bundle. For an offline host,
copy that directory along with the checkout.

```sh
bash visualization/mosaix/prepare.sh
python3 visualization/mosaix/server.py --snapshots monitoring --port 8080
```

Open [the local dashboard](http://127.0.0.1:8080/) in a modern browser.
Use the host path corresponding to `MosaixMonitoring:snapshotDirectory`.
For example, `/work/result/run42/monitoring` inside the container maps to
`result/run42/monitoring` on the host. The server can start before the
directory exists or after EICrecon exits. Stop it with Ctrl+C.

Serving needs only Python 3 on Linux or macOS and the prepared bundle.
The server binds to IPv4 loopback and accepts just the dashboard assets,
`latest.json` and numbered ROOT snapshots. Use a dedicated directory.
No directory listing, repository browsing, symlinked snapshot files,
uploads or remote resources are enabled.

### Using the dashboard

- **Correlations** opens first. The top row compares X and the bottom
  row compares Y. The horizontal axis uses the reference layer specified
  in the snapshot. The vertical axis uses each other layer in turn.
- **Hit maps** shows the six X–Y maps. Total hits sums their entries.
- **Data quality** shows the two quality histograms. Header timeframes
  come from `latest.json`. The histogram entries include quality categories.
- Use the top-right icon on a plot for a larger JSROOT view. Drag to zoom
  and use the context menu for details. The dialog holds the current
  snapshot until closed. Pause polling to inspect plots across tabs.
- The interval defaults to two seconds. **Refresh** works while paused.
  **Resume** immediately checks for a new snapshot. **Retrieved** is the
  browser's last successful snapshot acquisition time. **Captured** is
  the writer timestamp. Both use local time. An unchanged snapshot gives
  no indication of DAQ health.

The browser fetches an uncached index and downloads each new ROOT file
in a single GET. JSROOT reads the complete ArrayBuffer locally. This
avoids range requests racing retention. The client checks the embedded
metadata and each histogram's entries, then swaps all 18 staged plots and
the header together. It schedules the next poll after completion. A
missing ROOT file triggers one immediate index retry. Errors leave the
previous display intact. New histogram views can be registered in
`views` in `visualization/mosaix/dashboard.js`.

### Browser regression and results

The browser regression uses Node.js, Playwright and Chrome on the host,
plus the Step 2a build in Docker. The following example starts from the
Step 2a validation output. Use a new output directory each time.
Install the test dependency while online if it is not already present.

```sh
npm install --prefix external/dashboard-test playwright@1.62.1
NODE_PATH="$PWD/external/dashboard-test/node_modules" \
  node validation/check_mosaix_dashboard.cjs \
  "$d/snapshot-check/live-4/snapshots" "$d/build" "$d/browser-check" \
  >"$d/browser-check.log" 2>&1
```

For a fresh standalone demonstration with a simulated board-time input,
the following command generates the same kind of dense six-layer data.
It requires no Node.js installation.

```sh
bash environment/run.sh python3 -B -m validation.dashboard_replay \
  --build "$d/build" --output "$d/dashboard-demo"
python3 visualization/mosaix/server.py --snapshots "$d/dashboard-demo/snapshots"
```

The Step 2b check used Chrome 159.0.8154.60, Playwright 1.62.1 and Node
24.24.0. All browser requests stayed on loopback. The reference-0 MXTF
snapshot showed 5 TFs, 16 hits and 11 entries in the timeframes histogram.
A four-worker EICrecon replay with reference layer 2 produced these
checkpoints before EOS.

| Processed TFs | Hits | Browser check |
| ---: | ---: | --- |
| 40 | 2,353 | Automatic first display |
| 240 | 14,052 | Paused display retained, manual refresh succeeded |
| 480 | 28,143 | Resumed polling recovered after a delayed HTTP 503 |

All 18 displayed entry counts matched the ROOT objects. The check also
passed for initial waiting, restricted paths, corrupt ROOT data, a
retention race, non-overlapping updates, plot expansion and a fresh page
load after EOS. The existing 11 CTests, hit, parent, child, Step 1.5 and
Step 2a regressions passed.

Screenshots from Chrome show the simulated [correlations](mosaix-dashboard/live-correlations.png)
and [hit maps](mosaix-dashboard/live-hits.png) at 480 TFs and the existing
MXTF [data quality view](mosaix-dashboard/existing-quality.png).

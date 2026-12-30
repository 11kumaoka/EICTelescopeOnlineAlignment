# MOSAIX Hit, Track and Alignment Monitoring

Data quality の [Sub-Timeframe Window 数の表示手順](MOSAIX_SUBTF_WINDOWS.md)

## Beamtest quick start

`feature/mosaix-beamtest` のルートから実行する。以下の例はホストで
同じシェルを使い、固定 EIC Docker に相対パスを渡す。
出力は実行ごとに新しく作る。既存の解析結果は上書きしない。

### 共通準備

```sh
cd "$HOME/eic/EICTelescopeOnlineAlignment-beamtest"
mkdir -p result
r=$(mktemp -d result/monitor.XXXXXX)
echo "$r"
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B "$r/build" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
bash environment/run.sh cmake --build "$r/build" -j4
bash environment/run.sh ctest --test-dir "$r/build" --output-on-failure
bash visualization/mosaix/prepare.sh
```

prepare.sh は固定イメージから JSROOT 7.10.1 を準備する。準備済みなら省略できる。

### 既存の EICrecon 受信コマンドに追加する設定

コンテナ内で build ディレクトリを `JANA_PLUGIN_PATH` と `LD_LIBRARY_PATH`
に追加する。下の再生スクリプトは必要なパスと設定を自動で指定する。

| 目的 | 設定 |
|---|---|
| Hit Monitoring | `MosaixSplitting` のある既存のプラグイン一覧に `MosaixMonitoring` を追加。最終出力は `-PMosaixMonitoring:output=monitoring.root` |
| Track Monitoring | ACTS 対応の Geometry、`MosaixTracking`、`-Pmosaix_seed_tracks=1` を使用し、`-PMosaixMonitoring:trackEnabled=1` を追加。`reconstructOnly=1` は外す |
| 周期 Snapshot | `-PMosaixMonitoring:snapshotEnabled=1 -PMosaixMonitoring:snapshotIntervalSeconds=2 -PMosaixMonitoring:snapshotDirectory=monitoring` |
| Alignment 表示 | Track 有効時の `track_summary` を使用。割り当てがない場合は Unassigned。別の Web 用プラグインは不要 |

Track と周期保存は既定で無効。Snapshot 用に専用ディレクトリを使う。
Web サーバーの入力は latest.json と対応する snapshot_*.root のあるディレクトリ。

### 実測 4 層の Hit 確認

検証済みの 1,000 TF の frames.jsonl をホストで指定する。下記は統合先の
既存データを使う例。prepare がハッシュ、TF ID、使用層を確認する。
L0、L1、L2、L4 を使用し、L3、L5 は Inactive。1 worker、25 TF/s、
1 秒間隔の Snapshot で再生し、EOS 後に最終 ROOT と照合する。

```sh
input=result/hit-monitor.LWNZYY/measured/frames.jsonl
python3 -B -m validation.monitor_measured_mxtf prepare "$r/measured" --input "$input"
bash environment/run.sh bash validation/run_measured_monitor.sh "$r/measured" "$r/build" 25
```

### 6 層のシミュレーションと Tracking

[補正対応の ACTS provider](ONLINE_ALIGNMENT_CHECKPOINT.md#実-eicrecon-への接続)
を同じ worktree 内に用意する。以下は統合検証時のパス。
固定条件で 1 / 4 worker、Monitoring OFF / ON を比較し、監査値、
Histogram、Snapshot と EOS 出力を検査する。実測を準備していない場合は
最後の `--measured` と引数を省略できる。

```sh
provider=result/unfolder_merge_6804e06/svt/libalgorithms_tracking.so
bash environment/run.sh python3 -Bu -m validation.check_mosaix_track_monitoring \
  --build "$r/build" --aligned-provider "$provider" --output "$r/check" \
  --measured "$r/measured/frames.jsonl"
```

### Web Dashboard

ホストで別端末を開き、同じ worktree に移動して `r` に共通準備で表示した
相対パスを設定する。次の 2 コマンドは対象に応じて一方を使う。
再生開始前から待機でき、終了後の再表示にも使える。

```sh
# 実測 4 層
python3 visualization/mosaix/server.py --snapshots "$r/measured/snapshots" --port 8080
# 6 層シミュレーション（4 worker、1 worker は snapshots-1）
python3 visualization/mosaix/server.py --snapshots "$r/check/six/snapshots-4" --port 8080
```

[ローカル Dashboard](http://127.0.0.1:8080/) の Correlations、Hit maps、
Data quality で Hit を確認する。Tracks は全 version 累積、Alignment は
選択した Run の version ごとの統計。Hit 専用 Snapshot では両タブに
Track 無効と表示する。停止はサーバー端末で Ctrl+C。

## Hit monitoring overview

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

See [Window Correlation Monitoring](MOSAIX_WINDOW_MONITORING.md) for the
±0/1/2 selector, signed window differences, timing basis and replay results.
Nominal inputs add 40 plots to the original 18 (35 with tracks).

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
  counted and excluded from the original overlap correlations.
- `timeframes` counts all parents, empty parents, incomplete parents and
  parents with unknown coverage. Bins 5 and 6 count accepted and rejected
  parents. `raw_hits_per_tf` includes every parent, even empty or rejected
  ones. Set `-PMosaixTimeframeSelection:max_raw_hits_per_tf=1000` to exclude
  parents with more than 1000 raw hits across all readout layers from hit
  maps and correlations before clustering. The default of 0 accepts all.
  `layer_quality` distinguishes no raw hits
  from reported layer coverage issues, and counts late, incomplete-window
  and unknown-time hits. Categories can overlap. In Data quality, select
  **Layer quality** or **Raw hits per TF · All layers** below the timeframe
  counters to open the original ROOT histograms. A zero-hit TF can arise from
  zero suppression, so use coverage information to assess missing data.
- Data Quality displays numeric Total/Empty/Accepted/Rejected counts and
  `raw_hits_per_tf_l0` through `raw_hits_per_tf_l5` for active layers. Every
  parent contributes, including rejected and zero-hit TFs. A single log-log
  plot overlays the active layers as colored lines. Click a legend entry to
  toggle a layer in both views. Each entry reports the zero-hit TF count
  (ROOT underflow) separately. Positive
  bins are integer-width through 128 hits and progressively wider thereafter;
  Y is the number of TFs per bin, not a density. Inactive layers have no entries.
  Window Count Distribution covers the full Builder log. Window Count History
  shows the most recent 512 parent TFs, using window bounds including empty
  windows. Unknown values break a line rather than contributing zeros.
  The same legend toggles each layer in both plots.
- Each rejected parent emits one `MosaixRejectedTF` JSON line to the EICrecon
  log, containing run/TF IDs, UTC processing Unix milliseconds, selection reason,
  total and per-layer raw hits, time basis and distinct observed window IDs and
  rational acquisition times. Absolute IDs are included only when actually
  available; MXTF acquisition offsets are logged when known. Board-tick input
  reports its actual tick intervals rather than invented window IDs.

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
| `fullSnapshotEvery` | 1 (10 via run.sh) | Write a complete ROOT every N publications (1–32) |
| `snapshotRetentionSeconds` | 60 | Positive grace period after a snapshot is superseded |

Use a directory on a filesystem supporting hard links and atomic rename.
The writer clones the detached histograms and copies counters under the
fill mutex at a TF boundary. Serialization, close, publication and cleanup
run outside that mutex. There is no request queue. A slow write delays the
next capture. Unchanged counts skip publication unless the monitoring mask
changes or the writer publishes its final offline status. At EOS the processor
joins the writer before writing `monitoring.root` at `MosaixMonitoring:output`.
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
The server binds to IPv4 loopback. Use a dedicated snapshot directory.
The dashboard and monitoring data are served locally. The only write
endpoint accepts same-origin monitoring mask commands.
No directory listing, repository browsing, symlinked snapshot files,
uploads or remote resources are enabled.

### Using the dashboard

- **Hit maps** opens first and shows the six X–Y maps. Total hits sums their entries.
  **Map range → Fit data** frames each hit map and correlation using the outer
  edges of its occupied bins. **Full sensor** also includes the active tile
  envelope from the run geometry (development geometry for missing or unsupported configurations). Empty plots
  use the sensor envelope. Each axis adds 10% of its fitted span at each end,
  limited to the stored histogram range. Expanded views use the same zoom. ROOT binning and
  counts are unchanged.
- **Correlations** compares layer pairs. The top row compares X and the bottom
  row compares Y. Choose **Pairs** (Adjacent by default, or Reference) and
  **Window** (±0 by default, ±1, ±2 or Overlap) within this view.
  Under **Reference**, select any active layer in **Reference layer**.
  The chosen layer is always horizontal. New ROOT snapshots retain the existing
  reference and adjacent maps and add missing unordered pairs as
  `corr_{axis}{tag}_pair{lower}_l{upper}`. When needed the display transposes both
  axes, all bins including overflow, and their moments. The choice stays local
  to the browser, uses the same snapshot while paused and honors **Reset maps**.
  Older snapshots only allow the configured reference. The signed ΔWindow
  plots and reconstruction settings keep their original reference.
- **Data quality** shows timeframe counts, per-layer raw hits per TF and
  the 2D ΔWindow distributions versus elapsed time for the reference layer.
  The 1D ΔWindow histograms remain available in ROOT.
  Each active layer includes empty and rejected TFs in its distribution.
  Zero-hit counts appear separately from the logarithmic plots.
  The **Hot channel candidates** table ranks logical pixels by the fraction of
  accepted TFs containing the pixel, then by raw hits. Repeated hits within
  one TF count once toward occupancy. The denominator includes empty accepted
  TFs. Rejected bursts are excluded. Counts accumulate before pixel masking
  and clustering, so masked channels remain visible.
  Each layer contributes up to 50 pixels observed in at least three TFs.
  The initial occupancy filter is 1%. Select Any to see all retained rows,
  choose a layer or hide masked pixels. Filters apply after ranking.
  Candidates are diagnostic only. A concentrated beam can also produce high
  occupancy. No mask is applied automatically. The ranking is stored under
  `hot_channels` in snapshot metadata and as a JSON TObjString in the final
  monitoring ROOT file. Older snapshots omit the table.
- **Event display** projects child physics events onto global X (beam) and
  Z (vertical). Blue dots are child raw pixel centres. Each resolved track is
  drawn as a straight line from its fitted position and momentum. Open circles
  mark the measured cluster centroids indexed by that track's `hitIndices`.
  Sensor thickness is exaggerated for visibility. Hover to inspect X, Y, Z.
  **Latest with track** follows the newest tracked event in the displayed
  history, falling back to the latest event if none has a track. **Latest event**
  includes events with no tracks. Previous, Next and the event selector keep a
  manual selection until it leaves the history. Pause to hold it longer.
  The live view polls `/events.json?recent=10` only while open, independently
  of ROOT publication. The ten newest events in each source include full
  diagnostics. Select any older entry to fetch its details. Saved HTML
  includes the full details of all listed events and works offline.
  It joins completed lines in `children.jsonl` and `tracks.jsonl` by TF and event
  ID under the parent of `--snapshots`. It keeps up to 200 matched events from
  the last 400 records (at most 8 MiB per journal). It uses `geometry.json`
  for pixel pitch and `mille/vN.surfaces.json` for the event's tile transforms.
  Runs without a Mille directory use nominal geometry for version zero.
- Use the top-right icon on a plot for a larger JSROOT view. Drag to zoom
  and use the context menu for details. The dialog holds the current
  snapshot until closed. Pause polling to inspect plots across tabs.
- **Refresh** in Hit maps, Correlations or Tracks updates only that view,
  including its snapshot summary and timestamps. Pause automatic updates to
  compare different snapshots across tabs. The other views keep their data
  until the next shared update. The default **Per tab** intervals are 3 s
  for maps, correlations and events, 5 s for data quality, tracks and
  alignment, and 2 s for statistics. See [run options](MOSAIX_RUN.md).
  **Resume** immediately checks for a new snapshot. **Retrieved** is the
  browser's last successful snapshot acquisition time. **Captured** is
  the writer timestamp. Both use local time. An unchanged snapshot gives
  no indication of DAQ health.

### Monitoring mask during a run

1. Open **Data quality** and filter candidates by layer and minimum occupancy.
   Check individual pixels or use **Select shown** to add every visible row.
   **Run mask** indicates the reconstruction mask. **Monitoring mask** is
   independent. The expandable list retains selected pixels even when they
   fall out of the ranking. Click a listed pixel to toggle it.
2. **Apply mask** submits the selection (up to 2048 pixels). **Undo edits**
   restores the current applied selection. **Clear mask** requests an empty
   mask immediately. Check the active count after the next snapshot, using
   **Resume** if paused. Offline snapshots support selection and export.
3. **Export JSON** saves the selection, including pending edits, as
   `pixel_mask.json`. This array of zero-based layer, tile, column and row
   coordinates can be used with `pixel_mask_file` in a future run. Merge
   existing run masks separately if needed.

Applying or clearing resets all hit maps and spatial correlations for **all
viewers**, including adjacent layers and all window radii. A cluster is
excluded when any member matches. The updated maps also appear in subsequent
ROOT snapshots and the final `monitoring.root`. **Show cumulative** only
goes back to the latest mask change. Timing differences, data quality,
candidate counts, reconstruction, tracking and alignment remain unchanged.

The server needs write access to the snapshot directory. It atomically
replaces `monitoring_pixel_mask.json` on POST to `/monitoring-mask`.
The writer applies a matching session and next revision at the capture
boundary. The `monitoring_mask` snapshot field records the active pixels,
session, revision, live status and TF count at the reset (`since_tf`).
After a mask change the final ROOT file stores this information in the
`hot_channels` JSON object. Restarting the writer starts with an empty
monitoring mask.

### Reset maps during a run

Click **Reset maps** to start Hit maps and Correlations at zero in this
browser tab. The dashboard reads the latest published ROOT snapshot, even
when paused. The banner shows its ID and capture time, followed by the
number of TFs and hits since that snapshot. The boundary is the displayed
snapshot time, which may precede the click. No new snapshot is requested.

On each automatic update or manual **Refresh**, the browser subtracts the
saved counts bin by bin, including flow bins, for every layer, pair and
window selection. **Pause** still suspends automatic updates. **Reset maps**
again chooses a new starting point. **Show cumulative** or a page reload
restores the full view. A change of run, active mask or reference layer
also clears the starting point. Run totals, other views, ROOT files,
reconstruction, alignment and other browser tabs are unaffected.

The browser requests `/latest.json?live=1`. The unqualified `latest.json`
always identifies a complete ROOT. Between complete files, the writer copies
the non-spatial plots and records only changed TH2D bins, including flow bins.
A live index identifies the full base and the current non-spatial ROOT.
`/map-delta` selects the requested maps from successive binary frames.
Each frame contains a JSON header and a newline, then sorted (uint32 bin,
float64 cumulative content) pairs in little-endian order for each map.
The server retains the whole chain together. The browser checks the run,
mask, frame sequence and entry counts before replacing the last good view.
Pause and Reset preserve all map selections. Canvas renders overview maps
and Expand opens JSROOT. The first and final publications are complete,
as are changes of run, mask or map layout. More than 16 MiB of accumulated
binary updates causes an early full publication.
Background pages stop polling. Event, tracking and set diagnostics use
conditional requests. The original full JSON feeds remain available.

For a quick regression on a six-layer track-set run, use
`node validation/check_mosaix_snapshot_ui.cjs <snapshot-directory>` with
the pinned JSROOT bundle installed. This reads the real ROOT data, checks
tab and correlation selections, and measures preparation time with a test
painter. Browser layout, rendering and tab memory require a separate browser
measurement.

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

## Step 2c / 2d — 実測4層の再生

リポジトリ直下で実行する。別の実測データには期待値とハッシュの更新が必要。
元の `frames.jsonl` はホストで読み取り専用として扱い、Docker には
検証済みのバイト列を新しい実行ディレクトリ経由で渡す。

### 1. 固定 EIC Docker でビルド

```sh
mkdir -p result
r=$(mktemp -d result/hit-monitor.XXXXXX)
echo "$r"
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B "$r/build" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
bash environment/run.sh cmake --build "$r/build" -j4 --target \
  MosaixMxtfSender MosaixMonitoring MosaixParentAudit TelescopeStreaming MosaixSplitting
bash visualization/mosaix/prepare.sh
```

### 2. 入力確認と Web Server 起動

ホスト上で保存済みの実測入力を指定する。別の場所に保管している場合は
`MOSAIX_MEASURED_FRAMES` に同じ `frames.jsonl` のパスを設定する。

```sh
python3 -B -m validation.monitor_measured_mxtf prepare "$r/measured" \
  --input "${MOSAIX_MEASURED_FRAMES:-$HOME/eic/archive/EICTelescopeOnlineAlignment/20261219/measured/frames.jsonl}"
python3 -Bu visualization/mosaix/server.py --snapshots "$r/measured/snapshots" --port 8080
```

http://127.0.0.1:8080/ を開く。初回 Snapshot までは待機表示になる。
prepare は SHA-256、TF ID 0〜999、mask 23、各層の Hit 数を確認し、
同じ TF・同じ Window ごとに Layer 0 と各層の Hit 数の積を合計する。
重複 Hit を含む期待値は L1 が 665、L2 が 4,164、L4 が 1,352。

### 3. EICrecon 起動

別端末で同じリポジトリに移り、r を手順 1 で表示された相対パスに設定する。
以下のコマンドは受信、次節の送信、EOS 後の照合を順に実行する。
同じコンテナ内でループバック通信を行うため、送信の追加起動は不要。

```sh
bash environment/run.sh bash validation/run_measured_monitor.sh "$r/measured" "$r/build" 25
```

受信部分はコンテナ内の次のコマンドに相当する。

```sh
python3 -Bu -m validation.monitor_measured_mxtf receive "$r/measured" --build "$r/build"
```

1 worker、Run 42、50 µs、referenceLayer=0、reconstructOnly=1 で起動し、
Tracking は起動しない。入力は `mosaix-mxtf-ack:tcp://127.0.0.1:*`。
確定したポートは receiver/ready.json に記録する。Snapshot 間隔は 1 秒、
保持期間は 3,600 秒。ログは measured/eicrecon.log に保存する。

### 4. 実測データ再送信と照合

ラッパーは ready を確認後、次の送信を同一コンテナで実行する。

```sh
python3 -Bu -m validation.monitor_measured_mxtf send "$r/measured" --build "$r/build" --rate 25
```

25 TF/s は表示確認用の目標速度で、実機の時間や Window 番号を変更しない。
MosaixMxtfSender が MXTF FlatBuffers を送信する。ACK は受信確認を表す。
EOS 後、EICrecon の終了を待ってから次の検証を実行し、verification.json を保存する。

```sh
python3 -B -m validation.monitor_measured_mxtf verify "$r/measured"
```

親イベント監査、receiver/monitoring.root、最終 Snapshot を照合する。
1,000 TF、RawHit と RecHit 各 16,630 件、各軸の相関数、範囲外への流出、
品質集計、複数回の公開を確認する。非常に高速な再生では Snapshot 数が不足し得る。
再実行時は新しい r を作り、既存のビルドを使う場合はビルド引数だけを差し替える。

Chrome と Playwright がある場合、手順 2 の後、手順 3 の前に別端末で
以下を起動すると、受信途中の 3 画面、最終一覧、拡大図を browser/ に保存する。
終了済みのデータでは引数末尾に final を追加すると final-browser/ に最終図のみ保存する。

```sh
node validation/check_measured_dashboard.cjs "$r/measured" http://127.0.0.1:8080/
```

### 5. 停止

正常時は送信側の EOS で受信が終了する。Web Server は起動端末で Ctrl+C。
中断時は再生コマンドも Ctrl+C で停止し、新規ディレクトリでやり直す。
保存済みの表示には手順 2 の server.py だけを再起動する。

### 部分層の解釈

親 TF の active_layer_mask を Snapshot と latest.json に記録する。
部分層では最終 ROOT にも同名の TObjString を保存する。従来形式の既定値は
63。集計途中の mask 変更と無効な参照層はエラーにする。
mask 23 では L3、L5 とその相関を Inactive とし、Hit なしの TF 数から除外する。
L1 の 497 TF、L4 の 172 TF には RawHit がない。MXTF の coverage は全 TF で
unknown となり、timeframes の分類は重複する。ピークが 10 以上のマップは
対数カラーと最大ビン内容を表示する。ビンは複数 Pixel を含み得る。
Geometry と GTA-to-tile の対応は暫定のまま使用する。

## Step 3a — Resolved Track の集計

ACTS 用の Geometry と Tracking を設定した ETFB または MXTF の EICrecon
コマンドで、次のプラグインと引数を使用する。実測 Hit 専用設定の
`reconstructOnly=1` は外す。Track audit は不要。
`trackEnabled` は既定で無効。周期保存が不要なら snapshot 関連の引数は省略できる。

```sh
-Pplugins_to_ignore=default -Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixTracking,MosaixMonitoring \
-Pmosaix_seed_tracks=1 -PMosaixMonitoring:trackEnabled=1 \
-PMosaixMonitoring:snapshotEnabled=1 -PMosaixMonitoring:snapshotIntervalSeconds=2 \
-PMosaixMonitoring:snapshotDirectory=monitoring
```

PhysicsEvent ごとに Ambiguity Solver 後の MosaixResolvedActsTracks と
MosaixResolvedActsStates を走査する。Measurement 状態の SourceLink から
MosaixMeasurements を引き、surface と MosaixRecHits への relation を検査する。
対象 Hit を含む smoothed state を、そのイベントの TelescopeAlignment で
global 座標に変換する。未割り当て時は nominal geometry を使う。
Biased residual は X が global Y、Y が global Z で、いずれも
(Hit − Track) を μm で記録する。

各設定名に `Bins`、`Min`、`Max` を付ける。例として
`-PMosaixMonitoring:residualXBins=200` は全層の X に適用される。

| TH1D 名（N は 0〜5） | MosaixMonitoring 設定名 | 既定ビン数 | 下限 | 上限 |
|---|---|---:|---:|---:|
| residual_x_lN | residualX | 400 | -100 | 100 |
| residual_y_lN | residualY | 400 | -100 | 100 |
| track_chi2 | trackChi2 | 200 | 0 | 100 |
| track_chi2_ndf | trackChi2Ndf | 200 | 0 | 10 |
| track_ndf | trackNdf | 31 | -0.5 | 30.5 |
| track_measurements | trackMeasurements | 11 | -0.5 | 10.5 |
| tracks_per_event | tracksPerEvent | 21 | -0.5 | 20.5 |

最終 monitoring.root の TObjString `track_summary` と、Snapshot の
`snapshot_metadata` および latest.json 内の `track_summary` には
Run number、Alignment version の順で集計を保存する。キーは文字列で、
未割り当ては `unassigned`、初期 version は `0`。
各組に events（0 Track も含む）、tracks、invalid_ndf（NDF ≤ 0）、
chi2_ndf（NDF > 0 のみ）、residual_x_um、residual_y_um（層順の配列）を持つ。
後者 3 量の統計は count、sum、sum_squares。範囲外の値も含む。
親 TF と子イベントは別々に集計されるため、処理中は子が先に反映され得る。
同じ TF 数でも Track 更新を保存し、EOS で最終状態を出力する。

### 固定 Docker での再検証

上記 Step 1.5 と同じ build ディレクトリと aligned provider を使用する。
実測も含める場合は prepare 済みの `--measured path/to/frames.jsonl` を追加する。

```sh
bash environment/run.sh cmake --build "$d/build" -j3
bash environment/run.sh ctest --test-dir "$d/build" --output-on-failure
r=$(mktemp -d result/track-monitor.XXXXXX)
bash environment/run.sh python3 -Bu -m validation.check_mosaix_track_monitoring \
  --build "$d/build" --aligned-provider "$provider" --output "$r/check"
```

2026-12-18 の検証では各入力で 1 / 4 worker、Monitoring OFF / ON の
再構成結果が一致した。ON では最終 Snapshot と EOS 出力、worker 間で
全 35 Histogram のビンが一致した。CTest は 12 件合格。

| 入力 | TF | PhysicsEvent | Resolved Track |
|---|---:|---:|---:|
| MXTF 6層シミュレーション | 96 | 192 | 168 |
| ETFB | 5 | 5 | 4 |
| MXTF 未割り当て | 8 | 16 | 13 |
| MXTF 実測 L0/L1/L2/L4 | 1000 | 13 | 0 |

6層では Run 42 の version 0 に 3 本、version 1 に 165 本。
両軸各 917 件の residual を、タイルの向きと単位を変換した ACTS audit と照合した。
EOS 前に 2 TF と 96 TF で ROOT を読み戻した。実測では 0 Track の
13 イベントを確認したため、残差の検証はシミュレーションに限る。
Chrome で 4層・6層の Hit 表示と、混在 Snapshot の 18 項目を確認した。

[層別 residual](mosaix-track-monitoring/residuals.png) と
[Track 分布](mosaix-track-monitoring/tracks.png) は
`check/six/mxtf-4-on/monitoring.root` から生成した。
検証では residual の範囲を ±20.125 μm（161 ビン）に設定した。

## Step 3b — Tracks 画面

Step 2b と同じローカル JSROOT とサーバーを使う。Step 3a で生成した
6 層シミュレーションの例を示す。実測 4 層の場合は six を measured に変える。

```sh
python3 visualization/mosaix/server.py \
  --snapshots result/step3a/check/six/snapshots-4 --port 8080
```

[Dashboard](http://127.0.0.1:8080/) の **Tracks** タブを開く。
X・Y の Biased Residual は μm 単位。下段に χ²、χ²/NDF、NDF、
Track ごとの Measurement 数、PhysicsEvent ごとの Track 数を表示する。
各図の右上から詳細を開き、ドラッグで拡大できる。詳細表示中は更新を保留する。

Histogram と統計は Snapshot 内の全 Run・全 Alignment version の累積値。
`latest.json` の `track_summary` で各群の count、sum、sum_squares を
それぞれ合算し、平均と母標準偏差を求める。標準偏差は
`sqrt(max(0, sum_squares/count - mean²))`。χ²/NDF の平均は NDF が正の
Track のみが対象。ヒストグラムの範囲外も含めるため、通常の ROOT の
GetMean、GetStdDev と異なる場合がある。表示は小数 4 桁。

- Hit のみの 18 または 58 Histogram では Track monitoring disabled と表示する。
- Track 有効時は 0 Track の PhysicsEvent も数える。未使用層は Inactive、
  使用層で測定点がない場合は No residuals、計算できない平均・標準偏差は N/A。
- Histogram の名前と Entries、時系列の点数、ROOT 内のメタデータと latest.json、Track 集計件数を
  確認後に全タブを切り替える。失敗時は最後の成功画面を保持する。

### Parent Timeframe ごとの Track 数

`-PMosaixMonitoring:trackEnabled=1` で、既存の Child 単位の
`tracks_per_event` に加え、最終 ROOT と各 Snapshot に以下を保存する。
Tracking タブは従来の 35 Histogram の Snapshot も表示できる。

| Tracking タブ | ROOT 名 | 内容 |
|---|---|---|
| Tracks per Timeframe | `tracks_per_timeframe` | Parent TF ID と全 Child の resolved Track 合計（TGraph） |
| Track Multiplicity | `track_multiplicity` | Track 数ごとの TF 数、全 Run 累積（TH1D） |
| Mean Tracks per Timeframe | `mean_tracks_per_timeframe` | Parent TF ID と当該 TF までの移動平均（TGraph） |

JANA Fold 後に Run 番号と Parent TF ID ごとに一度だけ確定する。
Child が生成されなかった TF と全 Child の Track 数が 0 の TF はいずれも 0 本。
処理中の Parent は確定までこの 3 図に含めない。TF ID の欠番は補完しない。
複数 Run では TGraph 名に `_run<番号>` を付け、Run ごとに ID 昇順で計算する。
過去の ID が後から確定すると次の Snapshot で平均も再計算する。

`-PMosaixMonitoring:meanTracksWindow=100` で幅を指定する（正の整数、既定 100 TF）。
Run 冒頭は利用できる TF 数で割る。幅は `latest.json` の `mean_tracks_window`、
各時系列の点数は `run_numbers` で確認できる。ROOT には全 TF を保存する。
一覧表示では横方向の各区間の最小点と最大点を時刻順に残す。拡大表示は全点を使う。
ライブ表示で 50,000 点以上の大きな系列は、利用できれば Web Worker で集約する。

Snapshot 取得時は TF ID を 1,024 ごとの範囲に分け、ブロックの参照を共有する。
書き出し側は最初に変わったブロックから移動平均を再計算する。遅れて確定した TF、
0 本の TF、欠番、Run 境界は `MosaixTimeframeHistoryTest` で検証する。
全履歴の保存と ROOT ファイルの書き出し量は依然として TF 数に応じて増える。
ロック時間と公開時間の計測方法は [Run の設定](MOSAIX_RUN.md) を参照。

### Chrome での再検証

Step 2b の Playwright、Step 3a の build と aligned provider を使用する。
第 1 引数は実測を含む Step 3a の検証出力、第 2 引数は既存の Hit 専用
Snapshot ディレクトリ。出力先は新規作成する。

```sh
r=$(mktemp -d result/track-web.XXXXXX)
NODE_PATH="$PWD/external/dashboard-test/node_modules" \
  node validation/check_track_dashboard.cjs result/step3a/check \
  result/step3a/snapshot-check/live-4/snapshots "$d/build" "$provider" \
  "$r/browser" >"$r/browser.log" 2>&1
```

固定 Docker で 4 worker の MXTF 再生を行う。2 TF で一時停止し、
96 TF で最後の Histogram の読み取りを 1 回だけ失敗させる。
前の画面の保持と次回ポーリングでの自動復帰を確認し、EOS を送信する。
終了後はページを再読込して PyROOT と latest.json を照合する。

2026-12-18 の結果

| Chrome 表示 | PhysicsEvents | Resolved tracks | 平均 χ²/NDF | X / Y 件数 |
|---|---:|---:|---:|---:|
| [6 層](mosaix-dashboard/tracks-six.png) | 192 | 168 | 1.7195 | 917 / 917 |
| [実測 4 層](mosaix-dashboard/tracks-measured.png) | 13 | 0 | N/A | 0 / 0 |

6 層で X 11 件、Y 5 件が範囲外。全層で非ビン化統計を照合し、
範囲外がない分布は PyROOT の平均・標準偏差とも比較した。

[Chrome・PyROOT・回帰検証ログ抜粋](mosaix-dashboard/step3b-validation.txt)

## Step 4a — Alignment 画面

Step 2b で JSROOT を準備した環境で次を実行する。

```sh
python3 visualization/mosaix/server.py \
  --snapshots result/step3a/check/six/snapshots-4 --port 8080
```

[Dashboard](http://127.0.0.1:8080/) で **Alignment** を選択する。
実行中のデータには同じコマンドで Snapshot 出力先を指定する。

- **Run** で Run number を選ぶ。ヘッダーは Snapshot 全体の情報。
  6 グラフは選択中の Run のみを対象とし、横軸は再構成に使った
  Alignment version。v0 が初期状態。MillePede-II の内部反復回数を表さない。
- **Inspect** またはグラフ上の点で version を選ぶと、表に該当する
  Track 数、χ²/NDF の有効件数、各層の X・Y 別の件数と統計を表示する。
  **Layers** で重なった系列を 1 層ずつ確認できる。更新後も選択があれば維持する。
- **Unassigned** の集計は表だけに表示する。未割り当てのみの Run では
  この表を最初に開く。欠番は N/A とし、グラフの線も切る。
  Track 数 0 は実際の 0 として表示する。件数 0 の平均と幅は N/A、
  非使用層は Inactive、Hit 専用 Snapshot では Track 無効と表示する。

各点は `latest.json` の `track_summary[run][version]` の単独の統計から計算する。
平均は sum / n、幅 σ は Tracks 画面と同じ母標準偏差。平均の誤差棒は
各測定が独立と仮定した標準誤差 ±1 SE で、n ≥ 2 のとき σ / √(n − 1) を使う。
n = 1 では平均と幅 0 を表示し、SE は N/A。測定間の相関や系統誤差は含まない。
グラフはブラウザ内で SVG 描画し、外部通信や追加ライブラリは不要。

### Chrome による再検証

Step 3b と同じ Playwright と固定 Docker 環境を使う。第 2 引数は
Step 3b の Chrome 検証で生成した live/snapshots-4 を指定する。

```sh
r=$(mktemp -d result/alignment-web.XXXXXX)
bash environment/run.sh python3 -Bu -m validation.alignment_dashboard_fixture \
  result/step3a/check/six/snapshots-4 "$r/fixtures"
NODE_PATH="$PWD/external/dashboard-test/node_modules" \
  node validation/check_alignment_dashboard.cjs result/step3a/check \
  result/step3b/verified/live/snapshots-4 result/step3a/snapshot-check/live-4/snapshots \
  "$r/fixtures" "$r/browser" >"$r/browser.log" 2>&1
```

2026-12-18 の検証で Step 3a と Step 3b の両 Snapshot を照合した。
Run 42 の [v0](mosaix-dashboard/alignment-v0.png) は 3 Tracks、
平均 χ²/NDF 1.7413 ± 0.1847。[v1](mosaix-dashboard/alignment-v1.png) は
165 Tracks、1.7192 ± 0.0509。両 version の 6 層 × 2 軸の統計を確認した。
[実測 4 層](mosaix-dashboard/alignment-measured.png) は未割り当てで 0 Tracks。
[模擬データ](mosaix-dashboard/alignment-synthetic.png) では Run 42 と 73 の分離、
欠番、少数統計、停止・再開と 3 Snapshot の自動更新を確認した。
[検証ログ抜粋](mosaix-dashboard/step4a-validation.txt)

## MOSAIX Monitoring Step 2 — 独立 Batch の Fit 結果

[Step 1 の Run ディレクトリ](MOSAIX_PODIO.md#step-1--alignment進捗の統合) を
ホストの Dashboard に指定する。Run 開始前から起動できる。

```sh
python3 -B visualization/mosaix/server.py --port 8080 \
  --snapshots result/w4/snapshots --alignment-run result/w4
```

[Dashboard](http://127.0.0.1:8080/) の **Alignment → Alignment fits** を開く。
複数の実行を比較するには `--alignment-run result/w1` などを追加する。
Fit run は Run ID と Run number の組で選ぶ。各組につき 1 ディレクトリを指定する。
ヘッダーと下段の Snapshot statistics は常に `--snapshots` の内容で、
Fit run の切り替えは上段の Fit 表示にだけ作用する。
`--alignment-run` を省略すると従来の Snapshot 表示のみになる。

### Alignment に使った Track の χ²

上段の 2 図は選択中の Fit run 全体を表示する。Geometry の選択を変えても
全履歴が残る。点をクリックすると該当する Geometry または Batch の詳細に移る。

- **Mean χ² per track** の横軸は Alignment iteration。初期 Geometry を 0 とし、
  適用・復元による Geometry version を使う。Pede 内部の反復回数は数えない。
  各版で Fit が完了した全セットの χ² 合計を採用 Track の総数で割る。
- **Total χ² per track set** は Geometry version 順、版内の Batch sequence 順に
  完全なセットを 1 から通し番号で並べ、各セットの χ² 合計を示す。
  破線は記録された Geometry version の切り替わり。実機の移動そのものは自動検出しない。
  セット間で本数が違う場合、点にマウスを置いて平均値と本数を確認する。
- Mille の complete receipt の tf_id、event_number、track_index を同じ Run の
  tracks.jsonl の tfID、eventID、alignmentTracks の配列添字に対応付け、
  ACTS の chi2 を使う。下段の resolved tracks の χ²/NDF とは母集団と定義が異なる。
  fitted と fitted_with_warnings が対象で、補正の適用有無は問わない。
  収集中・不完全なセットは除外し、保留・失敗した完全セットの番号は空ける。
  監査データが揃わない場合、該当セットの合計とその版の平均を保留する。

### Fit の詳細

- **Geometry** は入力版。初期表示は最新の版。選択した版の点か Batch 行を
  クリックすると、完全な Batch ID と 6 層の提案値・統計誤差を確認できる。
  選択中の版と Batch はデータ更新時も維持する。
- **Tracks** はその Batch 内の採用本数。**End** は版内の終了 Track 数。
  [v1 の画面](mosaix-dashboard/fits-v1.png) では、横軸 2,000 の点は
  v1 の 1,001〜2,000 本目だけから得た Fit。各層の点は誤差棒の重なりを
  避けるため同じ目盛の周囲に並べる。縦軸は提案値で、誤差棒は Worker の ±1σ。
- **Correction** は Geometry 発行履歴に基づく適用結果。
  [v0 の画面](mosaix-dashboard/fits-v0.png) の 1,000 本目は警告付きで
  v1 に適用済み。後の版への適用や Rollback で過去の Fit を書き換えない。
- **Fixed** は `mille/surfaces.json` にグローバルラベルがない層。
  未評価の自由度は N/A。結果の `estimates` にある layer、parameter
  （または axis）、unit、value、error からグラフを作る。
  並進 mm は µm、回転 rad は mrad に値と誤差を同じ倍率で変換する。
  例えば Rx の結果があれば回転グラフが増える。現行の Y/Z Fit で回転は未評価。

### オンライン更新

Alignment タブは `/fits.json` を選択した間隔で取得する。Pause、Resume は
Snapshot と共通。ROOT ファイルの更新や EOS に依存しないため、
終了後の Worker 結果も反映する。ブラウザに全 Track のリストは送らない。

| Fit status | 情報源 |
|---|---|
| Collecting | `mille/v*.stats.json` の未封印分。Run ID は Geometry 履歴、receipt または ready.json から取得 |
| Pending | 完全 receipt 発行済み、Worker 結果待ち |
| Fitting | `mailbox/jobs/v*-batch-*/result.json` が running |
| Fitted / Fitted with warnings | 同ファイルの fitted / fitted_with_warnings |
| Failed | Worker が failed を記録 |
| Incomplete | 不完全 receipt 発行済み |

単独 Fit は `mailbox/` のない Run の `jobs/` を読む。
点を描くのは Worker が正常または警告付きで完了したパラメータのみ。
`mailbox/v*.json` の fit_id と結果ハッシュが一致したときに適用先を表示する。
Run、版、snapshot、receipt、結果の識別情報に矛盾があれば Fit 表示を停止して
再取得する。ポーリング間隔より短い中間状態は見えない場合がある。

### 実測用オンライン補正の表示

Alignment の Fit run で選んだ Run に `online_alignment.json` があれば、
現在の状態・理由、適用中の版、更新数、Rollback 数を表示する。表示中の
Geometry で採用した Track 数と、測定数・外れ値・端点欠損などの理由別除外数は
各版の `mille/v*.stats.json` から読み取る。旧記録に内訳がなければ表示を省く。

**Fit candidate** は推定量。固定層のない設定では、全6層について X/Y/Z を µm、
Rx/Ry/Rz を mrad で表示できる。選択した候補の検証記録があれば別の組を使った
判定結果と理由を表示する。品質判定を通過しても、受信側が新しい版の適用を記録する
までは **Not applied** を保つ。実際の移動量は Geometry history で確認する。

### Chrome 検証

Step 1 の 7,200 TF Run と、3 本単位の失敗試験用 Run を使う。
第 3 引数は新規出力先。Chrome と Playwright の準備は上記と同じ。

```sh
NODE_PATH="$PWD/external/dashboard-test/node_modules" \
  node validation/check_fit_dashboard.cjs result/w4 result/multi2/workers-1 result/fit-web
```

4 件の完全 Batch の 32 組の提案値・誤差と 2 件の Incomplete を照合する。
別の一時ディレクトリで Snapshot を固定し、Worker 状態と適用履歴を順次公開する。
12 自由度の表示試験で追加する Rx は合成データ。元の Run は変更しない。

## MOSAIX Monitoring Step 3 — Geometry history

Step 2 と同じサーバーで **Alignment → Geometry history** を開く。
`--alignment-run` を複数指定したときは、Geometry history の Run で
Run ID と Run number を選ぶ。上段の Fit run と下段の Snapshot 統計の
選択はそれぞれ独立している。サーバーは各ディレクトリを読み取り専用で利用する。

```sh
python3 -B visualization/mosaix/server.py --snapshots result/w4/snapshots \
  --alignment-run result/w4 --alignment-run result/rollback \
  --alignment-run ../EICTelescopeOnlineAlignment-alignment-robustness/result/repeat
```

- [Y/Z 更新](mosaix-dashboard/geometry-yz.png) の上段 **Applied** は親版から
  当該版への実際の変化、下段 **Cumulative from v0** は初期配置からの変化。
  v0 には適用前の版がないため、Applied は N/A。
  Step 2 で未評価の軸も、Surface の姿勢から変化がないことを確認できれば 0 になる。
- [Y/Z/Rx の連続更新](mosaix-dashboard/geometry-yzrx.png) では、
  **Axes** から Y/Z/Rx、並進 XYZ、回転 Rx/Ry/Rz を切り替えられる。
  横軸は Geometry Version。点が重なる場合に備えて同じ版の各層をわずかに
  横にずらしている。Layers で 1 層だけに絞り込める。
- 点または更新行を選択すると、更新前と更新後の累積値と今回の適用値を
  6 層分表示する。時刻は UTC、First sequence は新しい版の最初の入力番号。
  Batch ID は表で短縮し、選択した行の完全な ID を詳細に表示する。
  Batch を使わない更新は Other とし、更新種別にマウスを置くと schema を確認できる。
- [Rollback](mosaix-dashboard/geometry-rollback.png) は再発行された版を帯で示す。
  例では v2 から v1 の配置を v3 として復元する。復元先の snapshot 識別情報を照合し、
  72 Tile の位置と姿勢の一致を検査する。比較できないときは Restore check N/A。

### データと計算

`/geometry.json` は `mailbox/v*.json` の v0 と applied が true の発行版だけを
読み、Fit 結果や提案の有無に依存しない。ROOT の更新と独立してポーリングする。
Geometry 発行直後は最初の子イベントの処理まで Surface が未出力の場合がある。
この間は履歴を表示し、算出できない欄は N/A にして次回以降に再取得する。
Coarse Alignment 等の更新も、同じ Run の識別情報、版、親版、各 snapshot の
SHA-256、適用フラグ、対応する Surface を発行することで同じ計算を利用できる。

`mille/v<V>.surfaces.json` の snapshot_sha256 を発行履歴と照合し、各層で
Tile 0〜11 の volume と剛体変換を確認する。層中心 c は 12 Tile 原点の
グローバル座標の平均。基準版 a、対象版 b に対して並進は c_b − c_a、
回転は各 Tile の局所→グローバルの回転行列から Q = R_b R_aᵀ を作り、
SO(3) の主値 log(Q) をグローバル回転ベクトルとして表示する。
累積値は a = v0 として毎回直接評価する。
各 Tile で Q が一致し、p_b − c_b = Q (p_a − c_a) が成立することを確認する。
許容差は位置 1e-8 mm、回転行列の各行の距離 1e-10。
欠測、識別情報の不一致、非剛体の変化は該当する層・比較を N/A とし、
その点を描画しない。単位は並進 µm、回転 mrad。

### 検証

リポジトリ直下から実行する。Chrome 試験の第 4 引数は新規出力先。
自動更新試験では snapshot を固定し、一時 Run に発行履歴と Surface を
時間差で公開する。

```sh
r=../EICTelescopeOnlineAlignment-alignment-robustness/result
python3 -B -m unittest validation.test_mosaix_geometry_monitor
python3 -B -m validation.check_geometry_monitor result/w1 result/w4 result/rollback \
  "$r/conv" "$r/repeat" "$r/roll"
NODE_PATH="$PWD/external/dashboard-test/node_modules" \
  node validation/check_geometry_dashboard.cjs result/w4 result/rollback "$r/repeat" result/geometry-web-check
```

## Statistics タブ

[Chrome の画面例](mosaix-dashboard/statistics.png)。
`MosaixMonitoring:statisticsEnabled` の既定値は `snapshotEnabled` と同じ。
個別に 0/1 で指定できる。受信側の `snapshotDirectory` に
`statistics-<UUID>.jsonl` を追加する。1 回の起動につき 1 ファイルとし、
同じ run ID と run number でも起動をまたいで合算しない。
各行はその run number についての累積値と現在値。最初の DATA 受理からの
単調時計による秒数を elapsed として、別スレッドが約 1 秒間隔と Finish 時に
書き出す。final は受信側の最終集計を表す。後続の Fit 完了は待たない。
ROOT スナップショットの書き出し失敗や更新間隔には依存しない。

```sh
python3 -B visualization/mosaix/server.py --snapshots result/stat4/snapshots \
  --alignment-run result/stat4 --alignment-run result/stat-measured
```

Statistics は上記の snapshots と各 --alignment-run 配下の snapshots を検索する。
Run 欄は ID、番号、起動ごとの UUID の先頭を表示する。更新間隔、Pause、Resume
は他タブと共通。グラフの凡例をクリックすると系列を個別に表示・非表示にできる。
最後の未完行は次回まで読み飛ばす。長い履歴では描画用に約 900 点まで間引き、
直近 2 点は保持する。TF/s は表示点間の増分を実経過秒数で割った値。
停止中や処理待ちも時間に含める。サーバーは要求ごとに履歴を読み直すため、
長時間運転ではディスク使用量と読み出し時間に注意し、Run ごとに保存先を分ける。

| 表示 | 取得段階と定義 |
| --- | --- |
| Received TF | TelescopeZmqEventSource が親 DATA を復号し Geometry を割り当てて JANA に渡すときに加算する。FIFO 内の未処理メッセージ、EOS、破損入力を除く。 |
| Processed TF | 子処理が終了した親の MosaixMonitoring でヒストグラム更新まで完了した数。空 TF、子 0 件も含む。 |
| Received and processed TFs per second | Received TF と Processed TF の毎秒の増加率を 2 本の線で表示する。 |
| Per-layer hit windows | 各 Layer のビットが立った Window 数。非稼働層は N/A。 |
| Physics event candidates | TimeframeSplitter で親ごとに候補マップ確定直後にそのサイズを 1 回加算する。 |
| Reconstructed | MosaixMille の選別判定リストの長さ。曖昧性解消後の不採用 Track も含む。Mille 未使用時は trackEnabled の解決済み Track 統計を使う。 |
| Alignment | Mille の commitRecord が完了した Track 数。子イベントごとに記録済み一覧の長さを加算し、未完 Batch も含める。採用率はこの値を Reconstructed で割り、分母 0 は N/A。 |
| Remaining tracks | 現在値。受信側の現行 Geometry の記録数を N、独立 Batch サイズを B として B − (N mod B)。ちょうど満杯なら次の B 本。旧版の遅延完了は旧版の N のみに反映する。 |
| Geometry | 最後の受理 TF で有効な版。初期状態は v0。 |
| Alignment updates / Rollbacks | 受理 TF の版遷移ごとに restore_version ありを復元、それ以外を更新として排他的に集計する。予定変更やテスト変位も有効になれば更新に含める。未適用の提案は除く。 |

処理段階が異なるため、処理中には親と子の集計時点に差がある。
reconstructOnly では候補は N/A、Mille 未使用時の Alignment と
versioned Batch 無効時の Remaining も N/A となる。

### Window と同期

Statistics タブでは層別の Per-layer hit windows を表示する。
全層の RawHit windows グラフと上部の Beam-hit windows、Coincident windows は表示しない。
JSONL には引き続き、各 TF で RawHit がある Window 数を `beam`、
そのうち 2 層以上に RawHit がある Window 数を `coincident` として累積記録する。

MXTF の hit.window は共通の TF 内相対番号。周期トリガー方式では
各層の初回トリガーからの相対位置を共通原点にそろえ、hit-correlation 方式では
上流の同期済み番号を受け取る。受信側で再同期しない。
幅は integration_window_ps（試験では 50,000,000 ps = 50 µs）。
32 bit の RawTrackerHit.timeStamp には範囲外の代替値があるため、
RawHit と同じ添字の MosaixTimeframeInfo の nominal.relativeWindow を使う。
TF ごとに Layer のビット和を作り、境界をまたいで結合しない。
同一 Window の複数 Pixel、重複セル、複数粒子は Beam-hit では 1 回だけ数える。
粒子数、Trigger 数、Track 数とは別の占有指標である。

MXTF への投影は hits と late_hits を同じ形式で収録し、Late フラグは残らない。
送信されたものは割り当て先で含め、TF 確定後に上流で除外されたものは遡及しない。
active_layer_mask に含まれる無発火層は 0、部分層でも Coincident の条件は 2 層。
直接 MXCR の nominal Window も TF 内で集計する。共通の番号がない旧 BoardTicks
入力には時刻幅からの推定を行わず Window 系を N/A とする。

### 再検証

固定 EIC Docker の build/step1 と result/libalgorithms_tracking.so を用いる例。
出力先には新しい名前を指定する。性能比較は送信開始から受信プロセス終了まで、
4 workers、先頭 4 TF と直線 Track 3,000 TF、統計 OFF/ON/ON/OFF/OFF/ON の順。
Tracking、ROOT Snapshot、監査を両条件で有効にし、--mille で独立 Batch 記録も行う。

```sh
python3 -B -m validation.check_mosaix_statistics --truth result/e2e/full \
  result/stat1 result/stat4 result/stathit result/stat-measured
python3 -B -m validation.check_mosaix_statistics --replay result/stat-pair
python3 -B -m validation.check_mosaix_statistics --replay result/stat-perf-mille --benchmark 3000 --mille
```

ホストの Chrome と Playwright では次のコマンドで保存済みの行を順に追加し、
ROOT 固定中の表示更新と Run 切り替えを確認できる。

```sh
node validation/check_statistics_dashboard.cjs result/stat4 result/stat-measured result/stat-web
```

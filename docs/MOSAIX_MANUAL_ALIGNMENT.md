# Reviewed MOSAIX simulation updates

Use the pinned image and [batch builds](MOSAIX_BATCHES.md). Rebuild TelescopeStreaming,
MosaixSplitting, MosaixMille and TelescopeMille. The geometry provider must
use AlignedDD4hepDetectorElement. Use fresh run paths on a filesystem with
atomic rename and hard links. Restrict write access to the simulation
operator and trusted producer processes. The hash binds the review to the
artifacts and does not authenticate the reviewer.

## Live replay

From /work inside the container run these commands in separate shells or
use the provided replay driver below. Set r to the same new run directory
in each shell. Start the source before the worker so it creates the mailbox.

```bash
r=/work/result/manual-42
mkdir "$r"
b=/work/build/step1
export LD_LIBRARY_PATH="/work/external/current/lib:$b:$LD_LIBRARY_PATH"
export JANA_PLUGIN_PATH="$b:$JANA_PLUGIN_PATH"
LD_PRELOAD=/work/result/libalgorithms_tracking.so eicrecon \
  -Pplugins_to_ignore=default -Pnthreads=4 \
  -Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixTracking,MosaixMille \
  -Pdd4hep:xml_files=/work/result/step3/final/combined/reconstruction.xml \
  -Pacts:MaterialMap= -Pmosaix_seed_tracks=1 -PMosaixSplitting:eventAlignment=1 \
  -PMosaixSplitting:alignmentConfig=/work/calibration/alignment/config/mosaix_yz.json \
  -Ptelescope_zmq_source:alignment_mailbox="$r/mailbox" \
  -Ptelescope_zmq_source:mosaix_simulation=1 -Ptelescope_zmq_source:run_id=simulation-42 \
  -Ptelescope_zmq_source:ready_file="$r/ready.json" -Ptelescope_zmq_source:eos_file="$r/eos.json" \
  -Pmosaix_tracking_audit:output="$r/tracks.jsonl" -PMosaixTracking:MosaixCKF:Chi2CutOff=15 \
  -PMosaixMille:output="$r/mille" -PMosaixMille:versioned=1 \
  -PMosaixMille:acceptedTracksPerBatch=1000 mosaix-tf-ack:ipc://"$r/input"
```

The source above rejects status 1. For a dedicated warning simulation only,
also supply `-Ptelescope_zmq_source:allow_simulation_warning=1`. Start the
worker after ready.json and send the input as in the batch example.

```bash
python3 -B -m calibration.alignment.versioned_pede --mosaix --build build/step1 \
  --batches "$r/mille" --jobs "$r/mailbox/jobs" --tracks 1000
```

## Reviewing one completed fit

Use a trusted shell with access to the same run directory. Inspect the
printed digest, candidate.json, result.json, millepede.res and worker log.

```bash
python3 -B -m calibration.alignment.mosaix_approval --mailbox "$r/mailbox" \
  --batches "$r/mille" --parent 0 --batch 0
cat "$r/mailbox/jobs/v0-batch-0/result.json"
cat "$r/mailbox/jobs/v0-batch-0/millepede.res"
```

After review substitute the exact printed digest for REVIEWED_SHA256.

```bash
python3 -B -m calibration.alignment.mosaix_approval --mailbox "$r/mailbox" \
  --batches "$r/mille" --parent 0 --batch 0 --approve REVIEWED_SHA256
```

Status 1 additionally needs `--allow-simulation-warning` on that approval.
Repeat with parent 1 and a new digest for the second transition. A hard link
publishes one parent-N.json exclusively. The source rechecks identity,
review digest, receipt and fit evidence before scheduling a new immutable
snapshot for the TF being accepted. Translations are added to the previous
absolute sensor placements. DD4hep stays at the startup compact. The ACTS
context supplies the effective transform to the hit, tracking and Mille
paths. The reconstructed pixel starts from the double precision converter
position to avoid rounding twice.

### Monitoring contract

* The closed binary digest, fit_id, run ID and number, initial compact and
  configuration hashes, version, snapshot hash and batch ordinal travel
  with the receipt. The snapshot hash includes ordered absolute transforms.
  The worker adds hashes of the receipt and millepede.res when available.
  Older receipts lacking this provenance cannot enter the simulation mailbox.
* jobs/vN-batch-B/result.json is the immutable fit outcome, including failed
  or fitted_with_warnings. Its applied flag stays false. candidate.json
  records awaiting_approval. decision.json records approved. Timestamped
  stale and rejected attempts preserve earlier decisions.
* The source publishes mailbox/vN.json and active.json with the actual PID,
  first_sequence, applied_unix_ns, snapshot and parent hashes, estimates
  with errors, increment_mm and cumulative_mm in XYZ order. Snapshot zero
  is initialized on the first frame, when the run number becomes known.
  The active receipt at EOS is closed. A source rejection has its own
  rejection-N.json and quarantined input. No automatic quality gate,
  holdout validation, activation loop or rollback runs here.
* Read the source's applied snapshot as the authority for acceptance. A
  published approval without a subsequent frame may never take effect.

## Reproducible integration tests

Use fresh paths per execution. The replay driver starts EICrecon, sender
and worker, exercises malformed inputs in the isolated mailbox, and prints
a review digest at each boundary. It stages the review and waits for the
operator to issue the approval command above in another shell. Use each
run's own digest and include the simulation-only warning permission.
The sender pauses at 2400 and 4800 frames to control the comparison. The
receiver stays running. The production source never waits for approval.

```bash
python3 -B -u -m validation.check_mosaix_live --workers 1 --allow-simulation-warning \
  --output result/manual1
python3 -B -u -m validation.check_mosaix_live --workers 4 --allow-simulation-warning \
  --output result/manual4
python3 -B -m validation.evaluate_mosaix_live --one result/manual1 \
  --four result/manual4 --output result/manual-static
python3 -B -m unittest validation.test_mosaix_approval
```

Use the Step 3 combined 7200-primary input. The comparison checks the actual
per-version DD4hep and ACTS surface centers, static and dynamic tracking
fields, all selected record identities and equations across worker counts.
The static comparison uses the corresponding 2400-frame slice for each
version. Residuals are measured minus smoothed, rotated to global Y/Z in
µm. The pooled RMS and the RMS of the twelve layer-axis means cover all
resolved tracks. ACTS χ²/NDF uses the ratio of the sums of the stored fields.
Distinct frame slices cannot establish a quality improvement per iteration.

### SVT regression

Use a baseline module extracted from 54c6ce2. The regression tool replays
the same sealed files with both workers, including the historical six-track
outlier when the Step 5a receipts are available.

```bash
git show 54c6ce2:calibration/alignment/versioned_pede.py >result/baseline.py
python3 -B -m validation.compare_svt_batches --baseline result/baseline.py \
  --batches result/step5b/svt-stream/batches --output result/svt-compare
python3 -B -m validation.compare_svt_batches --baseline result/baseline.py \
  --batches result/step5a/svt-stream/batches --tracks 6 --output result/svt-six \
  --stems v0-batch-0 v1-batch-1148 v1-batch-2
```

### Reference run

Two processes in the same container (PID 33 for one thread and 32 for four)
each retained their PID from v0 through v2. Both had the same per-version
snapshots, decisions and decoded equations. Each correction used the first
1000 accepted tracks of the immediately preceding version. The final v2
fit was retained without approval. All fits had Pede status 1.

| Version | First TF | Resolved | Selected | Selected / resolved | Residual RMS µm | RMS of means µm | χ²/NDF |
|---|---:|---:|---:|---:|---:|---:|---:|
| v0 | 0 | 1782 | 1487 | 83.45% | 6.8123 | 2.0489 | 1.1710 |
| v1 | 2400 | 1750 | 1472 | 84.11% | 6.5620 | 0.2868 | 1.0895 |
| v2 | 4800 | 1778 | 1503 | 84.53% | 6.5517 | 0.3275 | 1.0844 |

The largest static center difference was 5.33e-15 mm and the largest
track residual difference was 5.88e-14 mm. The selected samples differ
by version. The larger RMS of means at v2 merits independent validation
before using a second correction outside the test.

The separate SVT replay used a predefined +0.005 mm Y mailbox fixture on
volume 272631839 at sequence 0. Of 14323 events, 14317 generated records.
Eleven of fourteen full batches fitted. Both worker versions rejected
batches 2, 7 and 9 for disagreement with the independent solver. The
historical v1-batch-1148 six-track failure reproduced on both versions.

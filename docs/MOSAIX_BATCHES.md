# Asynchronous MOSAIX Mille batches

Build MosaixMille and TelescopeMille with the [offline builds](MOSAIX_OFFLINE.md)
and TELESCOPE_BUILD_ZMQ_TRANSPORT enabled. The default MOSAIX mode still
produces v0.bin for offline fits. Set MosaixMille:versioned=1 for streaming.
Use one new output directory and one persistent job directory per run. Both
processes must see the same absolute paths. The filesystem needs hard links
and atomic rename within directories.

## Running in the pinned image

From /work, prepare the same environment in each shell. Use a fresh run
directory. The XML below is the combined reconstruction from Step 3.

```bash
b=/work/build/step1
r=/work/result/mosaix-live
mkdir -p "$r"
export LD_LIBRARY_PATH="/work/external/current/lib:$b:$LD_LIBRARY_PATH"
export JANA_PLUGIN_PATH="$b:$JANA_PLUGIN_PATH"
```

Start the independent worker. It can also start after the stream has ended.
Use --once to scan existing receipts once. Match --tracks to the writer.

```bash
python3 -B -m calibration.alignment.versioned_pede --mosaix \
  --build "$b" --batches "$r/mille" --jobs "$r/jobs" --tracks 1000 --timeout 120
```

Start EICrecon in another shell. The audit parameter can be omitted.
The known test transition is outside the input range.

```bash
LD_PRELOAD=/work/result/libalgorithms_tracking.so eicrecon \
  -Pplugins_to_ignore=default -Pnthreads=4 \
  -Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixTracking,MosaixMille \
  -Pdd4hep:xml_files=/work/result/step3/final/combined/reconstruction.xml \
  -Pacts:MaterialMap= -Pmosaix_seed_tracks=1 -PMosaixSplitting:eventAlignment=1 \
  -Ptelescope_zmq_source:alignment_first_sequence=7200 \
  -Ptelescope_zmq_source:alignment_volume=8528073 -Ptelescope_zmq_source:run_id=closure \
  -Ptelescope_zmq_source:ready_file="$r/ready.json" -Ptelescope_zmq_source:eos_file="$r/eos.json" \
  -Pmosaix_tracking_audit:output="$r/tracks.jsonl" -PMosaixTracking:MosaixCKF:Chi2CutOff=15 \
  -PMosaixMille:output="$r/mille" -PMosaixMille:versioned=1 \
  -PMosaixMille:acceptedTracksPerBatch=1000 mosaix-tf-ack:ipc://"$r/input"
```

After ready.json appears, send the saved frames from the same container.

```bash
"$b/streaming_zeromq/MosaixTimeframeSender" ipc://"$r/input" 42 <result/step3/final/input.jsonl
```

## Monitoring and recovery

* Read mille/vV.stats.json per version. The writer replaces this snapshot
  on event processing at approximately 50 ms intervals, batch boundaries and
  finish. At EOS remaining_tracks measures the shortfall of the last batch.
* A complete receipt vV-batch-B.complete.json marks pending work. Its events
  array has one entry per record in file order. Identify a selected track by
  run_number, tf_id, event_number and track_index. The latter two are the
  PhysicsEvent ID and index in MosaixAlignmentActsTracks. Version and input
  sequence come from the original assignment. Ordinals start at zero per
  version. Partial files are private. Incomplete receipts are never eligible.
* Prefer jobs/vV-batch-B/result.json over the immutable pending receipt.
  Read running, fitted, fitted_with_warnings or failed from status. Timestamps
  are Unix nanoseconds. pede_seconds uses a monotonic clock. Estimates and
  formal errors are in mm. Status 1 retains the warning. No result is applied.
* Atomic directory creation claims a job once across workers sharing the same
  jobs directory. Keep it on restart. An abruptly interrupted job can remain
  running or claimed without a result. Inspect its PID and logs before any
  manual recovery. There is no automatic retry or mailbox in MOSAIX mode.
  EICrecon does not wait for the worker. Budget disk space for retained files.
* Per-track writes and batch sealing are synchronous in the writer, including
  the count check. Normal-equation verification and Pede run independently.

## Reproduction

```bash
python3 -B -m validation.check_mosaix_batches --build build/step1 \
  --provider result/libalgorithms_tracking.so --step3 result/step3/final \
  --output result/batch-small --small
python3 -B -m validation.check_mosaix_batches --build build/step1 \
  --provider result/libalgorithms_tracking.so --step3 result/step3/final \
  --output result/batch-full
python3 -B -m unittest validation.test_mosaix_batches
```

The small fixture includes two PhysicsEvents in one frame, two tracks in
one event, and a predefined version boundary. The timeout replay uses the
first 1000 saved primaries. The full replay compares the decoded equations
by identity against the offline combined sample. concurrency.json counts
next-batch commits between child startup and the last observed live poll.
For timeout runs it counts all later commits after failure. Timing and batch
membership can vary with scheduling.

### Reference verification on the Step 3 combined input

Each replay produced 5294 resolved and 4407 selected tracks, with 664
outlier and 223 measurement-count rejections. Four complete files and
407 incomplete records were retained per replay. All 4407 keyed records
agreed exactly across worker counts and with the offline replay. Four tracks
changed batch membership. All eight fits returned status 1 (bad measurements),
rank 8, and matched the independent solution and formal errors.

| Batch | Records | 1 thread seconds | Next commits | 4 threads seconds | Next commits |
|---|---:|---:|---:|---:|---:|
| 0 | 1000 | 0.2890 | 204 | 0.1683 | 382 |
| 1 | 1000 | 0.3269 | 188 | 0.1653 | 405 |
| 2 | 1000 | 0.3009 | 146 | 0.1937 | 395 |
| 3 | 1000 | 0.2083 | 148 | 0.1539 | 0 |

The last four-thread commit preceded the final Pede start by 0.855 ms.
The 1 ms timeout run retained 620 records, including 519 after the first
failure. Two competing workers and a restart shared one job for the
three-track fixture. Pede reported insufficient measurements (status 2).

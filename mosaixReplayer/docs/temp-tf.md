# TempTF builder

Run from the repository root with Python 3 and pyzmq. The input is the
[existing MOSAIX observation export](../../docs/SIMULATION_TIMEFRAMES.md),
or the seven JSONL payloads captured as `.raw` by `opaque_replay receive`.
Use the public acquisition JSON or the export manifest as the source of
nominal frequencies, periods and counter widths. The builder reads only the
`acquisition` member of an export manifest. The observation directory and
acquisition metadata are sufficient to run the builder.

For a saved six-layer MXCR export and synchronization sidecar, build locally
first (the adapter validates the sidecar and MXCR digests and packet checksums):

```bash
python3 -m mosaixReplayer.temp_tf --mxcr "$export_dir" --output /tmp/temp-tf.json
```

Use a new output path. The file contains frames and explicitly unassigned
observations; it does not depend on the private sender schedule.

## Online prototype

The online builder advances per-source clocks, matches periodic anchors and
assigns each SYNC once its enclosing markers are known. It publishes TFs in
order and releases their board boundaries. Exact integer tolerance checks and
rational interpolation use the finite builder's timing rules. The saved-export
sender still reads the complete export before replay.

Plan for disk space in both the output directory and the system temporary
directory. Set `TMPDIR` before starting the builder and receiver to select a
local volume. Session-private SQLite files hold window and hit indexes,
observations for unresolved layers, pending MXCR pixels and receiver duplicate
identities. They grow with input and are removed on normal close. The builder
and receiver use 2 MiB and 1 MiB SQLite page caches respectively. Large frames,
unpublished board intervals and pending physics triggers still need RAM.
Monitor free disk space during a run. These disposable files cannot resume a
session after a crash.

Run these three commands from separate terminals with fresh output paths:

```bash
python3 -m mosaixReplayer.online_tf_zmq receive --output /tmp/online-tf.jsonl
```

```bash
python3 -m mosaixReplayer.online_tf_zmq build --output-dir /tmp/online-tf-builder \
  --timeout-ms 1000
```

```bash
python3 -m mosaixReplayer.online_replay --input "$export_dir" --interval-ms 1
```

The sender accepts the simulated MXCR export and `sync-observations.jsonl`.
It verifies the saved input through the existing MXCR synchronization adapter,
derives conservative readout-completion watermarks from that finite export,
and sends MXCR bytes and synchronization observations through one multiplexed
ZeroMQ connection. `--interval-ms 1` requests 1 kHz pacing; it does not
guarantee that the sender or receiver can sustain that rate. The default input
and output endpoints are `tcp://127.0.0.1:5568` and `tcp://127.0.0.1:5569`.
Each endpoint accepts one peer. Start the receiver before the builder, and the
builder before replay. The builder's input and output endpoints are adjustable
with `--input-endpoint` and `--output-endpoint`. The default I/O timeout is
60 seconds for the builder and receiver; adjust it with `--io-timeout-ms`
and `--timeout-ms` respectively.

The receiver prints a summary for each frame and writes canonical JSONL,
checking frame order, board boundaries, source roster, occupancy, hit identity,
per-frame SHA-256 and duplicated hit identifiers. Each frame is acknowledged
after it is written and flushed. Neither a flush nor the acknowledgement is
an fsync or a crash-recovery guarantee. Cross-session exactly-once delivery is
not provided.

Each source watermark is an inclusive frame index: it promises that the source
has sent all observations and MXCR packets affecting that frame and all earlier
frames, including windows crossing a boundary. Producer-supplied watermarks
are a contract, not independently provable by the receiver. The simulated
replay withholds a source's subsequent watermarks when an expected
12-tile window is incomplete. A pixel's MXCR packet must precede its sidecar
row, and the board closing marker must precede a watermark for that frame.
External producers can use `send_input` in `online_tf_zmq`; the existing
FileSink sender does not implement this protocol. The builder also waits for
enough periodic markers to interpolate closed window endpoints. The timeout
starts when the closing board marker arrives;
missing watermarks or unresolved clock alignment produce an explicitly
incomplete TF. At input EOS, remaining established TFs are flushed incomplete
if needed. Without two board markers there is no TF to publish.

The builder directory contains the received `layer*.mxcr`, the ordered
`input-journal.jsonl` (non-MXCR payloads are base64 encoded), normalized
`observations.jsonl`, and `audit.jsonl`. After a TF is published, potentially
late observations are journaled; hits subsequently assigned to a published
frame are recorded as `late_hit`. Previously published TFs are not resent,
and already published or identified late hits are suppressed in later TFs.
Classification of a candidate can require later markers or input EOS. The
journals are flushed but not fsynced and grow with the run; storage exhaustion
or transport errors abort the session.

For Python callers, pass `on_audit=callback` to `OnlineTFBuilder` and consume
`iter_ready(now_ms)` to stream results. Use `published_count` and
`boundary_count` for progress. Call `finish()` at EOS and `close()` in a
`finally` block. The convenience method `ready()` collects the pending batch
in a list. Without a callback, `finish()` collects the audit in a list.

### Performance checks

Run each size in a fresh process. The first two commands per size exercise
normalized observations without transport. The third uses the original local
TCP path with MXCR input, journals, per-frame acknowledgement and verified
JSONL output. It reports sustained throughput from the sender's start through
the last received TF. It exits nonzero below the requested rate, so run the
loop without shell `errexit`. The generator paces the last input at the end
of the target interval, so even a fast pipeline incurs final delivery latency.

```bash
python3 -m cProfile -s cumulative -m validation.benchmark_tf_builder 100
for n in 100 1000 10000; do
  python3 -m validation.benchmark_tf_builder "$n"
  python3 -m validation.benchmark_tf_builder "$n" --batch-size 100
  python3 -m validation.benchmark_online_temp_tf --frames "$n" --rate 1000
done
python3 -m unittest discover -s mosaixReplayer/tests -v
```

On macOS arm64 with Python 3.9.6 and pyzmq 27.3.0, the 100-TF baseline
(`fe09150`, watermark every TF) spent 1.271 of 1.357 profiled seconds in
`ready()` rebuilding all observations. Repeated marker matching took 0.794 s
within that time. The old path built 5,050 frame intervals to emit 100.
The incremental run took 0.040 s under cProfile for the measured loop.

The tables report single runs with six empty windows per TF. Each cell gives
**TF/s and peak process RSS in MiB**. RSS includes interpreter startup.
The TCP benchmark runs sender, builder and receiver in three threads.
Empty windows do not qualify detector traffic or sustained 1 kHz delivery.

| TF count | Builder before, watermark every 100 TF | Builder after, same cadence |
|---:|---:|---:|
| 100 | 1,783 / 23.6 | 3,047 / 22.2 |
| 1,000 | 724 / 52.1 | 2,681 / 24.1 |
| 10,000 | 59.4 / 333.4 | 2,433 / 24.0 |

The fixed 100-TF watermark interval allows a complete baseline comparison at
all sizes. It changes only the measurement driver. Normal operation retains
the producer's watermark cadence. The following runs advance every TF.

| TF count | Builder before | Builder after | TCP before | TCP after |
|---:|---:|---:|---:|---:|
| 100 | 143.7 / 23.9 | 2,966 / 20.1 | 81.7 / 26.0 | 269 / 23.9 |
| 1,000 | 12.1 / 48.0 | 2,844 / 21.6 | 10.2 / 57.7 | 311 / 23.2 |
| 10,000 | unmeasured | 2,862 / 21.6 | unmeasured | 299 / 23.8 |
| 100,000 | unmeasured | 2,765 / 21.6 | unmeasured | unmeasured |

The full per-TF baseline was limited to 1,000 because of quadratic rebuild
cost. With `--snapshot`, the driver publishes the first N−1 frames together
and times only the final TF. At 10,000 that took 2.370 s before and 1.34 ms
after. Snapshot peak RSS includes the deliberately large initial batch.
The 10,000-TF TCP run delivered all frames before EOS with 23.46 s maximum
delivery lag and 47.3 ms maximum interframe gap. The full pipeline remains
below 1 kHz.

To repeat the normalized comparison against the old code, run the same
driver in a temporary export of the baseline from the repository root.

```bash
baseline=$(mktemp -d)
git archive fe09150 | tar -x -C "$baseline"
cp validation/benchmark_tf_builder.py "$baseline/validation/"
(cd "$baseline" && for n in 100 1000 10000; do
  python3 -m validation.benchmark_tf_builder "$n" --batch-size 100
done)
```

## Finite-session observation sender

In one terminal, start the receiver:

```bash
python3 -m mosaixReplayer.temp_tf_zmq receive --output /tmp/temp-tf-received.json
```

In another terminal, build and send (set `export_dir` to the export directory):

```bash
python3 -m mosaixReplayer.temp_tf_zmq send \
  --input "$export_dir/observed" --acquisition "$export_dir/manifest.json" \
  --before-send /tmp/temp-tf-sent.json
cmp /tmp/temp-tf-sent.json /tmp/temp-tf-received.json
```

Use new output paths. Both commands print the TF count and SHA-256 of the
canonical JSON. The receiver parses the document and acknowledges its digest
after writing it. The sender verifies this digest. Both commands accept
`--endpoint` (default `tcp://127.0.0.1:5567`) and `--timeout-ms`.

## Build rules

- Consecutive observed board markers delimit half-open intervals in the board
  clock. Board physics triggers keep their raw counter, count and pattern.
  A missing intermediate board marker yields one incomplete interval with the
  observed bounds. A session with no observed startup marker or fewer than two
  board markers cannot establish TFs.
- The development acquisition provides a simultaneous startup marker. Sensor
  markers are matched to board markers using elapsed observed ticks, nominal
  frequencies and the relative clock error bound (`--clock-tolerance-ppm`,
  default 1000 ppm, with additional tick quantization allowance). A skipped
  sensor marker leaves a missing boundary for that layer. A layer with an
  unresolved startup or ambiguous clock alignment is retained as unassigned.
- Two successive SYNC observations with the expected counter step and period
  define a closed readout window. The TF containing its start owns the whole
  window, even when it crosses a TF boundary. Board-clock window endpoints are
  exact rational interpolations between matched markers, stored as
  `[numerator, denominator]`. An endpoint outside the aligned range is null.
  Pixel observations keep their tile, pixel coordinates, signal, counters and
  source sequence. The window is the timing interval for its pixels.
- The builder matches a pixel to the observed closing counter and window ID.
  Pixels listed after newer source clock progress are kept under `late_hits`
  in their original windows. An ordinary window crossing a TF boundary
  belongs to its original TF and does not by itself indicate delayed data.
  Windows or observations with unresolved ownership are stored in
  `unassigned`. Per-layer and board issues record incomplete coverage.
- `occupancy` is `nonempty` for a TF with pixels or board physics triggers,
  `empty` when coverage is complete and neither is present, and `unknown`
  when coverage is incomplete and neither is present. `completeness` and
  `has_late_data` are independent. An open window at the acquisition tail
  is retained with incomplete coverage.

`build_temp_tf(observations, acquisition)` is the decoder boundary.
`MXCRStreamDecoder` can parse fragmented MXCR bytes, and `SyncDecoder`
can join decoded packets with sidecar observations in per-source sequence
order. A referenced packet must be supplied before its pixel observation.
The finite-session `temp_tf_zmq` command collects all observations before
sending and is separate from the online prototype above. Clock unwrapping
assumes forward progress within the documented half-range
and step bounds (two expected board periods or two SYNC periods). An
unannounced reset that mimics normal progress or a valid wrap is ambiguous in
this observation format. Hardware-specific clock and reset handling belongs to
the decoder/acquisition contract.

```bash
python3 -m unittest mosaixReplayer.tests.test_temp_tf -v
```

# TempTF builder

For online six-layer input to EICrecon, use the [parent Timeslice runbook](eicrecon-parent.md).
The JSON receiver below is the standalone diagnostic path.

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
observations for unresolved layers, pending MXCR pixels beyond the first
256 in memory and receiver duplicate identities. They grow with input and
are removed on normal close. The builder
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
after it is written and flushed. The builder checks acknowledgements in
order and drains them before EOS. It allows up to four outstanding frames
by default. Use `build --in-flight 1` for synchronous acknowledgement
or choose a limit from 1 through 8. Neither a flush nor the acknowledgement is
an fsync or a crash-recovery guarantee. Cross-session exactly-once delivery is
not provided.

Use the updated builder with the saved-export sender. It packs ordered
events through each board watermark with a limit of 256 events and 1 MiB.
Each batch has one SHA-256 header and a sequence of big-endian
`!BBI` headers (kind index in mxcr/sync/watermark order, source index in
`SOURCES`, byte length) followed individually by the original event bytes.
A full-size event that cannot fit with its header travels alone. The
journal stores the whole batch in base64, including MXCR data. Raw layer
files are also preserved. Publication and timeout checks run between
events, even inside a batch.

`send_input` defaults to individual messages for existing producers. Use
`batch=True` only when the generator yields a board watermark last in
each group before waiting for more input. Otherwise a partial batch can
stay buffered until more events arrive or the generator ends.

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

Run each case in a fresh process from the repository root. Use a local
temporary volume with space for raw input, journals, indexes and output.
The normalized test advances all seven watermarks every TF. The TCP driver
sends 12 DATA packets per layer and one SYNC window per layer per TF. It
checks order, completeness, occupancy, delivery before input EOS and saved
frame count. Add `--hits` to send and check one pixel per layer.

```bash
python3 -m unittest discover -s mosaixReplayer/tests -v
python3 -m cProfile -s cumulative -m validation.benchmark_tf_builder 1000
python3 -m validation.benchmark_online_temp_tf --frames 500 --profile /tmp/builder.prof --min-hz 0
python3 -c 'import pstats; pstats.Stats("/tmp/builder.prof").strip_dirs().sort_stats("cumulative").print_stats(25)'
for n in 100 1000 10000; do
  for run in 1 2 3; do python3 -m validation.benchmark_tf_builder "$n"; done
  python3 -m validation.benchmark_online_temp_tf --frames "$n" --separate-builder --rate 1100 --min-hz 1000
done
```

The TCP test uses a separate builder process to overlap processing with the
sender and receiver. Omitting `--separate-builder` runs all three in Python
threads. `--rate` sets the input pace. `--min-hz` sets the pass threshold and
defaults to the input rate. The last input is scheduled at N/rate, so the
sustained rate includes a final delivery delay. A 1,100 Hz input gives a
1,000 Hz test margin. Inspect maximum delivery lag and interframe gap as
well as throughput. Profiling uses builder thread CPU time and adds overhead.

To repeat the comparison with the incremental builder at `4b23acc`, copy the
same driver to a fresh checkout and select the original input protocol.
Below-target runs exit nonzero. Run without shell errexit.

```bash
baseline=$(mktemp -d)
git archive 4b23acc mosaixReplayer simulation validation geometry research_common.py | tar -x -C "$baseline"
cp validation/benchmark_online_temp_tf.py "$baseline/validation/"
(cd "$baseline" && for n in 100 1000 10000; do
  for run in 1 2 3; do python3 -m validation.benchmark_tf_builder "$n"; done
  python3 -m validation.benchmark_online_temp_tf --frames "$n" --separate-builder --legacy --rate 1100 --min-hz 1000
done)
```

#### Measurements on macOS arm64, Python 3.9.6 and pyzmq 27.3.0

The original `fe09150` rebuilt 5,050 intervals for 100 publications.
The starting revision for this comparison (`4b23acc`) already processed
observations incrementally. Its normalized 1,000-TF profile used 115,061
SQLite execute calls (0.176 of 0.417 s). Keeping one pending marker per
layer in memory and inserting already aligned SYNCs directly reduced that
to 67,025 with the direct next-boundary and first-SYNC checks. The
saved-export sender separately scanned all anchors per layer per TF. It now advances a cursor and uses binary search for crossing
windows. In a single-layer check with 2,000 consecutive TFs and one
anchor per boundary, the full scan took 171 ms of process CPU time and
the cursor took 0.78 ms with identical selections. The synthetic TCP
driver generates events directly and excludes saved-export preparation
and cursor lookup.

The 500-TF baseline builder CPU profile spent 0.411 of 1.647 s in MXCR
parsing, 0.224 s in canonical JSON encoding and 0.216 s in transport receive.
There were 13,524 receives. Batching amortizes input framing and journaling.
Verified empty packets advance their ordinal without constructing record
objects. Hit packets retain checksum verification.

Empty windows with one watermark per source per TF. TCP results are
single runs. Normalized results use medians of three runs per size. Each cell
reports **TF/s / peak builder RSS in MiB** including interpreter startup.
TCP throughput covers the sender start through final verified delivery.
The sender and receiver share a separate process (`peak_mib`, 22–25 MiB).
Use `builder_peak_mib` for the TCP builder.

| TF count | Normalized before | Normalized after | TCP before | TCP after |
|---:|---:|---:|---:|---:|
| 100 | 2,925 / 20.0 | 4,039 / 20.2 | 267 / 23.0 | 994 / 23.1 |
| 1,000 | 3,072 / 21.6 | 2,974 / 21.7 | 360 / 24.5 | 915 / 24.3 |
| 10,000 | 3,052 / 21.5 | 3,217 / 21.7 | 345 / 22.4 | 1,098 / 24.1 |

At 10,000 TF the maximum delivery lag fell from 19.85 s to 424 ms.
The maximum interframe gap was 30.2 ms after the change. These tests
measure average throughput. They do not establish a 1 ms delivery deadline
or qualify actual detector traffic.

A 100,000-TF empty run at 1,010 Hz input sustained 1,009.98 TF/s with
24.4 MiB peak builder RSS. It delivered all frames before EOS across
32-bit timestamp and 16-bit counter wraps. Maximum sender and delivery
lags reached 1.11 and 1.41 s respectively, with a 136 ms maximum gap.
The run caught up by the last frame. A 1 kHz average still leaves
substantial short-term jitter.

With one hit per layer, the separate builder sustained 863, 827 and
819 TF/s at 100, 1,000 and 10,000 TF respectively (23.6, 25.5 and
25.7 MiB peak builder RSS). At 10,000 TF the delivery lag reached 3.12 s.
This workload exceeds the measured capacity at 1 kHz. The single-process
three-thread empty test at 1,000 Hz input improved from 341 to 784 TF/s
at 10,000 TF (24.2 to 25.5 MiB peak process RSS). Use separate processes
for continuous testing. CPU contention and disk stalls affect these results.

```bash
python3 -m validation.benchmark_online_temp_tf --separate-builder --hits --frames 10000 --rate 1100 --min-hz 1000
python3 -m validation.benchmark_online_temp_tf --separate-builder --frames 100000 --rate 1010 --min-hz 1000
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

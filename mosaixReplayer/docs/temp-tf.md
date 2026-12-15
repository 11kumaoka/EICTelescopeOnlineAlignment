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

The online implementation is a development prototype, not a 1 kHz or
unbounded-duration production implementation. It retains and reprocesses
the observation history. The saved-export sender also reads the complete
export before starting replay; it is not a hardware acquisition sender.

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

Run a paced six-layer empty-window throughput measurement with:

```bash
python3 -m validation.benchmark_online_temp_tf --frames 1000 --rate 1000
```

The command reports measured receive rate, interframe gaps and sender lag,
and exits unsuccessfully if the requested average rate is not met. The test
uses simulated empty windows; it is not a detector-rate qualification.
A 1,000-frame test in the pinned linux/amd64 container received all frames
before input EOS at 7.36 TF/s sustained, not 1 kHz. The maximum measured
delivery lag was 134.8 seconds and the maximum interframe gap was 388 ms.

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

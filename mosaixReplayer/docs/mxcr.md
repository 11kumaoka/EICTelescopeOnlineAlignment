# MXCRAW01 v2 Decoder

For six-layer simulation encoding and ZeroMQ replay with these record layouts,
see the [mixed MXCR run guide](../../docs/MOSAIX_BEAMTEST_REPLAYER.md#mixed-mxcr-replay-with-in-band-observations).

## Run 540 DATA profile

The measured input was `run540_head1500M.mxcr` (1,500,000,000 bytes), chip
`BAM16_L1W11_S5`, index 0, acquired in continuous payload mode at 40 MHz with
1,000 cycles/window. Metadata reports `v2.4.3-1136-g62b963fa-dirty`.
The downloaded handoff's standard-library `extract_mxcr_prefix.py` copied the
original file header and first 5,000 complete DATA records to
`result/mxcr_run540_prefix_01/sample.mxcr`. The extraction preserved the original
bytes through exclusive offset 150,651 and stopped at the requested count.

- Prefix SHA-256 `0aea6702ad0094bab0ef2fa51d88d49bf4dba21bcdfa95e3ee953afcd2d7713a`.
- Uninterpreted tail [150651, 1500000000) SHA-256 `597d1fd8118c11a737774ded167be345df06b01ac808e51f94f10c7647965ee3`.
- Header 583 bytes (48 fixed + 535 JSON). The saved JSON bytes give CRC32
  `8c55670f`. UUID byte order matches the metadata UUID in this sample.
- 4,989 empty records, 11 hit packets and 12 pixels. The actual record at
  offset `0xe1d` matched the handoff's independent 36-byte example. All 12
  decoded positions matched the handoff table in order.

```bash
python3 -B -m unittest mosaixReplayer.tests.test_mxcr -v
bash environment/run.sh python3 -B -m mosaixReplayer.mxcr result/mxcr_run540_prefix_01/sample.mxcr
```

The fixed header is little-endian `<8sHHIIIQ16s`. The reader preserves extra
header bytes and reports their length. DATA (kind 1) uses `<HHIIIIII` followed
by twice the declared word count in bytes. Wrapper fields are retained as
unsigned raw integers. In this profile the low 16 info bits give the local
window, tag is `16 × GTA + 1`, and the chip word's 8-bit window matches the
low 8 wrapper bits. GTA and UTA are checked against the tile address. A
single `0xExxx` word denotes EMPTY_INTEGRATION_WINDOW. Hit words are checked
against Region widths 38/38/40/40 and rows 0–443.

Parsing stops with the failing offset at an unknown kind or incomplete
record. Record-boundary EOF confirms the end of the supplied bytes.
Packet Checksum bytes are retained as `not_checked` by default.
`--verify-checksum` checks hit packets in the empirical Run 540 profile and
rejects nonzero TRU status, which was outside the measured checksum sample.
The high info bits, field and sequence scope, hardware mapping and hardware
readout completion remain unverified. The test fixture in
`tests/test_mxcr.py` reconstructs the fixed byte example from the handoff.
Measured files and extraction receipts are local under ignored `result/`.

## Packet Checksum in the measured profile

The low eight bits of the tile trailer hold the Packet Checksum. The
[SVT Fiber Aggregation word table, slide 6](https://indico.bnl.gov/event/30532/contributions/118678/attachments/67569/116116/20260121_MVTX_Fiber_Aggregation.pdf#page=6)
identifies the field. The calculation below was established by comparing
against measured packets.

For packets with TRU status zero, XOR the 16-bit tile header, every Region
header and every pixel word. Checksum bit `i` is the XOR of bits `2i` and
`2i+1` in that accumulator, with `i` from 0 through 7. The tile trailer and
the MXCR wrapper are excluded. The accumulator starts at zero for each
packet. The resulting byte matched all 929 hit packets (1,111 pixels),
including eight multi-Region packets, in the 480,072-record Run 540 DATA
prefix. This rule also reproduces the supplied fixed examples `0x75` and
`0x01`. Nonzero TRU status and other acquisition profiles remain unverified.

```bash
python3 -B -m mosaixReplayer.mxcr result/mxcr_run540_benchmark_02/sample.mxcr \
  --verify-checksum --pixel-limit 0
```

## Mixed-record capture from 2026-12-17

### Direct observations

The full `plane0_20261217_104918.mxcr` capture has SHA-256
`526a2375e417b2c2258e5c058dac519101f22082cc4bbac24821a8f3b3c0eda6`.
The MXCRAW01 v2 header is 634 bytes, including 586 JSON bytes. Metadata
reports 12 tiles, a 40 MHz clock, 2,000 cycles per SYNC, a READOUT_STATUS
interval of 240 windows, `CONTINUOUS` trigger mode and `payload` acquisition
mode. The timing derived from metadata is 25 ns per tick and 50 µs per window.
Run 540 used 1,000 cycles at 40 MHz, giving 25 µs per window.

| Result | Count |
| --- | ---: |
| All records | 552,558 |
| DATA | 458,396 |
| TRIGGER | 51,172 |
| HEARTBEAT | 42 |
| READOUT_STATUS | 42,948 |
| Explicit Empty Window packets | 0 |
| Pixels | 467,166 |
| Verified hit Packet Checksums | 458,396 |
| EOF offset | 18,925,828 |

All DATA tags equal `16 * GTA` in this capture. The Run 540 checksum rule
matched every hit trailer. All Trigger IDs from 1 through 51,172 appeared once.
All Trigger windows matched `(SYNC index - 1) & 0xffff`, with 11 crossings of
the 16-bit boundary. There were 1,054 windows with more than one Trigger.
For 753 DATA records the wrapper Window16 was one less, modulo 65,536, than
the most recent preceding Trigger in file order. The Decoder retains that
order. Trigger intervals derived from the SYNC and sub-window fields averaged
696.987 µs with a median of 487 µs. Sub-window ticks spanned 0–1,999. All 41
consecutive HEARTBEAT SYNC differences were 20,000, corresponding to 1 s with
this capture's timing.

### Record layouts and field interpretation

All layouts are little-endian. Offsets and lengths refer to bytes on disk.
The field names describe how the values are used in the observed profile.

| Kind | Layout | Interpretation |
| --- | --- | --- |
| 1 DATA | `<HHIIIIII` + 2 bytes per word | The wrapper supplies the low-16-bit window, tile and tag. The chip words provide Regions, pixel coordinates and checksum as in Run 540. |
| 2 TRIGGER | `<HHIQI` (20 bytes) | Kind, Window16, Trigger ID, SYNC index, sub-window tick. Local absolute window is SYNC index minus 1. |
| 3 HEARTBEAT | `<HHIQ` (16 bytes) | Kind and three raw fields. The 32-bit and 64-bit fields are consistent with a Trigger counter and SYNC index, respectively. |
| 4 READOUT_STATUS | `<HHIIIIII` + 2 bytes per word | The observed payloads all have two words. Their low bytes encode Window16, with word 0 supplying the higher byte. |

For example, the first Trigger has ID 1, Window16 56,008, SYNC index
121,545, local absolute window 121,544 and sub-window tick 708.
A READOUT_STATUS payload `00 9c f0 f0` contains words `0x9c00` and `0xf0f0`,
giving Window16 `0x00f0`. The Decoder checks both the Trigger and status
window relations against their wrappers. It keeps the status words intact.

### Decoder API and reproduction

- `read_header(stream)` retains the v2 header and JSON bytes. The returned
  `Header` exposes `clock_hz`, `sync_interval_cycles`, `tick_seconds` and
  `window_seconds`. Timing properties return `None` when required metadata
  is missing.
- `iter_records(stream)` starts after the header and yields `Record` (DATA),
  `TriggerRecord`, `HeartbeatRecord` and `ReadoutStatusRecord` in file
  order. Every record exposes `offset`, `raw` and `kind`. DATA and status
  also expose the original wrapper fields and 16-bit words.
- `decode(record, profile='plane0-20261217', verify_checksum=True)` decodes
  a DATA record using the capture's tag convention. The default
  `profile='run540'` requires `16 * GTA + 1` and remains compatible with
  existing simulation output. `records(stream)` remains the strict DATA-only
  iterator used by existing consumers.
- Unknown kinds, incomplete records and inconsistent window fields fail
  with the starting file offset. A requested checksum verification fails at
  the DATA record offset when the checksum is invalid.

Keep the capture outside Git. To reproduce from a copy in an ignored result
directory using the fixed runtime:

```bash
r=$(mktemp -d result/mxcr_decode.XXXXXX)
cp "$HOME/Downloads/plane0_20261217_104918.mxcr" "$r/plane0.mxcr"
shasum -a 256 "$r/plane0.mxcr"
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
bash environment/run.sh python3 -B -m mosaixReplayer.mxcr "$r/plane0.mxcr" \
  --profile plane0-20261217 --verify-checksum --pixel-limit 0 > "$r/plane0.json"
bash environment/run.sh python3 -B -m unittest mosaixReplayer.tests.test_mxcr -v
```

### Open hardware questions

The Trigger classification, the effective bit widths of the hardware
counters and their behavior across hardware resets are unresolved. The
integer sizes in the layouts are storage widths. The meaning of the
16-bit HEARTBEAT field and the remaining READOUT_STATUS bits is also
unresolved. READOUT_STATUS is decoded as an observation. Its use as a
readout-completion signal remains unverified. The capture has no explicit
Empty Window packet, so coverage for such packets comes from the Run 540
measurement and synthetic fixtures.

## Six-layer capture, 2026-12-17 19:32:54

The six files were scanned in full from their original location on macOS;
no measured bytes are committed. Metadata declares 40 MHz and 2,000 cycles
per window. The configured GTA sets match the observed DATA tile sets:

| Plane | Configured GTA | DATA | Empty DATA | TRIGGER | HEARTBEAT | READOUT_STATUS |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 0–11 | 9,371,112 | 8,962,389 | 52,924 | 39 | 39,048 |
| 1 | 0–3, 5–11 | 8,587,810 | 8,539,184 | 52,924 | 39 | 39,028 |
| 2 | 0–11 | 9,366,480 | 8,889,649 | 52,924 | 39 | 39,024 |
| 3 | 0–11 | 9,372,552 | 9,292,744 | 52,924 | 39 | 39,062 |
| 4 | 0–4, 6–11 | 8,589,273 | 8,464,396 | 52,924 | 39 | 39,039 |
| 5 | 0–4, 6–7, 9–11 | 7,808,640 | 6,908,967 | 52,924 | 39 | 39,031 |

Across all layers 51,057,329 of 53,095,867 DATA packets (96.16065%) are
empty. All 52,924 Trigger IDs occur once, in order 1–52,924, in each layer;
the SHA-256 of their ordered little-endian uint32 encodings is
`b129f9839945cc7be481546a6efbf06afeba53aabc26691618cb64a87a074e11`
for each. Trigger intervals range from 23,998 to 24,003 ticks (approximately
600 µs). All 38 heartbeat SYNC differences per plane are 20,000 windows
(1 s). Every zero-TRU-status hit packet passed the empirical checksum.

Plane 3 has four and plane 5 has thirteen per-tile DATA/READOUT_STATUS
window transitions flagged as backward or ambiguous. Plane 5 also has 19
packets with nonzero TRU status (13 empty and six hit packets); the checksum
of those six hits remains **unchecked**, not verified. These observations
are not proof of hardware failure or of readout completion. Determining the
TRU bits, counter widths, reordering and reset behavior is future work.
The pinned EIC Docker replay regression passed 88 tests. Full plane 0 and
plane 5 scans in that image, using read-only input mounts, matched the macOS
summaries; plane 5's anomaly JSONL also matched byte-for-byte.

### Audit and reproduction

`Header.configured_tiles` converts metadata UTA addresses to GTA, preserving
order. Absent metadata returns `None`; invalid or duplicate addresses fail.
Configured does not mean proven operational. The separate audit compares the
configured and observed addresses, validates the four record types, verifies
zero-status hit checksums and writes every anomaly with its file offset:

```bash
mkdir -p result/mxcr_real_audit
python3 -B -m mosaixReplayer.mxcr_audit \
  "$HOME/Downloads/MOSAIX_20261217_193254/plane5_20261217_193254.mxcr" \
  --profile plane0-20261217 \
  --anomalies result/mxcr_real_audit/plane5.jsonl \
  > result/mxcr_real_audit/plane5-summary.json
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests -v
```

The anomaly file must not already exist. A structural parse error exits
nonzero, and any partial JSONL is not a completed audit. Exit zero means the
scan reached a record boundary at EOF, not that data quality is good: inspect
`quality` and `anomalies` in the summary and retain the JSONL. The audit
requires explicit tile metadata and profile; it does not change the default
Run 540 decoder or simulation output. Its per-kind, per-tile 16-bit window
check flags modular differences of at least 32,768; it cannot distinguish
reordering, reset, wrap or long gaps, and smaller aliased gaps are not
detectable by this check. READOUT_STATUS fields other than the existing
window relation remain uninterpreted; EOF does not prove hardware readout
completion.

## FileSink pilot

The adapter targets the uncompressed, single-message input of nestdaq-user-impl
FileSink at `3dd6b69f9b3c37eaa6b97f11c11d0b659c5ab064` with
FairMQ 1.10.0 (`dcea48fcee9217992b0f304ab1691f9996ce60e3`). These are the
revisions pinned by test-beam-sandbox at
`319c599c406967ad348dfb684796345a29ea15ba` with nestDAQ
`eda728718362cc0ee169bea9b111ffc3fda7ca6b`.

The source table binds logical layer, chip name, file and sender endpoint.
`configs/mxcr_run540_one.json` selects logical layer 0.
`configs/mxcr_run540_six.json` selects layers 0–5 on ports 28120–28125.
These addresses and layers are pilot assignments. The six-source config copies
one chip's input to six independent channels. It establishes transport fan-out
only. Each layer has a separate FileSink and output path, so no STF header, FEM
identifier or TF ID is required or added. No board channel is opened.

Run the following commands in a Linux environment with the pinned FileSink
binary and Python with pyzmq. For separate Docker containers, mount the same
checkout as /work in both and join the sender to the sink container's network
namespace (`--network container:NAME`) so the loopback address is shared.

```bash
cfg=mosaixReplayer/configs/mxcr_run540_one.json
out=result/mxcr_filesink_one_NEW
python3 -B -m mosaixReplayer.mxcr_filesink capture "$cfg" "$out" --binary /opt/nestdaq/bin/FileSink &
sink=$!
while [ ! -f "$out/ready" ]; do
  kill -0 "$sink" 2>/dev/null || { wait "$sink"; exit 1; }
  sleep 0.05
done
python3 -B -m mosaixReplayer.mxcr_filesink send "$cfg" --data-only
wait "$sink"
cmp result/mxcr_run540_prefix_01/sample.mxcr "$out/layer0.mxcr"
```

To reproduce the standalone FileSink image, use the pinned test-beam-sandbox
checkout. Build the sandbox base, then use the upstream NestDAQ Dockerfile
through its FileSink build step. This uses the upstream FileSink and FairMQ
sources and omits the session and GUI image layers.

```bash
git clone https://github.com/BongHwi/test-beam-sandbox.git
cd test-beam-sandbox
git checkout --detach 319c599c406967ad348dfb684796345a29ea15ba
source scripts/lib/native_arch.sh
base=local/mosaix-replay-validation-base:native
docker build --platform "$NATIVE_PLATFORM" --target full \
  --build-arg "ROOT_IMAGE=$NATIVE_ROOT_IMAGE" --build-arg "TARGETARCH=$NATIVE_ARCH" \
  -f docker/base/Dockerfile -t "$base" .
awk '/^RUN .*build.sh filesink / {print; exit} {print}' docker/nestdaq/Dockerfile |
  docker build --platform "$NATIVE_PLATFORM" --build-arg "BASE_IMAGE=$base" \
    --build-arg "TARGETARCH=$NATIVE_ARCH" -f - -t local/mosaix-filesink:native .
```

Return to this repository before running the pilot.

For an image that contains the pinned FileSink build, the repository also supplies
a Docker runner that starts the sink and sender in the same network namespace:

```bash
bash validation/run_mxcr_filesink_docker.sh local/mosaix-filesink:native one result/mxcr_filesink_one_NEW
bash validation/run_mxcr_filesink_docker.sh local/mosaix-filesink:native six result/mxcr_filesink_six_NEW
```

Use the six-source config and a fresh output for the fan-out check. For a
longer measured prefix, pass a custom source JSON in place of one or six.
Paths within the JSON are resolved beside that file. The capture
command waits for FileSink to create each 304-byte header before declaring
READY. The sender waits for writable PUSH peers and sends the full file in
single-part messages, including the original header and JSON. Chunks can split
DATA records and have no relationship to TF boundaries. PUSH HWM and send
timeouts bound backpressure. `--data-only` prevalidates every record; omit it
for opaque replay after file-header validation.

EOF is the sender's local end of input. Nothing is appended to MXCR. The sender
receipt records only the bytes it enqueued. Capture waits until every sink has
written the expected body size using unbuffered output, then sends SIGINT to
FairMQ for graceful STOP. This order matters because FileSink discards messages
received during PostRun. Capture waits for each process to finish, checks the
v1 FILESNK/FILETRL envelopes, compares the body against the input and publishes
the recovered MXCR and receipt. `restore SINK_DAT ORIGINAL_MXCR OUTPUT_MXCR`
can repeat the comparison independently. Transport drain and restored-byte
equality describe storage, while chip readout completion remains unknown.

## ROOT-derived DATA export

```bash
r=result/mosaix_chain_01/short-response
out=result/mxcr_hit_validation_NEW
bash environment/run.sh python3 -B -m mosaixReplayer.mxcr_export \
  --input "$r/digitized_timeframes.root" --timing "$r/timing_config.json" \
  --profile mosaixReplayer/configs/mxcr_simulation.json --output "$out"
bash environment/run.sh python3 -B -m validation.check_mxcr_root_export \
  "$r/digitized_timeframes.root" "$r/timing_config.json" mosaixReplayer/configs/mxcr_simulation.json "$out"
```

Inputs are MOSAIX window response ROOT and its exact timing snapshot. The exporter
uses physical window identity and emitted CellIDs from the response, and
enumerates complete windows from the six clock timelines. For the selected
model it writes one DATA per tile per complete window. The simulated chips
have distinct identities and a logical tile → GTA identity permutation.
The wrapper uses info high=1, field=1, flags=0, sequence starting at 0 and
incrementing per layer/file modulo 256. These are simulation assumptions.
The file retains finite window counters and a simulation creation timestamp.
Exact scheduling times, offsets and hashes stay in a separate sender index.
To replay scheduled output, add endpoint/method to each source row in a copy of
the manifest beside the original manifest and use it as the sender config.
The sender verifies file and index digests, full byte coverage and nondecreasing
time, and supports `--speed` for indexed playback.

The all-empty ROOT produced 2,400 empty records for layer 0 and 2,388 for each
other layer, matching complete windows after partial endpoints were excluded.
For hit-bearing ROOT, the exporter groups integrated pixels by tile and
Region and writes each packet with the empirically verified checksum. It
writes an empty DATA record for each tile without an emitted signal.
The comparison command verifies the checksum, layer metadata, tile coverage,
finite counters, emitted ROOT pixel coordinates, and empty tiles and windows.
The existing periodic-trigger model and independent clocks remain in place;
this DATA export emits no unsupported TRIGGER, HEARTBEAT, status or board
records. Simulation tile orientation and the produced metadata have no
independent hardware compatibility verification yet.

### Hit-bearing ROOT validation

The short response ROOT produced 13 hit packets with 13 pixels across all
six layers. For a multi-pixel case, the same Geant4 transport ROOT was composed
with five entries (`3, 5, 20, 4, 24`) arriving together at 1,010,000,000 ps
within a run of five 1 ms TFs, then processed with the standard MOSAIX window
response and timing profiles. The six output files matched all 30 emitted
ROOT pixels by layer, tile, row, column and physical window. Each layer had
two multi-hit, multi-Region packets. Across 1,195 complete layer windows,
1,189 had no hits. Across 14,340 tile DATA records, 14,328 were empty. Strict
checksum verification passed for every generated hit packet.

Local files are in `result/mxcr_hit_validation_01/multi-export/`. The
inputs and receipts in the parent directory include `multi-arrival.json`,
`multi-response/digitized_timeframes.root`, `root-multi-comparison.json`
and `run540-checksum.json`. This validates the simulation profile against
ROOT content and the checksum against measured data. Real hardware mapping,
other TRU status values and full hardware interoperability remain unverified.

## Local verification checkpoints

The pinned EIC Docker Replay suite passed 42 tests. The measured DATA prefix
was decoded on macOS and in the pinned EIC Docker image. Independently, one and six loopback PULL test clients received all
150,651 bytes per source in order, verified against the measured SHA-256.
These PULL clients were test harnesses. The sender was unpaced, with 64 KiB
messages and HWM 8. End-to-end harness time, including the sender's DATA scan,
was 0.254 s for one source and 1.368 s for six; the slowest send loop took
4.5 and 24 ms respectively. These small-prefix diagnostics do not measure
sustained rate or FileSink performance. In separate fixed-container PULL
checks, a stalled receiver and a receiver disconnect after the first message
both caused a send timeout with HWM 1. A longer 100,000-record measured
prefix (3,001,755 bytes) was extracted and independently scanned for the
FileSink benchmark.

### Real FileSink results

The standalone linux/arm64 FileSink image was built from the pinned sandbox
revisions above. Its local image ID was
`sha256:6f78962e35648a886596abd380dbe01a4f3006b5dcb79d4e0ba6004c25c4625c`.
The linux/amd64 sender used the pinned EIC Docker image in the shared loopback
namespace, unpaced, with 64 KiB chunks and a send HWM of 8. All restored measured
files were independently compared byte for byte to their input and to the
body of the corresponding FileSink envelope. FileSink logged graceful STOP
after the complete body had arrived.

| Measured input | Sources | Records per source | Total MXCR body bytes | READY to drain | Slowest sender enqueue loop |
| --- | ---: | ---: | ---: | ---: | ---: |
| Run 540 prefix | 1 | 5,000 | 150,651 | 7.419 s | 15.13 ms |
| Run 540 prefix | 6 | 5,000 | 903,906 | 2.560 s | 5.89 ms |
| Run 540 longer prefix | 6 | 100,000 | 18,010,530 | 4.692 s | 100.55 ms |

Each short-prefix copy matched the SHA-256 above. Each longer-prefix copy
matched `fce9ca4b89202d94679d627299cc371a3860613064b7b2cdd78f51d126a05108`.
READY-to-drain time includes sender container startup and DATA validation.
The longer-prefix run averaged 3.84 MB/s over that interval. Enqueue time
measures only the sender loop. These are short local tests of a single
measured stream duplicated across six channels. Sustained rate, physical
six-layer synchronization and receiver latency are outside these measurements.

A follow-up requested 1,000,000 records from the original Run 540 file.
The extractor stopped at file offset 14,408,697 before the first unsupported
record (kind `3`). It preserved 480,072 complete DATA records, including
479,143 empty and 929 hit records, with SHA-256
`6a5cabb6f7a61dad61f1411eae8bb404c973a434d798a9c32f96a384cdfe19d0`.
No semantics or length were assigned to kind `3`. All six exact copies of
this bounded prefix passed the real FileSink round trip. The aggregate
86,452,182 bytes drained in 16.068 s from READY (5.38 MB/s including container
startup and DATA validation). The slowest sender loop took 135.85 ms to
enqueue its input. Local artifacts are in `result/mxcr_run540_benchmark_02/`
and `result/mxcr_filesink_benchmark_02/`.

The original 1,500,000,000-byte file was also mounted read-only into the
sender and FileSink containers for a one-source opaque replay, including all
bytes after the kind `3` boundary. The sender checked the file header, sent
1,431 chunks (up to 1 MiB) and enqueued the payload in 16.330 s. FileSink
drained in 40.762 s from READY (36.80 MB/s including sender startup and
input hashing), wrote 1,431 messages, and closed normally. Independent
`cmp` confirmed the restored file equals the original, with SHA-256
`f1a950b085551fdd66c50859a6dcdcfcf5be897a3fff726ebbb258100175b002`.
The result establishes opaque transport and storage across the unsupported
record boundary. The replay does not decode those records or establish
hardware run completeness. Logs and receipts are in
`result/mxcr_run540_opaque_01/`.

A negative real-FileSink test sent the measured 5,000-record prefix minus
its last byte. The sender closed after 150,650 bytes while capture expected
150,651. FileSink preserved every transmitted byte. Capture timed out after
25 s waiting for the final byte and exited with status 1 without publishing
a restored MXCR or success receipt. Local logs and the incomplete FileSink
file are in `result/mxcr_filesink_late_cutoff_01/`.

The ROOT-generated test used six distinct empty MXCR files and their
exported sender schedules. All six passed structural DATA validation, ran
through the real FileSink instances, and matched the original generated files
byte for byte after restoration. The inputs held 2,400 empty records on layer
0 and 2,388 on each other layer, for 14,340 records and 433,494 MXCR body
bytes. The export and sink receipts are in ignored `result/mxcr_sim_empty_02/`
and `result/mxcr_filesink_root_empty_02/`. This validates the generated empty
data path through the pinned sink. The hit-bearing export above was checked
by file readback.

The Docker runner accepts an optional fourth argument, replay speed. The
speed check used the six ROOT-derived empty files with a private test index
whose timestamps were scaled from 5 ms to a 1 s schedule. At 0.5× and 2×,
the slowest sender elapsed times were 2.013 s and 0.517 s respectively.
Both trials recovered all six original MXCR files byte for byte. Local
inputs and receipts are in `result/mxcr_speed_fixture_01/`,
`result/mxcr_filesink_speed_slow_01/`, and
`result/mxcr_filesink_speed_fast_01/`.

Build and capture logs and receipts are retained under ignored
`result/mxcr_run540_prefix_01/`, `result/mxcr_filesink_one_01/`,
`result/mxcr_filesink_six_01/`, and `result/mxcr_filesink_benchmark_01/`.

## Simulation synchronization sidecar and TempTF

The same export directory contains the six unchanged MXCR DATA streams and
`sync-observations.jsonl`. The run manifest binds the JSONL and each MXCR by
SHA-256 and supplies the public acquisition settings and logical tile
permutation under its `sync` section (`mosaix-mxcr-sync-v1`).
The sidecar carries the board periodic and physics observations, each
layer's received periodic markers and SYNC edges, and per-hit observed
counters and signal. Each hit refers to a zero-based MXCR DATA record
ordinal and a zero-based pixel ordinal within that record. These ordinals
locate bytes and carry no time information. The adapter takes the
tile and pixel coordinates from the checksummed MXCR and verifies that the
low common bits of the window counters agree. It requires every MXCR hit to
have exactly one sidecar observation. Empty MXCR records are decoded normally.
TempTF derives its empty windows from observed SYNC coverage.

A timestamp reset in this simulation emits a separate observation with
same-edge pre-reset and post-reset raw counter values. At the adapter boundary,
their difference is accumulated modulo the timestamp width. The adapter
supplies normalized counters and omits reset rows from the legacy public
observation schema. Neither the trigger nor window counter is changed by
that operation. Unannounced resets, gaps too large for the Builder's wrap
bound, and actual hardware reset latching remain outside this contract. A
missed periodic pulse yields no synthetic substitute marker. There is no
new real RAW packet type. The exporter does not read the sender schedule
column for the sidecar, and the adapter does not read ROOT, truth or the
private sender indexes.

```bash
python3 -B -m mosaixReplayer.mxcr_sync RUN_EXPORT BUILDER_INPUT_NEW
```

Pass the decoded rows from `BUILDER_INPUT_NEW/observations.jsonl` and the
JSON object from `BUILDER_INPUT_NEW/acquisition.json` to the other branch's
`build_temp_tf(observations, acquisition)`. No change is necessary to that
function. A direct sidecar input CLI in the Builder would need to invoke this
adapter and accept the run export directory. ROOT outputs produced before
this change with configured resets need to be regenerated by the MOSAIX
response to obtain observed reset markers.

### Builder checkpoint

The source used for the check was the `temp_tf.py` in the
`feature/mosaix-tf-builder` worktree at HEAD `98b7c66` (local untracked
implementation, file SHA-256
`7c8a4ca689ddacb7f51499ebad290d4c6898e36734512d5b0a51ea822e12255b`).
It was copied unchanged into the ignored verification directory. The
30-hit Composer input was checked with independent layer clocks, board
and layer-0 timestamp wrap, layer-2 missing periodic ID 2, and a board
physics trigger. The reset run added one board and one layer-0 timestamp
reset. Normalized public rows and final TempTF JSON were byte-identical
between the reset and control runs. Each produced five TFs, 30 assigned
pixels, 1,194 observed empty windows and one board physics trigger. Two
layer-2 boundaries were marked missing. All six MXCR DATA bodies matched
the previously generated hit-bearing files byte for byte. Header UUIDs and
creation timestamps are generated per export. Existing outputs and the
Builder worktree were left in place.

Inputs, configs, public rows and TF results are in
`result/mxcr_sync_validation_01/`. The attached prototype ZIP was not
available in the accessible attachment or download directories. This
implementation follows the existing Simulation and Builder observation
contract. Hardware synchronization and announced reset compatibility
have not been established.

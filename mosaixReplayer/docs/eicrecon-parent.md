# MOSAIX TF builder to EICrecon

The production interface under test is one **Timeslice JEvent per TF**.
The builder synchronizes six layers to periodic board markers. It publishes
every established interval, including empty and incomplete TFs. No physics
trigger is required. Legacy trigger observations are accounted for in input
sequence continuity only. They do not populate the parent or
influence occupancy. No event finding, particle separation, thresholding,
clustering or hit selection runs in this path.

For the separate six-input path that uses common MXCR Trigger IDs and nominal
Window times, see [direct MXCR TF Builder](direct-mxcr-tf.md).

## Build and verify

Use the repository root in the pinned EIC environment. From the host,
`environment/run.sh bash -c '...'` runs a command in that environment.
For interactive operation, run the three processes in one container or
provide mutually reachable private endpoints. Separate invocations of
`environment/run.sh` have independent loopback interfaces.

```bash
cmake -S localDetEICrecon/experimental/telescope -B build/tf \
  -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
cmake --build build/tf -j4 --target TelescopeStreaming MosaixTimeframeSender \
  MosaixParentAudit TelescopeTimeframeSerializationTest TelescopeZmqEventSourceTest \
  TelescopeZmqTransportTest TelescopeRootEventComparisonTest
ctest --test-dir build/tf --output-on-failure
python3 -m unittest discover -s mosaixReplayer/tests -v
python3 -m validation.check_mosaix_parent --saved-fixture
python3 -m validation.check_mosaix_parent --frames 30000 --rate 1100
```

The last two commands launch the actual `eicrecon` executable with only
logging, the existing streaming source and a Timeslice validation processor.
They use local ZeroMQ IPC and temporary output. The first check creates a
small MXCR export, runs `online_replay` and checks crossing windows, four
hits and a missing layer marker. The second generates a paced MXCR stream
with six layers and 12 tiles per layer. TF 0 is empty despite a legacy
physics trigger, TF 1 contains two hits per layer and each later TF contains
one per layer. The last TF lacks the layer4 watermark and closes at EOS.
For every parent the test compares the metadata bytes before serialization
with the PODIO Frame parameter, checks the header and independently
reconstructs the ordered CellIDs, charges and timestamps in Python.
It also checks the EICrecon source EOS count. A successful transport ACK
alone does not establish that a JEvent was processed.

## Run a saved export

Run these commands in order using fresh output paths. Set `export_dir` to
the directory with the six simulated MXCR files, manifest and sync sidecar.
Use local scratch space with room for indexes, raw input, journals and
validation JSONL. The saved-export replayer preloads its finite input.
The live builder uses bounded pipes and disk-backed indexes for delayed
observations. The journals and temporary databases grow with input.

**1. Start the EICrecon receiver.** The validation sink writes one record
per parent. Substitute a Timeslice-level consumer when integrating another
processor. Leave the event splitter disabled.

```bash
export JANA_PLUGIN_PATH="$PWD/build/tf:${JANA_PLUGIN_PATH:-}"
eicrecon -Pplugins_to_ignore=default \
  -Pplugins=log,TelescopeStreaming,MosaixParentAudit -Pnthreads=1 \
  -Pmosaix_audit:output=/tmp/mosaix-received.jsonl \
  -Ptelescope_zmq_source:run_id=mosaix-42 \
  -Ptelescope_zmq_source:ready_file=/tmp/mosaix-ready.json \
  -Ptelescope_zmq_source:eos_file=/tmp/mosaix-eos.json \
  mosaix-tf-ack:tcp://127.0.0.1:5569
```

**2. Start the builder** after the ready receipt appears. Its input binds
to port 5568. The C++ sender connects to the EICrecon receiver on port 5569.
The optional capture records the exact metadata sent to the serializer.

```bash
python3 -m mosaixReplayer.online_tf_zmq build \
  --input-endpoint tcp://127.0.0.1:5568 --output-endpoint tcp://127.0.0.1:5569 \
  --output-dir /tmp/mosaix-builder --run-number 42 --timeout-ms 1000 \
  --etfb-sender build/tf/streaming_zeromq/MosaixTimeframeSender \
  --capture-parents /tmp/mosaix-sent.jsonl
```

**3. Start the replayer.** The interval is an input pacing request. TFs
are sent when ready with no fixed output delay.

```bash
python3 -m mosaixReplayer.online_replay --input "$export_dir" --interval-ms 1
```

Inspect the exit status of all processes and the EOS receipt. The receiver
audit file appends to its path and contains JSON arrays of event number,
run number, header ns, weight, ordered raw hit triples and the metadata
string. Use one thread for ordered audit comparison. To compare metadata
after all three processes finish, run

```bash
python3 - <<'PY'
from itertools import zip_longest
import json
with open('/tmp/mosaix-sent.jsonl') as sent, open('/tmp/mosaix-received.jsonl') as received:
    for index, (a, b) in enumerate(zip_longest(sent, received)):
        if not a or not b or json.loads(b)[-1] + '\n' != a:
            raise SystemExit(f'Parent mismatch at {index}')
PY
```

## Parent contract

The source resource `mosaix-tf-ack:` selects `JEventLevel::Timeslice` and
requires ETFB v2 over [acknowledged ZeroMQ v3](../../streaming/zeromq/README.md).
Existing `telescope-zmq:` and `telescope-zmq-ack:` resources keep their
ETFB v1 event behavior. The Python decoder forwards ordered observations,
watermarks and arrival times to the incremental builder through a private
bounded pipe. The builder sends each parent to a persistent C++ process
which uses the existing FlatBuffers collection serializer and
`TimeframeSender`. Input EOS is acknowledged after the final transport ACK.
An unexpected pipe EOF aborts the session.

- `EventHeader` contains one edm4hep header. The event number and source
  entry are the zero-based TF index. The run number is supplied by the
  operator (default 0). The timestamp is the TF start in integer ns from
  board startup, rounded down. Weight is 1.
- `MosaixRawHits` is one edm4eic RawTrackerHitCollection spanning the six
  layers, even at size zero. Order is layer 0–5, window order, ordinary hits
  then late hits within each window. Repeated cells are retained. CellID
  uses the [development geometry](../../geometry/mosaix/cellid.py).
  Charge is the input signal, with no rescaling. Values outside signed
  int32 are rejected. The signed timestamp is the window start relative
  to the TF in ps, rounded down, or INT32_MIN on overflow. This scalar
  does not identify a particle arrival time.
- `MosaixTimeframeInfo` provides exact unwrapped board ticks, frequency,
  completeness, publication reason, missing watermarks, unresolved layers
  and board/layer issues. `hits[i]` corresponds to raw hit `i`. It carries
  the layer, sequence, rational start and optional end, closed status and
  late flag. A window belongs to the TF containing its start. The end may
  cross the TF boundary or remain unknown. Quality follows the existing
  [synchronization and watermark rules](temp-tf.md). Post-publication
  hits remain in the builder audit without modifying a published JEvent.
- The complete `mosaix-parent-tf-v1` JSON (including markers, window
  counters, occupancy and diagnostics) is stored in ETFB v2's
  `mosaix_tf_json` field and restored as the string Frame parameter
  `MosaixTimeframe`. The receiver checks the two decoded EDM collections
  against that metadata before insertion. The existing payload size
  limit applies to the whole ETFB, including this metadata.

A downstream Timeslice processor can access the data directly.

```cpp
#include "MosaixTimeframeInfo.h"
// In Process(const std::shared_ptr<const JEvent>& event)
const auto* hits = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
const auto* tf = event->GetSingle<eic::telescope::streaming::MosaixTimeframeInfo>();
const auto* frame = event->GetSingle<podio::Frame>();
const auto original = frame->getParameter<std::string>("MosaixTimeframe").value();
```

## Throughput

With the pinned linux/amd64 EIC image, local IPC, journals and audit enabled,
a 30,000-TF run at 1,100 Hz requested input sustained 1,098 TF/s through
transport EOS and 1,077 TF/s through EICrecon exit. All 30,000 parents
passed comparison. Timing starts at the first scheduled TF and excludes
initial receiver startup and the subsequent offline comparison. The
latter rate includes process shutdown. The measurement is for one readout
window per layer per TF. Higher occupancy, more windows, slower storage and
network transport need separate capacity checks.

A longer check on the same pipeline used the following command.

```bash
python3 -m validation.check_mosaix_parent --frames 100000 --rate 1050
```

All 100,000 parents matched across the 32-bit board clock and 16-bit
counter wraps. The measured rates were 1,024 TF/s through transport EOS
and 1,018 TF/s through EICrecon exit. This run preceded the final change
to ignore the clock of a legacy physics row entirely. The fixture uses a
single in-order legacy row in TF 0. A separate regression injects a
discontinuous legacy clock to verify its isolation.

After isolating the legacy clock, two more 30,000-TF checks at the same
1,100 Hz input setting measured 889 and 1,055 TF/s through transport EOS,
and 883 and 1,042 TF/s through EICrecon exit. Both passed every comparison.
The slower run overlapped part of another validation job. The measurements
demonstrate 1 kHz capacity on this workload with variable headroom.
Backpressure slows the producer when upstream or downstream work exceeds
capacity. A requested input rate is not a guarantee of sustained delivery.

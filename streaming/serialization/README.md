# Telescope FlatBuffers serialization prototype

This prototype maps one PODIO ROOT `events` entry to one logical timeframe. It
has no JANA2, ZeroMQ, EICrecon, ACTS, or DD4hep dependency. The only supported
version-1 collection payloads are `edm4hep::EventHeaderCollection` and one or
more `edm4eic::RawTrackerHitCollection` objects. Unsupported collections are
rejected so the prototype cannot silently lose event data.

For online MOSAIX parents, ETFB v2 retains these collection payloads and
adds a required versioned metadata string. Use `serializeMosaixTimeframe`
and the [Timeslice runbook](../../mosaixReplayer/docs/eicrecon-parent.md).
The v1 ROOT serializer continues to reject arbitrary Frame parameters.

## MOSAIX common timeframe (MXTF)

`schema/MosaixTimeframe.fbs` defines an independent `MXTF` FlatBuffer for a
synchronized timeframe in the six-plane geometry. It does not change or replace ETFB v1/v2.
`MosaixTimeframeSerialization` provides `serializeMosaixCommonTimeframe` and
`deserializeMosaixCommonTimeframe` without PODIO or JSON dependencies.

The required `timeframe_id` is a uint64; zero is valid. Its schema uses an
optional scalar solely to distinguish zero from an absent ID, which consumers
must reject. The required `hits` vector may be empty; its order and repeated
hits are preserved. Each hit has `layer` uint8 (0–5), `tile` uint8 (0–11),
`column` uint16 (0–155), `row` uint16 (0–443), and `window` uint32. A window
is a common number within the synchronized TF, **not** a per-layer raw
counter: producers must map all layers to the same window coordinate and
preserve inter-layer relative window differences. This format does not define
how that synchronization or mapping is obtained.

Each FlatBuffers Hit struct occupies 12 bytes including 2 alignment bytes.
The enclosing buffer also has a root, identifier, table, vector and alignment
overhead; its exact size depends on the message. Serialization and decoding
validate coordinates, and decoding checks the identifier, structure and
required data before reading hits. FlatBuffers verification is not a checksum:
corruption that remains structurally valid and within range is not detectable.

The optional `active_layer_mask` byte defaults to 63 for legacy data.
Bit i denotes participation of physical plane i, even in an empty TF.
The codec rejects zero, bits outside 0–5 and hits outside the mask.
For planes 0, 1, 2 and 4 the value is 23. A receiver built with the old
schema ignores this field, so upgrade both endpoints for sparse runs.
See [MXTF transport](../zeromq/MXTF.md) for the ACK protocol.

### MXTF to EICrecon collections

`convertMosaixTimeframe(bytes, options)` verifies and decodes MXTF, then
returns a PODIO Frame and an index-aligned `MosaixTimeframeInfo`. It is
independent of ZeroMQ and does not change any existing source or sender.
`options.runNumber` defaults to 0; `options.integrationWindowPs` defaults to
50,000,000 ps (50 us). The width must be between 1 and 4,294,967,297 ps,
inclusive, so even the maximum uint32 window has an exact uint64 ps product.

The Frame has one `EventHeader` (TF ID, configured run, timestamp 0, weight 1)
and `MosaixRawHits`. Each hit uses the development-geometry CellID, charge 1,
and window times width in ps, or INT32_MIN when that product exceeds INT32_MAX.
Hit order and duplicates are unchanged. The metadata uses the explicit
`TfRelativeWindow` time basis, a null absolute window and sequence, and exact
start and duration as rational seconds. No Trigger ID or board time is
invented. The Frame's `MosaixTimeframe` parameter is a small internal audit
JSON; it is not an external communication format.

The splitter accepts these nominal intervals without treating them as board
ticks or Direct MXCR absolute windows. For sparse MXTF streams the PODIO
`MosaixTimeframe` parameter carries `active_layer_mask` through EICrecon.
A missing mask means all six planes participate.

## Exact field mapping

| EDM field | C++ type | FlatBuffers field | FlatBuffers type |
| --- | --- | --- | --- |
| `EventHeader.eventNumber` | `uint64_t` | `event_number` | `ulong` |
| `EventHeader.runNumber` | `uint32_t` | `run_number` | `uint` |
| `EventHeader.timeStamp` | `uint64_t` | `time_stamp` | `ulong` |
| `EventHeader.weight` | `double` | `weight_bits` | `ulong` IEEE-754 bits |
| `EventHeader.weights` | `vector<double>` | `weights` | `[double]` |
| `RawTrackerHit.cellID` | `uint64_t` | `cell_id` | `ulong` |
| `RawTrackerHit.charge` | `int32_t` | `charge` | `int` |
| `RawTrackerHit.timeStamp` | `int32_t` | `time_stamp` | `int` |

Each collection envelope also stores its original collection name, fully
qualified EDM collection type, and PODIO schema version. Collection order is
stored in the FlatBuffers vector and RawTrackerHit order is stored in its struct
vector. New detector collections using RawTrackerHit require no schema change;
future payload types can be added to the `CollectionPayload` union.

`weight` uses its raw IEEE-754 bits because FlatBuffers table scalars omit a
value equal to their default; without this mapping `-0.0` would become `+0.0`.
The variable-length `weights` vector stores every double element directly.

The PODIO versions used by the supported environments provide ROOT/Arrow I/O
and Frame-to-Arrow-Table conversion, but no public API that directly produces a
self-contained transport byte buffer.
Arrow IPC would add a separate serialization layer and a larger dynamic schema
contract. The explicit FlatBuffers schema is therefore used for this bounded
RawHit prototype. PODIO's Arrow conversion remains relevant for a future
generic, arbitrary-collection transport.

## Build and run

The directory can be built independently from the rest of Alignment:

```bash
cmake -S streaming/serialization -B build/streaming_serialization \
  -DCMAKE_BUILD_TYPE=Release
cmake --build build/streaming_serialization -j2
ctest --test-dir build/streaming_serialization --output-on-failure
```

Run the exact ROOT → FlatBuffers → EDM/PODIO → ROOT check with new output paths:

```bash
build/streaming_serialization/TelescopeFrameRoundTrip \
  INPUT.root 0 timeframe.fb reconstructed.root report.json 1000
```

The tool verifies the FlatBuffer before reading it, compares all supported EDM
values exactly, writes the reconstructed Frame with PODIO, reads that ROOT file
back, and compares it again. The report separates ROOT I/O from serialization
timing and records payload size and FlatBufferBuilder allocation statistics.
PODIO does not expose its internal allocation count, so the report gives the
number of materialized EDM objects instead of an unreliable global estimate.

Version 1 does not serialize arbitrary PODIO Frame `GenericParameters`; a Frame
containing them is rejected rather than silently losing metadata. Required event
metadata is carried by the complete EventHeader object. Add any future metadata
contract explicitly before using it in reconstruction decisions.

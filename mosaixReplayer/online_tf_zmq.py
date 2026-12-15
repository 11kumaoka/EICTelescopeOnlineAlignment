"""Transport ordered MXCR, synchronization observations and TempTFs over ZeroMQ."""
import argparse
import base64
from collections import deque
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sqlite3
from struct import Struct
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

import zmq

from mosaixReplayer.mosaix_parent import ParentPipeline
from mosaixReplayer.mxcr_sync import MXCRStreamDecoder, SyncDecoder
from mosaixReplayer.online_tf import OnlineTFBuilder
from mosaixReplayer.opaque_replay import MAX_CHUNK, SOURCES, _receive, _send, _socket
from mosaixReplayer.temp_tf_zmq import _encode

SCHEMA = "mosaix-online-tf-v1"
READY = {"schema": SCHEMA, "kind": "ready"}
_json_line = json.JSONEncoder(sort_keys=True, separators=(",", ":"), allow_nan=False).encode


def _header(kind, session, sequence, source, payload):
    return {"schema": SCHEMA, "kind": kind, "session": session, "sequence": sequence,
            "source": source, "length": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def _now_ms():
    return time.monotonic_ns() // 1_000_000


class _SeenHits:
    """Check arbitrary out-of-order hit identities with a fixed page cache."""

    def __init__(self, directory):
        self.db = sqlite3.connect(Path(directory) / "seen.sqlite")
        self.db.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            PRAGMA cache_size=-1024;
            CREATE TABLE seen(source, sequence, PRIMARY KEY(source,sequence)) WITHOUT ROWID;
        """)

    def __contains__(self, key):
        source, sequence = key
        return self.db.execute("SELECT 1 FROM seen WHERE source=? AND sequence=?",
                               (source, str(sequence))).fetchone() is not None

    def update(self, keys):
        if keys:
            self.db.executemany("INSERT INTO seen VALUES (?,?)",
                                ((source, str(sequence)) for source, sequence in keys))
            self.db.commit()


def _validate_frame(frame, index, seen_hits, previous_end):
    if (not isinstance(frame, dict) or type(frame.get("index")) is not int or frame["index"] != index
            or type(frame.get("board_start_tick")) is not int or type(frame.get("board_end_tick")) is not int
            or frame["board_end_tick"] <= frame["board_start_tick"]
            or (previous_end is not None and frame["board_start_tick"] != previous_end)):
        raise ValueError("Invalid TF index or board boundaries")
    layers = frame["layers"]
    if not isinstance(layers, dict) or set(layers) != set(SOURCES[:-1]):
        raise ValueError("Invalid TF layer roster")
    publication = frame["publication"]
    if (not isinstance(publication, dict) or publication.get("reason") not in {"watermark", "timeout"}
            or not isinstance(publication.get("missing_watermarks"), list)):
        raise ValueError("Invalid TF publication metadata")
    if frame["completeness"] not in {"complete", "incomplete"} or type(frame["has_late_data"]) is not bool:
        raise ValueError("Invalid TF completeness")
    if publication["reason"] == "timeout" and frame["completeness"] != "incomplete":
        raise ValueError("Timeout TF must be incomplete")
    keys = set()
    has_hits = has_late = False
    for source, layer in layers.items():
        if not isinstance(layer, dict) or not isinstance(layer.get("windows"), list):
            raise ValueError(f"{source}: invalid TF windows")
        for window in layer["windows"]:
            for field in ("hits", "late_hits"):
                hits = window[field]
                if not isinstance(hits, list):
                    raise ValueError(f"{source}: invalid hit list")
                for hit in hits:
                    if hit["source_id"] != source or type(hit["sequence"]) is not int:
                        raise ValueError(f"{source}: invalid hit identity")
                    key = (source, hit["sequence"])
                    if key in seen_hits or key in keys:
                        raise ValueError(f"{source}: duplicate hit across TFs")
                    keys.add(key)
                    has_hits = True
                    has_late |= field == "late_hits"
    physics = frame["board"]["physics_triggers"]
    if not isinstance(physics, list) or frame["has_late_data"] != has_late:
        raise ValueError("Invalid TF payload summary")
    expected = ("nonempty" if has_hits or physics else
                "empty" if frame["completeness"] == "complete" else "unknown")
    if frame["occupancy"] != expected:
        raise ValueError("TF occupancy disagrees with its contents")
    seen_hits.update(keys)


_KINDS = ("mxcr", "sync", "watermark")
_EVENT = Struct("!BBI")
_MAX_EVENTS = 256


def _batches(events):
    """Pack ordered replay events through the board watermark, with hard limits."""
    buffer = bytearray()
    count = 0
    for kind, source, data in events:
        if kind not in _KINDS or source not in SOURCES or not isinstance(data, bytes) or len(data) > MAX_CHUNK:
            raise ValueError("Invalid input event")
        if buffer and len(buffer) + _EVENT.size + len(data) > MAX_CHUNK:
            yield "batch", "", bytes(buffer)
            buffer.clear()
            count = 0
        if _EVENT.size + len(data) > MAX_CHUNK:
            yield kind, source, data
            continue
        buffer.extend(_EVENT.pack(_KINDS.index(kind), SOURCES.index(source), len(data)))
        buffer.extend(data)
        count += 1
        if count == _MAX_EVENTS or (kind == "watermark" and source == SOURCES[-1]):
            yield "batch", "", bytes(buffer)
            buffer.clear()
            count = 0
    if buffer:
        yield "batch", "", bytes(buffer)


def _unpack(payload):
    offset = count = 0
    if not payload:
        raise ValueError("Empty input batch")
    while offset < len(payload):
        if len(payload) - offset < _EVENT.size or count >= _MAX_EVENTS:
            raise ValueError("Invalid input batch")
        kind, source, size = _EVENT.unpack_from(payload, offset)
        offset += _EVENT.size
        if kind >= len(_KINDS) or source >= len(SOURCES) or offset + size > len(payload):
            raise ValueError("Invalid batch event")
        yield _KINDS[kind], SOURCES[source], payload[offset:offset + size]
        offset += size
        count += 1


def send_input(sync, chips, events, endpoint, timeout_ms=10000, *, batch=False):
    """Send (kind, source, payload) events followed by an explicit input EOS."""
    session = uuid4().hex
    with zmq.Context() as context, _socket(context, timeout_ms) as socket:
        socket.connect(endpoint)
        _send(socket, READY)
        if _receive(socket) != (READY, b""):
            raise ValueError("Invalid input handshake")
        start = _encode({"sync": sync, "chips": chips})
        sequence = 0
        sha = hashlib.sha256()
        for kind, source, payload in [("start", "", start)]:
            header = _header(kind, session, sequence, source, payload)
            _send(socket, header, payload)
            sha.update(_encode(header))
            sha.update(payload)
            sequence += 1
        for kind, source, payload in (_batches(events) if batch else events):
            if not batch and (kind not in _KINDS or source not in SOURCES):
                raise ValueError("Invalid input event")
            if not isinstance(payload, bytes) or len(payload) > MAX_CHUNK:
                raise ValueError("Invalid input payload")
            header = _header(kind, session, sequence, source, payload)
            _send(socket, header, payload)
            sha.update(_encode(header))
            sha.update(payload)
            sequence += 1
        end = _header("eos", session, sequence, "", b"") | {"stream_sha256": sha.hexdigest()}
        _send(socket, end)
        expected = _header("ack", session, sequence, "", b"") | {"stream_sha256": sha.hexdigest()}
        if _receive(socket) != (expected, b""):
            raise ValueError("Invalid input acknowledgement")


def run_builder(input_endpoint, output_endpoint, output_dir, *, timeout_ms=1000, io_timeout_ms=10000,
                in_flight=4, etfb_sender=None, run_number=0, capture=None):
    """Receive one multiplexed input session and publish each TF once."""
    if timeout_ms <= 0 or io_timeout_ms <= 0:
        raise ValueError("Timeouts must be positive")
    if type(in_flight) is not int or not 1 <= in_flight <= 8:
        raise ValueError("Expected 1 to 8 outstanding frames")
    if type(run_number) is not int or not 0 <= run_number < 2**32:
        raise ValueError("Expected uint32 run number")
    if capture and etfb_sender is None:
        raise ValueError("Parent capture requires the ETFB sender")
    output_dir.mkdir(parents=True, exist_ok=False)
    with ExitStack() as stack:
        pipeline = None
        if etfb_sender is not None:
            pipeline = ParentPipeline(etfb_sender, output_endpoint, run_number, timeout_ms, output_dir, capture)
            stack.callback(pipeline.close)
        return _session(input_endpoint, output_endpoint, output_dir, timeout_ms, io_timeout_ms,
                        in_flight, pipeline)


def _session(input_endpoint, output_endpoint, output_dir, timeout_ms, io_timeout_ms,
             in_flight, pipeline):
    with zmq.Context() as context, _socket(context, io_timeout_ms) as incoming, \
            _socket(context, io_timeout_ms) as outgoing, \
            (output_dir / "observations.jsonl").open("x", encoding="utf-8") as observations, \
            (output_dir / "input-journal.jsonl").open("x", encoding="utf-8") as journal, ExitStack() as stack:
        raw_files = {source: stack.enter_context((output_dir / f"{source}.mxcr").open("xb"))
                     for source in SOURCES[:-1]}
        if pipeline is None:
            audit = stack.enter_context((output_dir / "audit.jsonl").open("x", encoding="utf-8"))
            outgoing.bind(output_endpoint)
            if _receive(outgoing) != (READY, b""):
                raise ValueError("Invalid TF receiver handshake")
        incoming.bind(input_endpoint)
        if _receive(incoming) != (READY, b""):
            raise ValueError("Invalid input sender handshake")
        _send(incoming, READY)
        session = None
        sequence = 0
        sha = hashlib.sha256()
        decoder = builder = None
        parsers = {}
        last_received = _now_ms()
        poller = zmq.Poller()
        poller.register(incoming, zmq.POLLIN)

        def record_audit(entry):
            audit.write(_json_line(entry) + "\n")
            dirty.add(audit)

        dirty = set()

        def flush_inputs():
            for stream in dirty:
                stream.flush()
            dirty.clear()
            observations.flush()
            if pipeline:
                pipeline.flush(_now_ms())

        def consume(kind, source, payload):
            if kind == "mxcr" and source in parsers and payload:
                stream = raw_files[source]
                stream.write(payload)
                dirty.add(stream)
                parsers[source].feed(payload, sink=decoder)
            elif kind == "sync" and source in SOURCES and payload:
                row = json.loads(payload)
                if row["source_id"] != source:
                    raise ValueError("Synchronization source mismatch")
                normalized = decoder.observation(row)
                if normalized is not None:
                    observations.write(_json_line(normalized) + "\n")
                    if pipeline:
                        pipeline.batch.append((_now_ms(), None, normalized))
                    else:
                        builder.observation(normalized, _now_ms())
            elif kind == "watermark" and source in SOURCES:
                watermark = json.loads(payload)
                if set(watermark) != {"frame"}:
                    raise ValueError("Invalid watermark")
                if pipeline:
                    pipeline.batch.append((_now_ms(), source, watermark["frame"]))
                else:
                    builder.watermark(source, watermark["frame"])
            else:
                raise ValueError("Unexpected input event")

        outstanding = deque()

        def acknowledge():
            expected = outstanding.popleft()
            if _receive(outgoing) != (expected, b""):
                raise ValueError(f"Invalid acknowledgement for TF {expected['index']}")

        def publish(frame):
            flush_inputs()
            payload = _encode(frame)
            digest = hashlib.sha256(payload).hexdigest()
            index = frame["index"]
            chunks = (len(payload) + MAX_CHUNK - 1) // MAX_CHUNK
            _send(outgoing, {"schema": SCHEMA, "kind": "frame", "session": session,
                             "index": index, "chunks": chunks, "sha256": digest})
            for offset in range(0, len(payload), MAX_CHUNK):
                part = payload[offset:offset + MAX_CHUNK]
                _send(outgoing, _header("chunk", session, offset // MAX_CHUNK, "", part), part)
            expected = {"schema": SCHEMA, "kind": "ack", "session": session,
                        "index": index, "sha256": digest}
            outstanding.append(expected)
            if len(outstanding) >= in_flight:
                acknowledge()

        while True:
            if builder is not None and builder.is_ready(_now_ms()):
                for frame in builder.iter_ready(_now_ms()):
                    publish(frame)
            # Overlap the receiver's verification with the next input. Drain
            # ACKs on idle input as well, so a stalled peer cannot go unnoticed.
            if outstanding and not poller.poll(0):
                acknowledge()
                continue
            if not poller.poll(min(timeout_ms, 100)):
                if pipeline and decoder:
                    pipeline.flush(_now_ms())
                if _now_ms() - last_received >= io_timeout_ms:
                    raise TimeoutError("Input sender timed out before EOS")
                continue
            header, payload = _receive(incoming)
            last_received = _now_ms()
            if session is None:
                session = header.get("session")
                if not isinstance(session, str) or len(session) != 32:
                    raise ValueError("Invalid input session")
            kind = header.get("kind")
            source = header.get("source")
            expected = _header(kind, session, sequence, source, payload)
            if kind == "eos":
                expected = expected | {"stream_sha256": sha.hexdigest()}
            if header != expected:
                raise ValueError("Invalid input sequence, digest or framing")
            entry = {"header": header}
            if kind == "mxcr" and source in raw_files:
                stream = raw_files[source]
                entry["offset"] = stream.tell()
            else:
                entry["payload_base64"] = base64.b64encode(payload).decode("ascii")
            journal.write(_json_line(entry) + "\n")
            journal.flush()
            if kind == "eos":
                if source or payload or decoder is None:
                    raise ValueError("Invalid input EOS")
                if builder and builder.boundary_count < 2:
                    raise ValueError("At least two board periodic markers are required")
                for parser in parsers.values():
                    if parser.header is not None or parser.buffer:
                        parser.finish()
                decoder.finish()
                if pipeline:
                    count = pipeline.finish()
                else:
                    for frame in builder.iter_ready(_now_ms() + timeout_ms):
                        publish(frame)
                    while outstanding:
                        acknowledge()
                    builder.finish()
                    flush_inputs()
                    count = builder.published_count
                    end = {"schema": SCHEMA, "kind": "eos", "session": session,
                           "frames": count, "stream_sha256": sha.hexdigest()}
                    _send(outgoing, end)
                    if _receive(outgoing) != (end | {"kind": "ack-eos"}, b""):
                        raise ValueError("Invalid TF receiver EOS acknowledgement")
                ack = _header("ack", session, sequence, "", b"") | {"stream_sha256": sha.hexdigest()}
                _send(incoming, ack)
                return count, sha.hexdigest()
            sha.update(_encode(header))
            sha.update(payload)
            sequence += 1
            if kind == "start" and decoder is None and not source:
                start = json.loads(payload)
                sync, chips = start["sync"], start["chips"]
                if set(chips) != set(SOURCES[:-1]):
                    raise ValueError("Expected six MXCR chip identities")
                if pipeline:
                    pipeline.start(sync["acquisition"])
                    directory = stack.enter_context(TemporaryDirectory())
                    db = sqlite3.connect(Path(directory) / "packets.sqlite")
                    stack.callback(db.close)
                    db.executescript("PRAGMA journal_mode=OFF; PRAGMA cache_size=-1024;")
                else:
                    builder = OnlineTFBuilder(sync["acquisition"], timeout_ms=timeout_ms, on_audit=record_audit)
                    stack.callback(builder.close)
                    db = builder.db
                decoder = SyncDecoder(sync, packet_db=db)
                parsers = {source: MXCRStreamDecoder(index, chips[source])
                           for index, source in enumerate(SOURCES[:-1])}
            elif decoder is None:
                raise ValueError("Missing input start")
            elif kind == "batch" and not source:
                for event in _unpack(payload):
                    consume(*event)
                    if builder and builder.is_ready(_now_ms()):
                        for frame in builder.iter_ready(_now_ms()):
                            publish(frame)
                flush_inputs()
            else:
                consume(kind, source, payload)
                flush_inputs()


def receive_frames(endpoint, output, timeout_ms=10000, *, on_frame=None):
    """Write canonical JSONL frames and acknowledge each verified frame."""
    with zmq.Context() as context, _socket(context, timeout_ms) as socket, \
            output.open("xb") as stream, TemporaryDirectory() as directory, ExitStack() as stack:
        socket.connect(endpoint)
        _send(socket, READY)
        session = None
        index = 0
        seen_hits = _SeenHits(directory)
        stack.callback(seen_hits.db.close)
        previous_end = None
        while True:
            header, payload = _receive(socket)
            if payload or header.get("schema") != SCHEMA:
                raise ValueError("Invalid TF header")
            if session is None:
                session = header.get("session")
            if not isinstance(session, str) or header.get("session") != session:
                raise ValueError("Invalid TF session")
            if header.get("kind") == "eos":
                if set(header) != {"schema", "kind", "session", "frames", "stream_sha256"} \
                        or header["frames"] != index:
                    raise ValueError("Invalid TF EOS")
                stream.flush()
                _send(socket, header | {"kind": "ack-eos"})
                return index
            if (set(header) != {"schema", "kind", "session", "index", "chunks", "sha256"}
                    or header["kind"] != "frame" or header["index"] != index
                    or type(header["chunks"]) is not int or header["chunks"] <= 0):
                raise ValueError("Invalid TF frame header")
            chunks = []
            for sequence in range(header["chunks"]):
                chunk_header, chunk = _receive(socket)
                if not chunk or chunk_header != _header("chunk", session, sequence, "", chunk):
                    raise ValueError("Invalid TF chunk")
                chunks.append(chunk)
            payload = b"".join(chunks)
            frame = json.loads(payload)
            if (_encode(frame) != payload or frame["index"] != index
                    or hashlib.sha256(payload).hexdigest() != header["sha256"]):
                raise ValueError("Invalid TF content or digest")
            _validate_frame(frame, index, seen_hits, previous_end)
            previous_end = frame["board_end_tick"]
            stream.write(payload)
            stream.flush()
            if on_frame is not None:
                on_frame(frame)
            _send(socket, {"schema": SCHEMA, "kind": "ack", "session": session,
                           "index": index, "sha256": header["sha256"]})
            index += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--input-endpoint", default="tcp://127.0.0.1:5568")
    build.add_argument("--output-endpoint", default="tcp://127.0.0.1:5569")
    build.add_argument("--output-dir", type=Path, required=True)
    build.add_argument("--timeout-ms", type=int, default=1000)
    build.add_argument("--io-timeout-ms", type=int, default=60000)
    build.add_argument("--in-flight", type=int, choices=range(1, 9), default=4)
    build.add_argument("--etfb-sender", type=Path, help="MosaixTimeframeSender executable for EICrecon")
    build.add_argument("--run-number", type=int, default=0)
    build.add_argument("--capture-parents", type=Path, help="save exact pre-ETFB parent JSONL")
    receive = commands.add_parser("receive")
    receive.add_argument("--endpoint", default="tcp://127.0.0.1:5569")
    receive.add_argument("--output", type=Path, required=True)
    receive.add_argument("--timeout-ms", type=int, default=60000)
    args = parser.parse_args()
    try:
        if args.command == "build":
            result = run_builder(args.input_endpoint, args.output_endpoint, args.output_dir,
                                 timeout_ms=args.timeout_ms, io_timeout_ms=args.io_timeout_ms,
                                 in_flight=args.in_flight, etfb_sender=args.etfb_sender,
                                 run_number=args.run_number, capture=args.capture_parents)
        else:
            def show(frame):
                hits = sum(len(window["hits"]) + len(window["late_hits"])
                           for layer in frame["layers"].values() for window in layer["windows"])
                print(json.dumps({"index": frame["index"], "occupancy": frame["occupancy"],
                                  "completeness": frame["completeness"], "hits": hits,
                                  "publication": frame["publication"]}), flush=True)
            result = receive_frames(args.endpoint, args.output, timeout_ms=args.timeout_ms, on_frame=show)
        print(result)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, TimeoutError, zmq.ZMQError) as error:
        parser.exit(1, f"Online TempTF: {error}\n")


if __name__ == "__main__":
    main()

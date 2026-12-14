"""Prepare and replay opaque source streams; this is not a hardware RAW codec."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from itertools import zip_longest
import hashlib
import heapq
import json
import math
import queue
import re
import threading
import time
import uuid
from pathlib import Path

import zmq

from geometry.mosaix.cellid import COLUMNS, ROWS, TILES
from research_common import digest
from simulation.timeframe_export import MOSAIX_EXPORT_SCHEMA, MOSAIX_OBSERVATION_SCHEMA

SOURCES = tuple(f"layer{i}" for i in range(6)) + ("trigger-board",)
SCHEMA = "mosaix-opaque-replay-v1"
MAX_CHUNK = 1024 * 1024


def _dump(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")


def _observation_inputs(directory):
    manifest = json.loads((directory / "manifest.json").read_text())
    if not isinstance(manifest, dict):
        raise ValueError("Invalid observation manifest")
    schemas = {
        MOSAIX_EXPORT_SCHEMA: MOSAIX_OBSERVATION_SCHEMA,
        "mosaix-offline-timing-manifest-v1": "mosaix-offline-timing-observation-v1",
        "simulation-timeframe-observation-export-v1": "simulation-timeframe-observation-v1",
    }
    manifest_schema = manifest.get("schema")
    schema = schemas.get(manifest_schema) if isinstance(manifest_schema, str) else None
    files, counts = manifest.get("observation_files"), manifest.get("observation_counts")
    if schema is None or not isinstance(files, dict) or not isinstance(counts, dict) \
            or set(files) != set(SOURCES) or set(counts) != set(SOURCES):
        raise ValueError("Observation export must list exactly six layers and the trigger board")
    fields = {
        ("board", "periodic_trigger"): {"periodic_id"},
        ("board", "physics_trigger"): {"physics_count", "pattern"},
        ("sensor", "periodic_trigger"): {"local_trigger_count"},
        ("sensor", "sync_boundary"): {"local_sync_count"},
        ("sensor", "pixel_data"): {"local_sync_count", "local_trigger_count",
                                    "pixel_x", "pixel_z", "signal"},
    }
    paths = {}
    hashes = {}
    for source in SOURCES:
        relative = f"observed/{source}.jsonl"
        if files[source] != relative or type(counts[source]) is not int or counts[source] < 0:
            raise ValueError(f"Invalid observation file/count for {source}")
        path = directory / relative
        sha = hashlib.sha256()
        count = 0
        with path.open("rb") as stream:
            for line in stream:
                if len(line) > MAX_CHUNK or not line.endswith(b"\n"):
                    raise ValueError(f"Invalid observation line in {source}")
                sha.update(line)
                def unique(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError(f"Duplicate observation field: {key}")
                        result[key] = value
                    return result
                record = json.loads(line, object_pairs_hook=unique)
                scope = "board" if source == "trigger-board" else "sensor"
                if not isinstance(record, dict):
                    raise ValueError(f"Invalid observation in {source}")
                kind = record.get("kind")
                extra = fields.get((scope, kind)) if isinstance(kind, str) else None
                if kind == "counter_reset" and schema == MOSAIX_OBSERVATION_SCHEMA:
                    extra = {"previous_clock_counter"}
                if kind == "pixel_data":
                    if schema == MOSAIX_OBSERVATION_SCHEMA:
                        extra = extra | {"tile"} if extra is not None else None
                    elif schema != "simulation-timeframe-observation-v1":
                        extra = None
                base = {"schema", "source_id", "sequence", "kind", "clock_counter"}
                if (extra is None or set(record) != base | extra
                        or record["schema"] != schema or record["source_id"] != source
                        or type(record["sequence"]) is not int or record["sequence"] != count):
                    raise ValueError(f"Invalid observation fields or sequence in {source}")
                for key in extra | {"clock_counter"}:
                    value = record[key]
                    lower, upper = ((-2**31, 2**31 - 1) if key in {"pixel_x", "pixel_z"}
                                    else (0, 2**64 - 1))
                    if type(value) is not int or not lower <= value <= upper:
                        raise ValueError(f"Invalid observation {key} in {source}")
                if kind == "pixel_data" and schema == MOSAIX_OBSERVATION_SCHEMA and not (
                        0 <= record["tile"] < TILES and 0 <= record["pixel_x"] < COLUMNS
                        and 0 <= record["pixel_z"] < ROWS):
                    raise ValueError(f"Invalid MOSAIX pixel address in {source}")
                count += 1
        if count != counts[source]:
            raise ValueError(f"Observation count mismatch for {source}")
        paths[source], hashes[source] = path, sha.hexdigest()
    return paths, hashes, manifest



def _schedule_manifest(directory, manifest, observation_hashes):
    index_path = directory / "manifest.json"
    content = index_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest["sender_schedule_sha256"]:
        raise ValueError("Sender schedule manifest does not match observation export")
    index = json.loads(content)
    duration = index.get("duration_ps")
    sources = index.get("sources")
    if (type(duration) is not int or not 0 < duration < 2**63
            or not isinstance(sources, dict) or set(sources) != set(SOURCES)):
        raise ValueError("Invalid sender schedule roster or duration")
    for source, metadata in sources.items():
        if (not isinstance(metadata, dict) or set(metadata) != {"schedule_sha256", "observation_sha256"}
                or metadata["observation_sha256"] != observation_hashes[source]):
            raise ValueError(f"Schedule does not match observed bytes for {source}")
    return duration, sources


def _scheduled_chunks(src, schedule, chunk_size, duration, expected_sha, quantum_ns):
    sha = hashlib.sha256()
    last = 0
    chunk = bytearray()
    chunk_time = None
    end_ns = (duration + 999) // 1000
    for sequence, (record, line) in enumerate(zip_longest(src, schedule)):
        if record is None or line is None:
            raise ValueError("Observation and sender schedule lengths differ")
        sha.update(line)
        row = json.loads(line)
        if (not isinstance(row, dict) or set(row) != {"sequence", "scheduled_ps"}
                or type(row["sequence"]) is not int or row["sequence"] != sequence
                or type(row["scheduled_ps"]) is not int or not last <= row["scheduled_ps"] <= duration):
            raise ValueError(f"Invalid sender schedule at sequence {sequence}")
        last = row["scheduled_ps"]
        when = last // 1000
        if quantum_ns:
            when = min(end_ns, ((last + quantum_ns * 1000 - 1) // (quantum_ns * 1000)) * quantum_ns)
        if len(chunk) + len(record) > chunk_size or when != chunk_time:
            if chunk:
                yield chunk_time, bytes(chunk)
                chunk.clear()
        chunk_time = when
        # An oversized record can span messages, always at the same scheduled time.
        complete = len(record) // chunk_size * chunk_size
        for start in range(0, complete, chunk_size):
            yield when, record[start:start + chunk_size]
        chunk.extend(record[complete:])
    if chunk:
        yield chunk_time, bytes(chunk)
    if sha.hexdigest() != expected_sha:
        raise ValueError("Sender schedule changed or digest mismatch")


def prepare(input_dir, output, chunk_size, interval_ns, observations=False, *, schedule_quantum_ns=0):
    if (not 1 <= chunk_size <= MAX_CHUNK or interval_ns < 0
            or type(schedule_quantum_ns) is not int or schedule_quantum_ns < 0):
        raise ValueError("Invalid chunk size or interval")
    schedule_sources = None
    if observations:
        paths, expected_hashes, manifest = _observation_inputs(input_dir)
        if manifest["schema"] == MOSAIX_EXPORT_SCHEMA:
            if interval_ns != 0:
                raise ValueError("MOSAIX export already has a sender schedule")
            schedule_dir = input_dir / "sender-schedule"
            duration, schedule_sources = _schedule_manifest(schedule_dir, manifest, expected_hashes)
    else:
        paths = {source: input_dir / (source + ".raw") for source in SOURCES}
        expected_hashes = None
    if schedule_quantum_ns and schedule_sources is None:
        raise ValueError("Schedule quantum requires a MOSAIX observation export")
    output.mkdir(parents=True, exist_ok=False)
    entries = {}
    for source in SOURCES:
        sha = hashlib.sha256()
        count = offset = 0
        with ExitStack() as stack:
            src = stack.enter_context(paths[source].open("rb"))
            dst = stack.enter_context((output / (source + ".raw")).open("xb"))
            index = stack.enter_context((output / (source + ".index.jsonl")).open("x", encoding="utf-8"))
            if schedule_sources is not None:
                schedule = stack.enter_context((schedule_dir / f"{source}.jsonl").open("rb"))
                chunks = _scheduled_chunks(src, schedule, chunk_size, duration,
                                           schedule_sources[source]["schedule_sha256"], schedule_quantum_ns)
            else:
                chunks = ((i * interval_ns, data) for i, data in
                          enumerate(iter(lambda: src.read(chunk_size), b"")))
            for scheduled_ns, data in chunks:
                dst.write(data)
                sha.update(data)
                index.write(json.dumps({"offset": offset, "length": len(data),
                                        "scheduled_ns": scheduled_ns}) + "\n")
                offset += len(data)
                count += 1
        if expected_hashes is not None and sha.hexdigest() != expected_hashes[source]:
            raise ValueError(f"Observation input changed during preparation: {source}")
        entries[source] = {"bytes": offset, "chunks": count, "sha256": sha.hexdigest()}
    run = {"schema": SCHEMA, "sources": list(SOURCES),
           "format": "observation-jsonl-development" if observations else "opaque-development-bytes",
           "schedule": "synthetic-fixed-chunk-interval", "entries": entries}
    if schedule_sources is not None:
        run.update(schedule="observation-emission-time", duration_ns=(duration + 999) // 1000,
                   schedule_quantum_ns=schedule_quantum_ns)
    _dump(output / "run.json", run)


def _config(directory):
    config = json.loads((directory / "run.json").read_text())
    fields = {"schema", "sources", "format", "schedule", "entries"}
    if config.get("schedule") == "observation-emission-time":
        fields.add("duration_ns")
        if "schedule_quantum_ns" in config:
            fields.add("schedule_quantum_ns")
            quantum = config["schedule_quantum_ns"]
            if type(quantum) is not int or quantum < 0:
                raise ValueError("Invalid sender schedule quantum")
        if (type(config.get("duration_ns")) is not int or config["duration_ns"] <= 0
                or config.get("format") != "observation-jsonl-development"):
            raise ValueError("Invalid scheduled replay duration or format")
    if (set(config) != fields
            or config["schema"] != SCHEMA or config["sources"] != list(SOURCES)
            or config["format"] not in {"opaque-development-bytes", "observation-jsonl-development"}
            or config["schedule"] not in {"synthetic-fixed-chunk-interval", "observation-emission-time"}
            or set(config["entries"]) != set(SOURCES)):
        raise ValueError("Invalid run configuration")
    for entry in config["entries"].values():
        if (set(entry) != {"bytes", "chunks", "sha256"}
                or type(entry["bytes"]) is not int or entry["bytes"] < 0
                or type(entry["chunks"]) is not int or entry["chunks"] < 0
                or not isinstance(entry["sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("Invalid source receipt")
    return config


def _indices(directory, source, entry):
    offset = count = 0
    last = -1
    with (directory / (source + ".index.jsonl")).open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if (not isinstance(row, dict) or set(row) != {"offset", "length", "scheduled_ns"}
                    or any(type(row[k]) is not int for k in row)
                    or row["offset"] != offset or not 1 <= row["length"] <= MAX_CHUNK
                    or row["scheduled_ns"] < 0 or row["scheduled_ns"] < last):
                raise ValueError(f"Invalid index for {source} at chunk {count}")
            offset += row["length"]
            last = row["scheduled_ns"]
            count += 1
            yield row
    if offset != entry["bytes"] or count != entry["chunks"]:
        raise ValueError(f"Index length/count mismatch for {source}")


def _endpoints(base_port):
    if not 1 <= base_port <= 65529:
        raise ValueError("base port must leave room for seven endpoints")
    return {source: f"tcp://127.0.0.1:{base_port + i}" for i, source in enumerate(SOURCES)}


def _header(source, session, kind, sequence, length):
    return {"schema": SCHEMA, "source": source, "session": session,
            "kind": kind, "sequence": sequence, "length": length}


def _send(sock, header, payload=b""):
    sock.send_multipart([json.dumps(header, separators=(",", ":")).encode(), payload])


def _receive(sock):
    parts = sock.recv_multipart()
    if len(parts) != 2 or len(parts[0]) > 4096 or len(parts[1]) > MAX_CHUNK:
        raise ValueError("Invalid transport framing")
    header = json.loads(parts[0])
    if not isinstance(header, dict):
        raise ValueError("Invalid transport header")
    return header, parts[1]


def _socket(context, timeout_ms):
    sock = context.socket(zmq.PAIR)
    sock.setsockopt(zmq.LINGER, timeout_ms)
    sock.setsockopt(zmq.SNDHWM, 8)
    sock.setsockopt(zmq.RCVHWM, 8)
    sock.setsockopt(zmq.SNDTIMEO, timeout_ms)
    sock.setsockopt(zmq.RCVTIMEO, timeout_ms)
    return sock


def _lag_summary(histogram):
    total = sum(histogram.values())
    summary = {"samples": total}
    for percentile in (50, 95, 99, 100):
        rank = (total * percentile + 99) // 100
        seen = 0
        summary[f"p{percentile}_upper_ns"] = None
        for bucket, count in sorted(histogram.items()):
            seen += count
            if seen >= rank:
                summary[f"p{percentile}_upper_ns"] = (1 << bucket) - 1
                break
    return summary


def replay(directory, base_port, speed, timeout_ms, queue_size, *, metrics=None):
    if not math.isfinite(speed) or speed <= 0 or timeout_ms <= 0 or queue_size <= 0:
        raise ValueError("Speed, timeout and queue size must be positive")
    config = _config(directory)
    endpoints = _endpoints(base_port)
    if metrics is not None:
        lag = {source: Counter() for source in SOURCES}
        depth = dict.fromkeys(SOURCES, 0)
    session = uuid.uuid4().hex
    context = zmq.Context()
    queues = {source: queue.Queue(maxsize=queue_size) for source in SOURCES}
    ready = queue.Queue()
    errors = queue.Queue()
    abort = threading.Event()
    start = threading.Event()

    def worker(source):
        sock = _socket(context, timeout_ms)
        try:
            sock.bind(endpoints[source])
            header, payload = _receive(sock)
            if header != {"schema": SCHEMA, "kind": "ready", "source": source} or payload:
                raise ValueError(f"Invalid ready from {source}")
            ready.put(source)
            if not start.wait(timeout_ms / 1000) or abort.is_set():
                raise TimeoutError("Start barrier failed")
            seq = total = 0
            sha = hashlib.sha256()
            while not abort.is_set():
                try:
                    item = queues[source].get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                data, target = item
                _send(sock, _header(source, session, "data", seq, len(data)), data)
                if metrics is not None:
                    lag[source][max(0, time.monotonic_ns() - target).bit_length()] += 1
                sha.update(data)
                total += len(data)
                seq += 1
            if abort.is_set():
                return
            actual = {"bytes": total, "chunks": seq, "sha256": sha.hexdigest()}
            if actual != config["entries"][source]:
                raise ValueError(f"Input changed or digest mismatch: {source}")
            _send(sock, _header(source, session, "eos", seq, 0))
            ack, payload = _receive(sock)
            if ack != (_header(source, session, "ack", seq, 0) | actual) or payload:
                raise ValueError(f"Invalid receiver acknowledgement: {source}")
        except (OSError, ValueError, TimeoutError, zmq.ZMQError) as error:
            errors.put((source, str(error)))
            abort.set()
            start.set()
        finally:
            sock.close()

    threads = [threading.Thread(target=worker, args=(source,)) for source in SOURCES]
    for thread in threads:
        thread.start()

    def check():
        if abort.is_set():
            raise RuntimeError(f"Replay worker failed: {errors.get_nowait()}")

    def enqueue(source, data):
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Backpressure timeout: {source}")
            try:
                queues[source].put(data, timeout=min(remaining, 0.1))
                return
            except queue.Full:
                pass

    files = {}
    try:
        deadline = time.monotonic() + timeout_ms / 1000
        received = set()
        while len(received) < len(SOURCES):
            check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Not all sources became ready")
            try:
                received.add(ready.get(timeout=min(remaining, 0.1)))
            except queue.Empty:
                pass
        indices = {s: iter(_indices(directory, s, config["entries"][s])) for s in SOURCES}
        heap = []
        for source in SOURCES:
            files[source] = (directory / (source + ".raw")).open("rb")
            row = next(indices[source], None)
            if row is not None:
                heapq.heappush(heap, (row["scheduled_ns"], source, row))
        origin = time.monotonic_ns()
        start.set()
        def wait_until(scheduled):
            target = origin + int(scheduled / speed)
            while (remaining := target - time.monotonic_ns()) > 0:
                check()
                time.sleep(min(remaining / 1e9, 0.05))
            return target

        while heap:
            scheduled, source, row = heapq.heappop(heap)
            if "duration_ns" in config and scheduled > config["duration_ns"]:
                raise ValueError(f"Scheduled chunk after end of run: {source}")
            target = wait_until(scheduled)
            data = files[source].read(row["length"])
            if len(data) != row["length"]:
                raise ValueError(f"Truncated input: {source}")
            enqueue(source, (data, target))
            if metrics is not None:
                depth[source] = max(depth[source], queues[source].qsize())
            row = next(indices[source], None)
            if row is not None:
                heapq.heappush(heap, (row["scheduled_ns"], source, row))
        if "duration_ns" in config:
            wait_until(config["duration_ns"])
        for source in SOURCES:
            if files[source].read(1):
                raise ValueError(f"Unexpected trailing bytes: {source}")
            enqueue(source, None)
        for thread in threads:
            thread.join(timeout_ms / 1000 + 1)
        check()
        if any(thread.is_alive() for thread in threads):
            raise TimeoutError("Receiver acknowledgement timed out")
        if metrics is not None:
            metrics.update(elapsed_to_all_acks_ns=time.monotonic_ns() - origin, speed=speed,
                           queue_capacity=queue_size, scheduled_duration_ns=config.get("duration_ns"),
                           schedule_quantum_ns=config.get("schedule_quantum_ns", 0),
                           sources={source: {**config["entries"][source],
                                             "sampled_queue_depth_max": depth[source],
                                             "schedule_to_socket_send_return": _lag_summary(lag[source])}
                                    for source in SOURCES})
        return session
    finally:
        abort.set()
        start.set()
        for stream in files.values():
            stream.close()
        for thread in threads:
            thread.join(timeout_ms / 1000 + 1)
        context.term()


def receive(output, base_port, timeout_ms):
    if timeout_ms <= 0:
        raise ValueError("timeout must be positive")
    endpoints = _endpoints(base_port)
    output.mkdir(parents=True, exist_ok=False)
    context = zmq.Context()
    errors = queue.Queue()
    receipts = queue.Queue()

    def worker(source):
        sock = _socket(context, timeout_ms)
        try:
            sock.connect(endpoints[source])
            _send(sock, {"schema": SCHEMA, "kind": "ready", "source": source})
            sha = hashlib.sha256()
            seq = total = 0
            session = None
            with (output / (source + ".raw")).open("xb") as stream:
                while True:
                    header, data = _receive(sock)
                    if session is None:
                        session = header.get("session")
                    if not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{32}", session):
                        raise ValueError("Invalid session")
                    if header == _header(source, session, "eos", seq, 0) and not data:
                        break
                    if (header != _header(source, session, "data", seq, len(data))
                            or not data):
                        raise ValueError(f"Invalid sequence or payload for {source}")
                    stream.write(data)
                    sha.update(data)
                    total += len(data)
                    seq += 1
                stream.flush()
            receipt = {"bytes": total, "chunks": seq, "sha256": sha.hexdigest()}
            _send(sock, _header(source, session, "ack", seq, 0) | receipt)
            receipts.put((source, session, receipt))
        except (OSError, ValueError, zmq.ZMQError) as error:
            errors.put((source, str(error)))
        finally:
            sock.close()

    threads = [threading.Thread(target=worker, args=(source,)) for source in SOURCES]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    context.term()
    if not errors.empty():
        raise RuntimeError(f"Receiver failed: {errors.get_nowait()}")
    rows = [receipts.get_nowait() for _ in SOURCES]
    if len({session for _, session, _ in rows}) != 1:
        raise ValueError("Sources belong to different sessions")
    _dump(output / "receipt.json", {"schema": SCHEMA, "session": rows[0][1],
                                    "entries": {source: receipt for source, _, receipt in rows},
                                    "persistence": "closed-and-flushed-not-fsynced"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--input-dir", type=Path, required=True)
    prep.add_argument("--output-dir", type=Path, required=True)
    prep.add_argument("--chunk-size", type=int, default=65536)
    prep.add_argument("--interval-ns", type=int, default=0)
    prep.add_argument("--schedule-quantum-ns", type=int, default=0,
                      help="Round MOSAIX emission times up for batching, capped at run end")
    prep.add_argument("--observations", action="store_true",
                      help="validate and copy the seven-source observation export only")
    send = sub.add_parser("send")
    send.add_argument("--input-dir", type=Path, required=True)
    send.add_argument("--base-port", type=int, default=27000)
    send.add_argument("--speed", type=float, default=1.0)
    send.add_argument("--timeout-ms", type=int, default=10000)
    send.add_argument("--queue-size", type=int, default=8)
    send.add_argument("--metrics", type=Path, help="Write sender timing and queue statistics after all ACKs")
    recv = sub.add_parser("receive")
    recv.add_argument("--output-dir", type=Path, required=True)
    recv.add_argument("--base-port", type=int, default=27000)
    recv.add_argument("--timeout-ms", type=int, default=10000)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.input_dir, args.output_dir, args.chunk_size, args.interval_ns,
                    args.observations, schedule_quantum_ns=args.schedule_quantum_ns)
        elif args.command == "send":
            metrics = {} if args.metrics is not None else None
            session = replay(args.input_dir, args.base_port, args.speed, args.timeout_ms,
                             args.queue_size, metrics=metrics)
            if args.metrics is not None:
                _dump(args.metrics, {"session": session, **metrics})
            print(session)
        else:
            receive(args.output_dir, args.base_port, args.timeout_ms)
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, zmq.ZMQError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

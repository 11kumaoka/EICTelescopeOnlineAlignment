"""Exercise MXCR -> online builder -> ETFB v2 -> actual EICrecon Timeslices."""
import argparse
from fractions import Fraction
from itertools import zip_longest
import json
import sys
import os
from pathlib import Path
import subprocess
import tempfile
import time

from geometry.mosaix.cellid import encode
from mosaixReplayer.mxcr_export import SYNC_SCHEMA, data_record, header
from mosaixReplayer.online_tf_zmq import run_builder, send_input
from mosaixReplayer.opaque_replay import SOURCES
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA
from validation.benchmark_tf_builder import acquisition


def produce(endpoint, count, rate):
    sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition(count),
            "logical_tile_to_gta": {s: list(range(12)) for s in SOURCES[:-1]}}
    chips = {s: s for s in SOURCES[:-1]}
    profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)
    sequences = dict.fromkeys(SOURCES, 0)
    board = SOURCES[-1]
    start = 0

    def row(source, kind, tick, **fields):
        data = dict(schema=MOSAIX_OBSERVATION_SCHEMA, kind=kind, source_id=source,
                    clock_counter=tick % 2**32, sequence=sequences[source], **fields)
        sequences[source] += 1
        return "sync", source, json.dumps(data).encode()

    def events():
        nonlocal start
        yield row(board, "periodic_trigger", 0, periodic_id=0)
        for layer, source in enumerate(SOURCES[:-1]):
            yield "mxcr", source, header({"source": {"chip_index": layer, "chip_name": source}})
            yield row(source, "periodic_trigger", 0, local_trigger_count=1)
            yield row(source, "sync_boundary", 0, local_sync_count=0)
        start = time.monotonic()
        for i in range(count):
            delay = start + i / rate - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if i == 0:  # A legacy input must not turn the empty TF into a hit event.
                yield row(board, "physics_trigger", 50_000, physics_count=1, pattern=1)
            yield row(board, "periodic_trigger", (i+1)*100_000, periodic_id=(i+1) % 65536)
            for layer, source in enumerate(SOURCES[:-1]):
                pixels = [(layer, 12), (layer, 13)] if i == 1 else [(layer, 12)] if i else []
                packet = b"".join(data_record(tile, i, 12*i+tile, pixels if tile == layer else [], profile)
                                  for tile in range(12))
                yield "mxcr", source, packet
                tick = (i+1)*40_000
                yield row(source, "periodic_trigger", tick, local_trigger_count=(i+2) % 65536)
                yield row(source, "sync_boundary", tick, local_sync_count=(i+1) % 65536)
                for pixel in range(len(pixels)):
                    yield row(source, "pixel_data", tick, packet=12*i+layer, pixel=pixel,
                              local_sync_count=i % 65536, local_trigger_count=(i+2) % 65536,
                              signal=100+layer+pixel)
            for source in SOURCES:
                if i == count-1 and source == "layer4":
                    continue
                yield "watermark", source, json.dumps({"frame": i}).encode()

    send_input(sync, chips, events(), endpoint, 30000, batch=True)
    return start, time.monotonic()


def verify(before, after, count, saved):
    seen = total_hits = 0
    crossing = missing_marker = False
    with before.open() as left, after.open() as right:
        for i, (sent, received) in enumerate(zip_longest(left, right)):
            if sent is None or received is None:
                raise ValueError("different parent counts")
            event, run, ns, weight, actual, metadata = json.loads(received)
            parent = json.loads(sent)
            tf = parent["frame"]
            expected_ns = tf["board_start_tick"] * 10**9 // parent["board_hz"]
            if metadata + "\n" != sent or [event, run, ns, weight] != [i, 42, expected_ns, 1.0]:
                raise ValueError(f"changed parent metadata or EventHeader at {i}")
            if tf["board"]["physics_triggers"] or tf["index"] != i:
                raise ValueError("unexpected trigger or index")
            if not saved and i == 0 and tf["occupancy"] != "empty":
                raise ValueError("empty TF lost")
            if not saved and i == count-1 and tf["publication"] != {"reason": "timeout", "missing_watermarks": ["layer4"]}:
                raise ValueError("missing watermark lost")
            missing_marker |= "missing_periodic_marker" in tf["layers"]["layer2"]["issues"]
            expected = []
            for layer in range(6):
                for window in tf["layers"][f"layer{layer}"]["windows"]:
                    if window["board_end_tick"] is not None:
                        crossing |= Fraction(*window["board_end_tick"]) > tf["board_end_tick"]
                    offset = Fraction(*window["board_start_tick"]) - tf["board_start_tick"]
                    ps = int(offset * 10**12 / parent["board_hz"])
                    for hit in window["hits"] + window["late_hits"]:
                        cell = encode(layer, hit["tile"], hit["pixel_x"], hit["pixel_z"])
                        expected.append([cell, hit["signal"], ps])
            total_hits += len(actual)
            if actual != expected or (not saved and len(actual) != (0 if i == 0 else 12 if i == 1 else 6)):
                raise ValueError(f"hit order, count or values changed at {i}")
            seen += 1
    if saved and (not crossing or not missing_marker or total_hits != 4):
        raise ValueError("saved replay lost a crossing window, missing marker or hit")
    if seen != count:
        raise ValueError("missing JEvents")


def check(build, root, count, rate, saved):
    build = build.resolve()
    env = dict(os.environ)
    env["JANA_PLUGIN_PATH"] = str(build) + ":" + env.get("JANA_PLUGIN_PATH", "")
    before, after = root / "sent.jsonl", root / "received.jsonl"
    ready, eos = root / "ready.json", root / "eos.json"
    endpoint = "ipc://" + str(root / "etfb.sock")
    incoming = "ipc://" + str(root / "input.sock")
    command = ["eicrecon", "-Pplugins_to_ignore=default", "-Pplugins=log,TelescopeStreaming,MosaixParentAudit",
               "-Pnthreads=1", "-Pmosaix_audit:output=" + str(after), "-Ptelescope_zmq_source:run_id=test",
               "-Ptelescope_zmq_source:ready_file=" + str(ready), "-Ptelescope_zmq_source:eos_file=" + str(eos),
               "mosaix-tf-ack:" + endpoint]
    with (root / "eicrecon.log").open("x") as log, subprocess.Popen(
            command, env=env, stdout=log, stderr=subprocess.STDOUT) as process:
        try:
            deadline = time.monotonic() + 60
            while not ready.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("EICrecon failed to open source")
                time.sleep(.05)
            if saved:
                from mosaixReplayer.tests.test_temp_tf import TempTFTest
                fixture = TempTFTest()
                rows, config = fixture.build_fixture(root / "fixture", True)
                fixture.make_mxcr_export(root / "export", rows, config)
                count = 3
                producer = [sys.executable, "-m", "mosaixReplayer.online_replay", "--input",
                            str(root / "export"), "--endpoint", incoming, "--interval-ms", "1"]
            else:
                producer = [sys.executable, "-m", "validation.check_mosaix_parent",
                            "--produce", incoming, "--frames", str(count), "--rate", str(rate)]
            with subprocess.Popen(producer, stdout=subprocess.PIPE) as source:
                built, _ = run_builder(incoming, endpoint, root / "builder", run_number=42,
                                       etfb_sender=build / "streaming_zeromq/MosaixTimeframeSender",
                                       capture=before, io_timeout_ms=30000)
                result = source.communicate(timeout=30)[0]
                if source.returncode:
                    raise RuntimeError("input replay failed")
                if not saved:
                    start, stop = json.loads(result)
            if process.wait(timeout=60) or built != count:
                raise RuntimeError("builder or EICrecon failed")
            finished = time.monotonic()
        finally:
            if process.poll() is None:
                process.kill()
    receipt = json.loads(eos.read_text())
    if receipt["data_messages_emitted"] != count or receipt["timeframe_wire_schema_version"] != 2:
        raise ValueError("wrong EICrecon EOS receipt")
    verify(before, after, count, saved)
    if saved:
        print(json.dumps(dict(verified=count, saved_replay=True)))
        return
    print(json.dumps(dict(verified=count, input_target_hz=rate, through_transport_eos_hz=count/(stop-start),
                          through_eicrecon_exit_hz=count/(finished-start))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=Path("build/tf"))
    parser.add_argument("--frames", type=int, default=4)
    parser.add_argument("--rate", type=float, default=1000)
    parser.add_argument("--saved-fixture", action="store_true")
    parser.add_argument("--produce", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.produce:
        print(json.dumps(produce(args.produce, args.frames, args.rate)))
        sys.exit()
    if args.frames < 3 or args.rate <= 0:
        parser.error("need at least three frames and positive rate")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        try:
            check(args.build, root, args.frames, args.rate, args.saved_fixture)
        except Exception:
            print((root / "eicrecon.log").read_text()[-4000:])
            raise

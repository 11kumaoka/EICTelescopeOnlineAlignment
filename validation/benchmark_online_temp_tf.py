"""Measure paced empty-window online TempTF throughput and verify every output."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import resource
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time

from mosaixReplayer.mxcr_export import SYNC_SCHEMA, data_record, header
from mosaixReplayer.online_tf_zmq import receive_frames, run_builder, send_input
from mosaixReplayer.opaque_replay import SOURCES
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA
from simulation.timeframe_timing import TimingPlan


def benchmark(count, rate, port):
    if count < 2 or rate <= 0:
        raise ValueError("Expected at least two TFs and a positive rate")
    config = json.loads(Path("simulation/config/mosaix_timeframe_timing_assumed.json").read_text())
    for sensor in config["sensors"]:
        sensor.update(nominal_hz=40_000_000, sync_period_ticks=40_000, initial_counter=0,
                      drift_ppb=0, phase_ps=0, sync_phase_ticks=0)
    acquisition = TimingPlan(config, stop_ps=(count + 1) * 1_000_000_000).acquisition_config()
    sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition,
            "logical_tile_to_gta": {f"layer{i}": list(range(12)) for i in range(6)}}
    chips = {source: source for source in SOURCES[:-1]}
    profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)
    received = 0
    first = last = max_gap = max_lag = 0
    finished = Event()
    sender_lag = 0
    start = [None]

    def on_frame(frame):
        nonlocal received, first, last, max_gap, max_lag
        if frame["index"] != received or frame["publication"]["reason"] != "watermark":
            raise ValueError("Unexpected frame index or incomplete publication")
        if frame["occupancy"] != "empty" or frame["completeness"] != "complete":
            raise ValueError("Expected a complete empty TF")
        now = time.monotonic()
        if received:
            max_gap = max(max_gap, now - last)
        else:
            first = now
        received += 1
        last = now
        max_lag = max(max_lag, now - start[0] - received / rate)
        if received == count:
            finished.set()

    def row(source, sequence, kind, clock, **fields):
        return json.dumps(dict(schema=MOSAIX_OBSERVATION_SCHEMA, source_id=source, sequence=sequence,
                               kind=kind, clock_counter=clock, **fields), separators=(",", ":")).encode()

    def events():
        nonlocal sender_lag
        for layer, source in enumerate(SOURCES[:-1]):
            yield "mxcr", source, header({"source": {"chip_index": layer, "chip_name": chips[source]}})
        yield "sync", SOURCES[-1], row(SOURCES[-1], 0, "periodic_trigger", 0, periodic_id=0)
        for source in SOURCES[:-1]:
            yield "sync", source, row(source, 0, "periodic_trigger", 0, local_trigger_count=1)
            yield "sync", source, row(source, 1, "sync_boundary", 0, local_sync_count=0)
        start[0] = time.monotonic()
        for index in range(count):
            target = start[0] + (index + 1) / rate
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            sender_lag = max(sender_lag, time.monotonic() - target)
            board = SOURCES[-1]
            yield "sync", board, row(board, index + 1, "periodic_trigger",
                                      (index + 1) * 100_000, periodic_id=index + 1)
            for source in SOURCES[:-1]:
                packet = b"".join(data_record(tile, index, 12 * index + tile, [], profile)
                                  for tile in range(12))
                yield "mxcr", source, packet
                yield "sync", source, row(source, 2 * index + 2, "periodic_trigger",
                                          (index + 1) * 40_000, local_trigger_count=index + 2)
                yield "sync", source, row(source, 2 * index + 3, "sync_boundary",
                                          (index + 1) * 40_000, local_sync_count=index + 1)
            for source in SOURCES:
                yield "watermark", source, json.dumps({"frame": index}).encode()
        if not finished.wait(180):
            raise TimeoutError("Not all TFs arrived before input EOS")

    input_endpoint = f"tcp://127.0.0.1:{port}"
    output_endpoint = f"tcp://127.0.0.1:{port + 1}"
    with TemporaryDirectory() as temp, ThreadPoolExecutor(max_workers=3) as pool:
        root = Path(temp)
        sink = pool.submit(receive_frames, output_endpoint, root / "frames.jsonl", 180_000, on_frame=on_frame)
        builder = pool.submit(run_builder, input_endpoint, output_endpoint, root / "builder",
                              timeout_ms=180_000, io_timeout_ms=180_000)
        sender = pool.submit(send_input, sync, chips, events(), input_endpoint, 180_000)
        sender.result()
        built, _ = builder.result()
        actual = sink.result()
        with (root / "frames.jsonl").open() as stream:
            saved = sum(1 for line in stream if json.loads(line))
    if built != count or actual != count or saved != count:
        raise ValueError("Lost or duplicated TFs")
    elapsed = last - first
    sustained = count / (last - start[0])
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"frames": count, "target_hz": rate, "received_hz": (count - 1) / elapsed,
            "sustained_hz": sustained, "peak_mib": rss / (2**20 if sys.platform == "darwin" else 1024),
            "receive_elapsed_s": elapsed, "max_sender_lag_ms": sender_lag * 1000,
            "max_delivery_lag_ms": max_lag * 1000, "max_interframe_gap_ms": max_gap * 1000}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=1000)
    parser.add_argument("--rate", type=float, default=1000)
    parser.add_argument("--port", type=int, default=31580)
    args = parser.parse_args()
    result = benchmark(args.frames, args.rate, args.port)
    print(json.dumps(result, sort_keys=True))
    if result["sustained_hz"] < args.rate:
        raise SystemExit("Target receive rate not achieved")


if __name__ == "__main__":
    main()

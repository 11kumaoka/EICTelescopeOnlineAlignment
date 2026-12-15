"""Measure normalized online TF assembly in a fresh process per run."""
import argparse
import json
from pathlib import Path
import resource
import sys
from time import perf_counter

from mosaixReplayer.online_tf import OnlineTFBuilder
from mosaixReplayer.opaque_replay import SOURCES
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA
from simulation.timeframe_timing import TimingPlan


def acquisition(count):
    config = json.loads(Path("simulation/config/mosaix_timeframe_timing_assumed.json").read_text())
    for sensor in config["sensors"]:
        sensor.update(nominal_hz=40_000_000, sync_period_ticks=40_000, initial_counter=0,
                      drift_ppb=0, phase_ps=0, sync_phase_ticks=0)
    return TimingPlan(config, stop_ps=(count + 1) * 1_000_000_000).acquisition_config()


def marker_rows(i):
    def row(source, sequence, kind, clock, **fields):
        return dict(schema=MOSAIX_OBSERVATION_SCHEMA, source_id=source, sequence=sequence,
                    kind=kind, clock_counter=clock % 2**32, **fields)

    yield row(SOURCES[-1], i, "periodic_trigger", i * 100_000, periodic_id=i % 65536)
    for source in SOURCES[:-1]:
        yield row(source, 2*i, "periodic_trigger", i * 40_000, local_trigger_count=(i+1) % 65536)
        yield row(source, 2*i+1, "sync_boundary", i * 40_000, local_sync_count=i % 65536)


def benchmark(count, snapshot=False, batch_size=1):
    if count < 2 or batch_size < 1:
        raise ValueError("Expected at least two TFs and a positive batch size")
    builder = OnlineTFBuilder(acquisition(count))
    published = 0
    start = perf_counter()
    for i in range(count + 1):
        if snapshot and i == count:
            start = perf_counter()
        for row in marker_rows(i):
            builder.observation(row, 0)
        if not i or (snapshot and i < count - 1) or (not snapshot and i < count and i % batch_size):
            continue
        for source in SOURCES:
            builder.watermark(source, i-1)
        frames = builder.ready(0)
        expected = i - published
        published = i
        if len(frames) != expected or any(
                frame["index"] != j or frame["completeness"] != "complete"
                or frame["occupancy"] != "empty" or frame["publication"]["reason"] != "watermark"
                for j, frame in enumerate(frames, i-expected)):
            raise ValueError("Incorrect frame publication")
        del frames
    elapsed = perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if hasattr(builder, "close"):
        builder.close()
    return dict(count=count, snapshot=snapshot, batch_size=batch_size, seconds=elapsed,
                hz=(1 if snapshot else count)/elapsed,
                peak_mib=rss / (2**20 if sys.platform == "darwin" else 1024))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--batch-size", type=int, default=1)
    print(json.dumps(benchmark(**vars(parser.parse_args()))))

"""Send MXTF over TCP and compare actual EICrecon Timeslice collections and snapshots."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import encode
from validation.check_direct_mxcr import wait_ready


def verify(directory, width):
    records = sorted(json.loads(line) for line in (directory / "parents.jsonl").read_text().splitlines())
    first = [(i, i, 155, 443, i) for i in range(6)]
    frames = [first + first[-1:], [], [(4, 0, 12, 34, 3), (4, 0, 12, 34, 4)],
              [(0, 11, 0, 0, 100)]]
    for tf, (hits, record) in enumerate(zip(frames, records, strict=True)):
        event, run, timestamp, weight, raw, metadata, windows, assignment = record
        if [event, run, timestamp, weight] != [tf, 42, 0, 1] or assignment != [tf, int(tf >= 2)]:
            raise ValueError(f"wrong parent identity or alignment: {record}")
        if json.loads(metadata) != dict(schema="mosaix-common-tf-v1", time_basis="tf_relative_window",
                                        timeframe_id=tf, integration_window_ps=width):
            raise ValueError(f"wrong PODIO metadata: {metadata}")
        for hit, value, timing in zip(hits, raw, windows, strict=True):
            layer, tile, col, row, window = hit
            start = window * width
            if value != [encode(layer, tile, col, row), 1, start if start < 2**31 else -(2**31)]:
                raise ValueError(f"wrong RawTrackerHit in TF {tf}: {value}")
            if timing != [layer, window, start, 10**12, width, 10**12]:
                raise ValueError(f"wrong MosaixTimeframeInfo in TF {tf}: {timing}")
    progress = json.loads((directory / "progress.json").read_text())
    eos = json.loads((directory / "eos.json").read_text())
    if (progress["payload_encoding"], progress["data_messages_emitted"], progress["last_event_number"],
            progress["last_run_number"], progress["last_data_sequence"]) != ("mxtf-flatbuffers", 4, 3, 42, 3):
        raise ValueError(progress)
    if (eos["payload_encoding"], eos["stream_id"], eos["eos_sequence"],
            eos["data_messages_emitted"]) != ("mxtf-flatbuffers", 73, 4, 4):
        raise ValueError(eos)
    print(f"{directory.name}: 4 TF, 4 Timeslices, 10 hits, width {width} ps, versions 0,0,1,1")


def check(build, provider, output, threads, invalid=False):
    directory = output / ("invalid" if invalid else f"threads-{threads}")
    directory.mkdir()
    env = os.environ | {"JANA_PLUGIN_PATH": f'{build}:{os.getenv("JANA_PLUGIN_PATH", "")}'}
    plugins = ["log", "TelescopeStreaming", "MosaixParentAudit"]
    source = "-Ptelescope_zmq_source:"
    parameters = [f"-Pnthreads={threads}", f"-Pmosaix_audit:output={directory}/parents.jsonl",
                  source + "run_id=mxtf-test", source + "high_water_mark=1",
                  source + "run_number=42", source + "progress_interval_events=1"]
    for name in ("ready", "progress", "eos"):
        parameters.append(f"{source}{name}_file={directory}/{name}.json")
    if threads == 4:
        parameters.append(source + "integration_window_ps=25000000")
    if not invalid:
        env.update(LD_PRELOAD=str(provider), LD_LIBRARY_PATH=f'{build}:{os.getenv("LD_LIBRARY_PATH", "")}')
        plugins.extend(["dd4hep", "evaluator", "acts", "algorithms_init", "beam"])
        parameters.extend([f"-Pdd4hep:xml_files={output}/mosaix.xml", "-Pacts:MaterialMap=",
                           "-PMosaixSplitting:eventAlignment=1", source + "alignment_first_sequence=2",
                           source + f"alignment_volume={encode(4, 0, 0, 0)}",
                           source + "alignment_global_y_mm=0.005"])
    command = ["eicrecon", "-Pplugins_to_ignore=default", "-Pplugins=" + ",".join(plugins),
               *parameters, "mosaix-mxtf-ack:tcp://127.0.0.1:*"]
    log_path = directory / "eicrecon.log"
    with log_path.open("x") as log, subprocess.Popen(
            command, env=env, stdout=log, stderr=subprocess.STDOUT) as process:
        try:
            ready = directory / "ready.json"
            wait_ready(ready, process)
            receipt = json.loads(ready.read_text())
            if (receipt["payload_encoding"], receipt["protocol"]) != ("mxtf-flatbuffers", "ack-v3"):
                raise ValueError(receipt)
            sender = [build / "MosaixMxtfTestSender", receipt["bound_endpoint"]]
            subprocess.run(sender + (["--invalid"] if invalid else []), check=True, timeout=30)
            status = process.wait(timeout=60)
        finally:
            if process.poll() is None:
                process.kill()
    if invalid:
        if (not status or "invalid MOSAIX FlatBuffer" not in log_path.read_text() or
                (directory / "parents.jsonl").stat().st_size or (directory / "eos.json").exists() or
                json.loads((directory / "progress.json").read_text())["data_messages_emitted"]):
            raise ValueError("corrupt MXTF was not rejected cleanly")
        print("invalid MXTF rejected without ACK, JEvent or EOS")
    elif status:
        raise RuntimeError(f"EICrecon failed, see {log_path}")
    else:
        verify(directory, 25_000_000 if threads == 4 else 50_000_000)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--aligned-provider", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root / "mosaix.xml", acts_metadata=True)
    for workers, bad in [(1, False), (4, False), (1, True)]:
        check(args.build.resolve(), args.aligned_provider.resolve(strict=True), root, workers, bad)

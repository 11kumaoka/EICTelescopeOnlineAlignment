"""Read live MXTF snapshots from outside EICrecon and compare with Step 1.5."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import time

import ROOT

from geometry.mosaix import Geometry
from validation.check_mosaix_children import write_fixture
from validation.check_mosaix_monitoring import compare_bins
from validation.check_mosaix_monitoring_tracking import check, replay, records


def require(condition, message):
    if not condition:
        raise ValueError(message)


def latest(directory):
    return json.loads((directory / "latest.json").read_text())


def read_snapshot(directory, meta, aligned=True, run_id="mxtf-monitor"):
    name = meta["file"]
    require(name == f'snapshot_{meta["snapshot_id"]:06d}.root', meta)
    source = ROOT.TFile.Open(str(directory / name))
    require(source and not source.IsZombie() and not source.TestBit(ROOT.TFile.kRecovered), name)
    require(json.loads(source.Get("snapshot_metadata").GetString().Data()) == meta, meta)
    count = meta["timeframes"]
    require(meta["run_id"] == run_id and meta["run_numbers"] == {"42": count}
            and meta["reference_layer"] == 0 and meta["captured_unix_ms"] > 0, meta)
    versions = meta["alignment_versions"]
    require(sum(versions.values()) == count, versions)
    if not aligned:
        require(versions == {"unassigned": count}, versions)
    elif count == 5:
        require(versions == {"0": 2, "1": 3}, versions)
    require(source.Get("timeframes").GetBinContent(1) == count, meta)
    names = {key.GetName() for key in source.GetListOfKeys()} - {"snapshot_metadata"}
    selectable = {f"corr_{a}{tag}_pair{i}_l{j}" for a in "xy" for tag in ("", "_w0", "_w1", "_w2")
                  for i in range(1, 6) for j in range(i+2, 6)}
    require(selectable <= names and len(names) == 106 + len(selectable) and names == meta["entries"].keys(), names)
    for i in range(6):
        require(meta["entries"][f"raw_hits_per_tf_l{i}"] == count, meta)
    for key in names:
        require(source.Get(key).GetEntries() == meta["entries"][key], key)
    return source


def live_send(command, receiver, directory, workers):
    previous = None
    with subprocess.Popen([*command, "--stepped"], stdin=subprocess.PIPE) as sender:
        try:
            for count, hits in [(1, 7), (3, 9), (5, 16)]:
                deadline = time.monotonic() + 30
                reads = 0
                while True:
                    require(receiver.poll() is None and sender.poll() is None, "Premature exit")
                    require(time.monotonic() < deadline, f"Timeout waiting for TF count {count} in {directory}")
                    if (directory / "latest.json").exists():
                        meta = latest(directory)
                        if meta["timeframes"] == count:
                            break
                        if previous:
                            # Reopen the last published file while new data are arriving.
                            old = read_snapshot(directory, previous)
                            old.Close()
                            reads += 1
                    time.sleep(.02)
                require(not (directory.parent / f"mxtf-{workers}-on/eos.json").exists(), "Early EOS")
                source = read_snapshot(directory, meta)
                source.Close()
                entries = sum(meta["entries"][f"hit_xy_l{i}"] for i in range(6))
                require(entries == hits, meta)
                if previous:
                    require(meta["snapshot_id"] > previous["snapshot_id"] and reads > 0, meta)
                    require(hashlib.sha256((directory / previous["file"]).read_bytes()).digest() == digest,
                            "Published snapshot changed")
                print(f"{workers} workers before EOS: {meta['file']} TF={count} hits={hits} rereads={reads}")
                previous = meta
                digest = hashlib.sha256((directory / meta["file"]).read_bytes()).digest()
                if count == 1:
                    first = directory / meta["file"]
                if count == 5:
                    deadline = time.monotonic() + 8
                    while first.exists() and time.monotonic() < deadline:
                        time.sleep(.05)
                    require(not first.exists() and latest(directory) == meta, "Retention failed")
                sender.stdin.write(b"\n")
                sender.stdin.flush()
            require(sender.wait(timeout=30) == 0, "Sender failed")
        finally:
            if sender.poll() is None:
                sender.kill()


def parameters(directory, interval=.25):
    return ["-PMosaixMonitoring:snapshotEnabled=1",
            f"-PMosaixMonitoring:snapshotDirectory={directory}",
            f"-PMosaixMonitoring:snapshotIntervalSeconds={interval}",
            "-PMosaixMonitoring:snapshotRetentionSeconds=3"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--aligned-provider", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--benchmark", type=int, default=0, metavar="TRACKS")
    args = parser.parse_args()
    build, provider = args.build.resolve(), args.aligned_provider.resolve(strict=True)
    root = args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root / "geometry.xml", acts_metadata=True)

    def prepare(name):
        path = root / name
        path.mkdir()
        (path / "geometry.xml").symlink_to(root / "geometry.xml")
        return path

    ROOT.gROOT.SetBatch(True)
    for workers in (1, 4):
        live = prepare(f"live-{workers}")
        directory = live / "snapshots"
        out = replay(build, provider, live, "mxtf", workers, True, extra=parameters(directory),
                     send=lambda cmd, proc: live_send(cmd, proc, directory, workers))
        result, final = check(out, "mxtf", True)
        last = read_snapshot(directory, latest(directory))
        compare_bins(final, last)
        last.Close()
        require(not list(directory.glob("*.tmp")), "Temporary files remain")
        baseline = prepare(f"baseline-{workers}")
        for monitoring in (False, True):
            out = replay(build, provider, baseline, "mxtf", workers, monitoring)
            expected, original = check(out, "mxtf", monitoring)
            require(result == expected, "Reconstruction changed")
            if monitoring:
                compare_bins(original, final)
                original.Close()
        final.Close()
        print(f"{workers} workers: identical reconstruction, final snapshot and original ROOT bins")

    path = prepare("unaligned")
    directory = path / "snapshots"
    # Simulate reuse after retention has already removed the lowest IDs.
    directory.mkdir()
    old = directory / "snapshot_000008.root"
    old.write_bytes((root / "live-1/snapshots" / latest(root / "live-1/snapshots")["file"]).read_bytes())
    digest = hashlib.sha256(old.read_bytes()).digest()
    out = replay(build, provider, path, "mxtf", 1, True, aligned=False, extra=parameters(directory, 600))
    require(latest(directory)["snapshot_id"] == 9 and hashlib.sha256(old.read_bytes()).digest() == digest,
            "Reused ID or modified existing ROOT file")
    last = read_snapshot(directory, latest(directory), aligned=False)
    final = ROOT.TFile.Open(str(out / "monitoring.root"))
    compare_bins(final, last)
    require(latest(directory)["timeframes"] == 5, "Missing EOS flush")
    final.Close()
    last.Close()
    print("Unassigned alignment and immediate EOS flush verified")

    path = prepare("failure")
    directory = path / "snapshots"
    directory.mkdir()
    (directory / "latest.json").mkdir()  # Reject the atomic rename after ROOT close.
    out = replay(build, provider, path, "mxtf", 4, True, extra=parameters(directory))
    result, final = check(out, "mxtf", True)
    final.Close()
    require(result == expected and "snapshot failed" in (out / "eicrecon.log").read_text()
            and set(directory.iterdir()) == {directory / "latest.json", *directory.glob("statistics-*.jsonl")},
            "Publication failure handling")
    history, = directory.glob("statistics-*.jsonl")
    final_sample = json.loads(history.read_text().splitlines()[-1])
    require(final_sample["final"] and final_sample["processed"] == 5, "Independent statistics flush")
    print("Publication error logged, clean directory and unchanged reconstruction through EOS")

    path = prepare("etfb")
    write_fixture(path / "export")
    directory = path / "snapshots"
    expected, _ = check(replay(build, provider, path, "etfb", 4, False), "etfb", False)
    out = replay(build, provider, path, "etfb", 4, True, extra=parameters(directory))
    result, final = check(out, "etfb", True)
    require(result == expected, "ETFB reconstruction changed")
    last = read_snapshot(directory, latest(directory), run_id="direct-mxcr")
    compare_bins(final, last)
    last.Close()
    final.Close()
    print("ETFB snapshot, final bins and reconstruction verified")

    if args.benchmark:
        baseline_tracks = None
        rates = {False: [], True: []}
        for index, enabled in enumerate((False, True, True, False, False, True)):
            path = prepare(f"bench-{index}-{'on' if enabled else 'off'}")
            directory = path / "snapshots"

            def send(command, receiver):
                start = time.monotonic()
                subprocess.run([*command, "--benchmark", str(args.benchmark)], check=True, timeout=180)
                require(receiver.wait(timeout=60) == 0, "Benchmark failed")
                elapsed = time.monotonic() - start
                rates[enabled].append((args.benchmark + 4) / elapsed)
                print(f"snapshot={enabled} sender start through receiver exit: {elapsed:.3f}s, "
                      f"{(args.benchmark + 4) / elapsed:.2f} TF/s")

            # Keep a whole burst in the receiver FIFO to limit ACK timing noise.
            params = [f"-Ptelescope_zmq_source:high_water_mark={args.benchmark + 5}"]
            if enabled:
                params.extend(parameters(directory, 2))
            out = replay(build, provider, path, "mxtf", 4, True, send=send, extra=params)
            tracks = records(out, "tracks")
            require(len(tracks) == args.benchmark and all(len(t["resolvedTracks"]) == 1 for t in tracks),
                    "Missing benchmark tracks")
            if baseline_tracks is None:
                baseline_tracks = tracks
            require(tracks == baseline_tracks, "Benchmark reconstruction changed")
            if enabled:
                require(latest(directory)["timeframes"] == args.benchmark + 4, "Missing last snapshot")
                print(f'published {latest(directory)["snapshot_id"]} snapshots')
        for enabled, values in rates.items():
            print(f"snapshot={enabled} median={statistics.median(values):.2f} TF/s")


if __name__ == "__main__":
    main()

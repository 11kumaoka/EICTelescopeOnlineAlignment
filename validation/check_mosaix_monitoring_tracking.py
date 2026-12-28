"""Compare Unfold, seeding and ACTS with and without parent monitoring on ETFB and MXTF."""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import encode
from validation.check_direct_mxcr import run, wait_ready
from validation.check_mosaix_children import pixels, verify_tracking, write_fixture
from validation.check_mosaix_monitoring import compare_bins, read_root


def run_mxtf(build, output, workers, plugins, params, env, *, send=None):
    output.mkdir()
    ready = output / "ready.json"
    command = ["eicrecon", "-Pplugins_to_ignore=default",
               "-Pplugins=log,TelescopeStreaming," + ",".join(plugins), f"-Pnthreads={workers}",
               "-Ptelescope_zmq_source:run_id=mxtf-monitor", "-Ptelescope_zmq_source:run_number=42",
               f"-Ptelescope_zmq_source:ready_file={ready}",
               f"-Ptelescope_zmq_source:eos_file={output}/eos.json",
               *params, "mosaix-mxtf-ack:tcp://127.0.0.1:*"]
    with (output / "eicrecon.log").open("x") as log, subprocess.Popen(
            command, env=os.environ | env, stdout=log, stderr=subprocess.STDOUT) as receiver:
        try:
            wait_ready(ready, receiver)
            endpoint = json.loads(ready.read_text())["bound_endpoint"]
            command = [build / "MosaixMxtfTestSender", endpoint]
            if send is None:
                subprocess.run([*command, "--tracking"], check=True, timeout=30)
            else:
                send(command, receiver)
            if receiver.wait(timeout=60):
                raise RuntimeError(f"EICrecon failed in {output}")
        finally:
            if receiver.poll() is None:
                receiver.kill()


def replay(build, provider, root, kind, workers, monitor, *, extra=(), send=None, aligned=True, extra_plugins=()):
    out = root / f"{kind}-{workers}-{'on' if monitor else 'off'}"
    plugins = ["dd4hep", "evaluator", "acts", "algorithms_init", "beam", "MosaixSplitting",
               "MosaixChildAudit", "MosaixTracking", *extra_plugins]
    env = {key: f"{build}:{os.getenv(key, '')}" for key in ("LD_LIBRARY_PATH", "JANA_PLUGIN_PATH")}
    if aligned:
        env["LD_PRELOAD"] = str(provider)
    params = [f"-Pdd4hep:xml_files={root}/geometry.xml", "-Pacts:MaterialMap=",
              "-Pmosaix_seed_tracks=1", "-Pmosaix_child_audit:check_seeds=1",
              f"-PMosaixTimeframeSplitter:parent_audit={out}/parents.jsonl",
              f"-Pmosaix_child_audit:output={out}/children.jsonl",
              f"-Pmosaix_tracking_audit:output={out}/tracks.jsonl", *extra]
    if aligned:
        params += ["-PMosaixSplitting:eventAlignment=1", "-Ptelescope_zmq_source:alignment_first_sequence=2",
                   f"-Ptelescope_zmq_source:alignment_volume={encode(4, 0, 0, 0)}",
                   "-Ptelescope_zmq_source:alignment_global_y_mm=0.005"]
    if monitor:
        plugins.append("MosaixMonitoring")
        params += [f"-PMosaixMonitoring:output={out}/monitoring.root",
                   f"-PMosaixMonitoring:audit={out}/monitored.txt"]
    if kind == "mxtf":
        run_mxtf(build, out, workers, plugins, params, env, send=send)
    else:
        # This fixed ETFB comparison expects two candidate children in TF 2
        # and a three-layer child in TF 3. Keep it as a legacy regression.
        if not any(p.startswith("-PMosaixTimeframeSplitter:event_identification=") for p in params):
            params.append("-PMosaixTimeframeSplitter:event_identification=track")
        run(root / "export", out, build, threads=workers, audit_parent=False,
            extra_plugins=plugins, extra_parameters=params, eicrecon_env=env)
    return out


def records(out, name):
    rows = map(json.loads, (out / f"{name}.jsonl").read_text().splitlines())
    return sorted(rows, key=lambda row: (row["tfID"], row.get("eventID")))


def check(out, kind, monitor):
    mxtf = kind == "mxtf"
    counts = [0, 0, 0, 0, 1] if mxtf else [0, 1, 2, 1, 1]
    hits = [7, 0, 2, 1, 6] if mxtf else [0, 6, 12, 3, 7]
    encoding = "mxtf-flatbuffers" if mxtf else "telescope-flatbuffers"
    eos = json.loads((out / "eos.json").read_text())
    if (eos["payload_encoding"], eos["data_messages_emitted"], eos["eos_sequence"]) != (encoding, 5, 5):
        raise ValueError(eos)
    parents = records(out, "parents")
    if parents != [dict(run=42, tfID=i, inputSequence=i, alignmentVersion=int(i >= 2),
                        children=n, hits=hits[i]) for i, n in enumerate(counts)]:
        raise ValueError(f"{out}: unexpected parent records {parents}")
    children = records(out, "children")
    tracks = records(out, "tracks")
    expected = [(tf, j) for tf, n in enumerate(counts) for j in range(n)]
    for rows in (children, tracks):
        if [(r["tfID"], r["eventID"]) for r in rows] != expected:
            raise ValueError(f"{out}: missing or duplicate child or tracking result")
    # JANA numbers children in unfold order, which depends on worker scheduling.
    numbers = [c.pop("physicsEventNumber") for c in children]
    if sorted(numbers) != list(range(len(expected))):
        raise ValueError(f"{out}: wrong JANA event numbers")
    for child, row in zip(children, tracks, strict=True):
        tf = child["tfID"]
        if (child["run"], child["inputSequence"], child["alignmentVersion"]) != (42, tf, int(tf >= 2)):
            raise ValueError(f"{out}: wrong child alignment")
        for track in row["tracks"] + row["resolvedTracks"]:
            ids = track["hitIndices"]
            if (len(ids) != track["measurements"] or len(set(ids)) != len(ids)
                    or any(not 0 <= i < len(child["hits"]) for i in ids)
                    or any(len(track[k]) != 3 or not all(map(math.isfinite, track[k]))
                           for k in ("positionMM", "momentumGeV"))
                    or not math.isfinite(track["chi2"]) or not isinstance(track["ndf"], int)):
                raise ValueError(f"{out}: invalid fit {track}")
    seeds = sum(len(c["seedPaths"]) for c in children)
    fits = sum(len(r["tracks"]) for r in tracks)
    resolved = sum(len(r["resolvedTracks"]) for r in tracks)
    if mxtf:
        if (children[0]["timeBasis"] != "tf_relative_window" or tracks[0]["measurements"] != 6
                or (seeds, fits, resolved) != (1, 1, 1)
                or tracks[0]["resolvedTracks"] != tracks[0]["tracks"]
                or tracks[0]["tracks"][0]["measurements"] != 6):
            raise ValueError(f"{out}: unexpected MXTF tracking")
    elif (seeds, fits, sum(len(row["resolvedTracks"]) for row in verify_tracking(out, children))) != (6, 5, 4):
        raise ValueError(f"{out}: unexpected ETFB tracking")
    source = None
    if monitor:
        observed = sorted(tuple(map(int, line.split())) for line in (out / "monitored.txt").read_text().splitlines())
        if observed != [(42, i, int(i >= 2)) for i in range(5)]:
            raise ValueError(f"{out}: wrong monitored parents {observed}")
        maps = [3, 2, 2, 2, 4, 3] if mxtf else [5, 5, 5, 4, 4, 5]
        # MXTF windows only overlap in the appended straight track. In ETFB
        # all hits in one TF share a window, so count the Cartesian products.
        pairs = [1] * 10 if mxtf else [
            sum(len(pixels(tf, 0)) * len(pixels(tf, layer)) for tf in range(5))
            for layer in range(1, 6)
        ] * 2
        source, _, _ = read_root(out / "monitoring.root", 0, maps, pairs, windows=True)
        quality = source.Get("timeframes")
        bins = [quality.GetBinContent(i) for i in range(1, 5)]
        if bins != [5, 1, 0, 5]:
            raise ValueError(f"{out}: unexpected parent quality: {bins}")
    elif (out / "monitoring.root").exists():
        raise ValueError(f"{out}: monitoring unexpectedly active")
    print(f"{out.name}: TF=5 events={len(children)} seeds={seeds} fits={fits} resolved={resolved} "
          f"EOS, JANA numbers by (TF, event)={numbers}")
    return (parents, children, tracks), source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--aligned-provider", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root / "geometry.xml", acts_metadata=True)
    write_fixture(root / "export")
    for kind in ("mxtf", "etfb"):
        baseline = None
        sources = []
        for workers in (1, 4):
            for monitor in (False, True):
                out = replay(args.build.resolve(), args.aligned_provider.resolve(strict=True),
                             root, kind, workers, monitor)
                result, source = check(out, kind, monitor)
                if baseline is None:
                    baseline = result
                elif baseline != result:
                    raise ValueError(f"Reconstruction differs between {kind}-1-off and {out}")
                if monitor:
                    sources.append(source)
        compare_bins(*sources)
        for source in sources:
            source.Close()
        print(f"{kind}: identical reconstruction and 1/4-worker ROOT bins")


if __name__ == "__main__":
    main()

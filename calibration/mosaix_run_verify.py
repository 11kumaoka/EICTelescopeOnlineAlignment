"""Read back a closed MOSAIX run in a separate ROOT process."""
from contextlib import closing
import json
from pathlib import Path
import sys

from calibration.mosaix_tf_audit import Audit
from calibration.mosaix_run_control import _digest, _inspect, _read, _boundary, _save, PODIO_COLLECTIONS


def require(condition, message):
    if not condition:
        raise ValueError(message)


def podio(run, number, audit):
    import ROOT
    from podio import root_io

    ROOT.gSystem.Load("libedm4eic")
    reader = root_io.Reader(str(run / "reconstructed.root"))
    events = tracks = 0
    for frame in reader.get("events"):
        require(set(frame.getAvailableCollections()) == set(PODIO_COLLECTIONS), "PODIO collections")
        header = frame.get("EventHeader")
        require(header.size() == 1 and header.at(0).getRunNumber() == number, "EventHeader run number")
        meta = json.loads(str(frame.get_parameter("MosaixPhysicsEvent")))
        audit.check_run(meta["run"])
        n = frame.get("MosaixTracks").size()
        audit.child("podio", meta["inputSequence"], meta["tfID"], meta["eventID"], tracks=n)
        events += 1
        tracks += n
    # With no PhysicsEvent the pinned writer closes a metadata-only file.
    # Do not let an unreadable or unrelated ROOT file pass as an empty run.
    if not events:
        with ROOT.TFile.Open(str(run / "reconstructed.root")) as f:
            require(not f.TestBit(ROOT.TFile.kRecovered) and f.Get("podio_metadata"),
                    "Missing PODIO metadata or recovered file")
            tree = f.Get("events")
            require(not tree or tree.GetEntries() == 0, "Unexpected PODIO events")
    return events, tracks


def monitoring(run, manifest, count, events, tracks):
    import ROOT

    mask = manifest["expected_active_layer_mask"]
    with ROOT.TFile.Open(str(run / "monitoring.root")) as f:
        require(not f.TestBit(ROOT.TFile.kRecovered), "Monitoring ROOT recovered")
        require(f.Get("timeframes").GetBinContent(1) == count, "Monitoring TF count")
        observed = f.Get("active_layer_mask")
        if count:
            require((int(str(observed.GetString())) if observed else 63) == mask, "Active Layers")
        summary = json.loads(str(f.Get("track_summary").GetString()))
        if events:
            block = summary[str(manifest["config"]["run_number"])]["0"]
            require((block["events"], block["tracks"]) == (events, tracks), "Monitoring tracks")
    if count and manifest["config"]["monitoring"]["snapshots"]:
        index = _read(run / "snapshots/latest.json")
        require(index["run_id"] == run.name and index["timeframes"] == count
                and index["track_summary"] == summary, "Final snapshot mismatch")
        name = index["file"]
        require(Path(name).name == name, "Snapshot path")
        with ROOT.TFile.Open(str(run / "snapshots" / name)) as f:
            require(json.loads(str(f.Get("snapshot_metadata").GetString())) == index, "Snapshot ROOT")


def alignment(run, config, events, tracks, audit):
    folder = run / "mille"
    selected = rows = 0
    with (folder / "events.jsonl").open() as journal:
        for line in journal:
            row = json.loads(line)
            require(row["run"] == config["run_number"] and row["version"] == 0, "Alignment event")
            audit.child("mille", row["sequence"], row["tf"], row["event"], selected=len(row["tracks"]))
            selected += len(row["tracks"])
            rows += 1
    require(rows == events, "Alignment journal count")
    size = config["alignment"]["accepted_tracks_per_batch"]
    if events:
        stats = _read(folder / "v0.stats.json")
        require(stats["eos"] and stats["run_number"] == config["run_number"]
                and stats["batch_size"] == size and stats["resolved_tracks"] == tracks
                and stats["accepted_tracks"] == selected, "Alignment statistics")
    full, tail = divmod(selected, size)
    for ordinal in range(full + bool(tail)):
        stem = f"v0-batch-{ordinal}"
        complete = ordinal < full
        receipt = _read(folder / (stem + (".complete.json" if complete else ".incomplete.json")))
        binary = folder / (stem + (".mille.dat" if complete else ".incomplete.mille.dat"))
        require(receipt["run_id"] == run.name and receipt["run_number"] == config["run_number"]
                and receipt["pede_eligible"] == complete and receipt["mille"] == str(binary)
                and receipt["accepted_tracks"] == (size if complete else tail)
                and binary.stat().st_size and receipt["binary_sha256"] == _digest(binary), "Mille batch")
    return dict(selected=selected, complete_batches=full, partial_tracks=tail)


def verify(run, report):
    state = _inspect(run)
    require(state["state"] == "verifying" and state["exit_code"] == 0, "Run not ready for verification")
    boundary = _boundary(run, state)
    report.update(termination_reason=boundary["reason"],
                  external_eos_received=boundary["external_eos_received"],
                  drain_timed_out=state["drain_timed_out"])
    manifest = state["manifest"]
    config = manifest["config"]
    with closing(Audit(boundary, config["run_number"])) as audit:
        audit.load(run)
        events, tracks = podio(run, config["run_number"], audit)
        report.update(podio_verified=True, events=events, tracks=tracks, timeframes=audit.count)
        monitoring(run, manifest, audit.count, events, tracks)
        report.update(monitoring_verified=True)
        batches = alignment(run, config, events, tracks, audit)
        report.update(alignment_verified=True, **batches)
        report.update(tf_audit=audit.finish(), ack_identity_verified=True, accepted_tf_complete=True)
        report["external_stream_complete"] = boundary["reason"] == "external_eos"
        report["passed"] = not state["drain_timed_out"]


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    report = dict(run_id=directory.name, ack_identity_verified=False, passed=False,
                  accepted_tf_complete=False, external_stream_complete=False,
                  podio_verified=False, monitoring_verified=False, alignment_verified=False)
    try:
        verify(directory, report)
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        _save(directory / "verification.json", report)

"""Read back a closed MOSAIX run in a separate ROOT process."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys

from calibration.mosaix_tf_audit import Audit
from calibration.mosaix_run_control import _digest, _inspect, _read, _boundary, _receipt, _validate_frozen
from calibration.reconstruction.mosaix_podio import verify_frame
from calibration.reconstruction.mosaix_snapshot import compare_snapshot


def require(condition, message):
    if not condition:
        raise ValueError(message)


def podio(run, audit):
    import ROOT
    from podio import root_io

    path = run / "reconstructed.root"
    ROOT.gSystem.Load("libedm4eic")
    with ROOT.TFile.Open(str(path)) as f:
        require(not f.TestBit(ROOT.TFile.kRecovered) and f.Get("podio_metadata"),
                "Missing PODIO metadata or recovered file")
        tree = f.Get("events")
        require((tree.GetEntries() if tree else 0) == audit.events, "PODIO event count")
    # A zero-event run has metadata only with the pinned standard writer.
    reader = root_io.Reader(str(path))
    events = tracks = 0
    with (run / "children.jsonl").open("rb") as children, (run / "tracks.jsonl").open("rb") as fitted:
        for frame in reader.get("events"):
            meta = json.loads(str(frame.get_parameter("MosaixPhysicsEvent")))
            child, reference = audit.references(meta, children, fitted)
            cols = verify_frame(frame, meta, child, reference)
            n = cols["MosaixTracks"].size()
            audit.child("podio", meta["inputSequence"], meta["tfID"], meta["eventID"], tracks=n)
            events += 1
            tracks += n
    require(events == audit.events, "PODIO frame count")
    audit.check_output("podio")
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
        require(f.Get("tracks_per_event").GetEntries() == events
                and f.Get("track_chi2").GetEntries() == tracks, "Monitoring event counts")
        if events:
            require(set(summary) == {str(manifest["config"]["run_number"])}
                    and set(next(iter(summary.values()))) == {"0"}, "Monitoring run or version")
            block = summary[str(manifest["config"]["run_number"])]["0"]
            require((block["events"], block["tracks"]) == (events, tracks), "Monitoring tracks")
        else:
            require(not summary, "Unexpected tracking summary")
        if count and manifest["config"]["monitoring"]["snapshots"]:
            index = _read(run / "snapshots/latest.json")
            require(index["run_id"] == run.name and index["timeframes"] == count
                    and index["run_numbers"] == {str(manifest["config"]["run_number"]): count}
                    and index["alignment_versions"] == {"0": count}
                    and index["reference_layer"] == manifest["config"]["monitoring"]["reference_layer"]
                    and index["active_layer_mask"] == mask and index["track_summary"] == summary, "Final snapshot mismatch")
            name = index["file"]
            require(Path(name).name == name, "Snapshot path")
            with ROOT.TFile.Open(str(run / "snapshots" / name)) as snap:
                require(not snap.TestBit(ROOT.TFile.kRecovered), "Snapshot ROOT recovered")
                for _ in compare_snapshot(f, snap, index):
                    pass


def journal_records(folder, audit, size):
    record = 0
    with (folder / "events.jsonl").open() as journal, (folder.parent / "tracks.jsonl").open("rb") as fitted:
        for line in journal:
            row = json.loads(line)
            audit.check_run(row["run"])
            audit.check_version(row["version"])
            audit.child("mille", row["sequence"], row["tf"], row["event"], selected=len(row["tracks"]))
            # Progress-aware journals use resolved PODIO indices, not selection order.
            # Older journals and receipts have neither of these extra fields.
            if "resolved_tracks" in row:
                pos, = audit.db.execute("SELECT track_pos FROM physics WHERE seq=? AND idx=?",
                                        (row["sequence"], row["event"])).fetchone()
                fitted.seek(pos)
                decisions = json.loads(fitted.readline())["alignmentDecisions"]
                require(row["resolved_tracks"] == len(decisions) and
                        [t["podio_track_index"] for t in row["tracks"]] ==
                        [i for i, d in enumerate(decisions) if d == "accepted"], "Mille PODIO track identity")
            for index, track in enumerate(row["tracks"]):
                batch, local = divmod(record, size)
                require((track["record"], track["batch_sequence"], track["batch_record"], track["track"])
                        == (record, batch, local, index), "Mille journal record order")
                identity = dict(run_number=row["run"], input_sequence=row["sequence"], tf_id=row["tf"],
                           event_number=row["event"], version=row["version"], track_index=index,
                           committed_unix_ns=track["committed_unix_ns"], record=local)
                if "resolved_tracks" in row:
                    identity["podio_track_index"] = track["podio_track_index"]
                yield identity
                record += 1


def identity_digest(value):
    # MosaixIdentity.h uses compact, sorted JSON for these integer/string identities.
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def alignment(run, manifest, audit, tracks, selected):
    from calibration.alignment.mille import records

    config = manifest["config"]
    folder = run / "mille"
    size = config["alignment"]["accepted_tracks_per_batch"]
    full, tail = divmod(selected, size)
    if audit.events:
        stats = _read(folder / "v0.stats.json")
        require(stats["eos"] and stats["run_number"] == config["run_number"]
                and stats["batch_size"] == size and stats["resolved_tracks"] == tracks
                and stats["version"] == 0 and stats["batch_sequence"] == full
                and stats["batch_tracks"] == tail and stats["accepted_tracks"] == selected,
                "Alignment statistics")
        snapshot = _read(folder / "v0.surfaces.json")
        positions = snapshot["positions"]
        require(len(positions) == 72 and {(p["layer"], p["tile"]) for p in positions}
                == {(layer, tile) for layer in range(6) for tile in range(12)}, "Geometry surfaces")
    expected = set()
    with closing(journal_records(folder, audit, size)) as journal:
        for ordinal in range(full + bool(tail)):
            stem = f"v0-batch-{ordinal}"
            complete = ordinal < full
            count = size if complete else tail
            path = folder / (stem + (".complete.json" if complete else ".incomplete.json"))
            binary = folder / (stem + (".mille.dat" if complete else ".incomplete.mille.dat"))
            expected.update((path, binary))
            receipt = _read(path)
            declared = Path(manifest["parameters"]["MosaixMille:output"]) / binary.name
            require(receipt["schema"] == "mosaix-versioned-mille-batch-v1" and receipt["applied"] is False
                    and receipt["run_id"] == run.name and receipt["run_number"] == config["run_number"]
                    and receipt["pede_eligible"] is complete and receipt["mille"] == str(declared)
                    and receipt["batch_sequence"] == ordinal and receipt["batch_size"] == size
                    and receipt["status"] == ("pending" if complete else "incomplete")
                    and receipt["version"] == receipt["parent_version"] == 0
                    and receipt["identity"].get("require_endpoints", False)
                    is config["alignment"].get("require_endpoints", False)
                    and (receipt["identity"].get("min_layers") == 5)
                    == (config["alignment"].get("min_layers") == 5)
                    and receipt["identity"]["base_geometry_sha256"] == manifest["sha256"]["geometry.xml"]
                    and receipt["snapshot_sha256"] == snapshot["snapshot_sha256"]
                    == identity_digest([receipt["identity"], 0, []])
                    and receipt["fit_id"] == identity_digest(
                        [run.name, config["run_number"], snapshot["snapshot_sha256"], ordinal])
                    and receipt["accepted_tracks"] == len(receipt["events"]) == count
                    and receipt["binary_sha256"] == _digest(binary), f"Mille batch {ordinal}")
            for entry, decoded in zip(receipt["events"], records(binary), strict=True):
                require(decoded and entry == next(journal, None), f"Mille record in batch {ordinal}")
        require(next(journal, None) is None, "Extra Mille journal records")
    audit.check_output("mille")
    require(set(folder.glob("*-batch-*")) == expected, "Unexpected Mille batch files")
    return dict(selected=selected, complete_batches=full, partial_tracks=tail)


def verify(run, report, automatic=False):
    state = _read(run / "state.json")
    require(not any(p.is_symlink() for p in run.rglob("*")), "Symlink in Run Directory")
    require(state["state"] in (("verifying",) if automatic else ("completed", "failed")), "Run not closed")
    term = _read(run / "termination.json")
    # Pre-Stop runs used the EOS receipt as their only admission boundary.
    legacy = ("drain_timed_out" not in term and "drain_timed_out" not in state
              and not (run / "boundary.json").exists() and not (run / "stop.json").exists()
              and "telescope_zmq_source:mxtf_control" not in _read(run / "runtime.json")["audit_parameters"])
    if legacy:
        require(not automatic and term["reason"] == state["reason"] == "external_eos", "Legacy EOS")
        term.update(drain_timed_out=None, external_eos_received=True, operator_stop_requested=False)
        state.update(termination_reason=state["reason"], drain_timed_out=None,
                     external_eos_received=True, operator_stop_requested=False)
    require(all(term[k] == state[k] for k in ("run_id", "ended_at", "exit_code", "drain_timed_out",
                                              "operator_stop_requested", "external_eos_received"))
            and term["reason"] == state["termination_reason"] and term["run_id"] == run.name,
            "Inconsistent termination")
    report.update(exit_code=term["exit_code"], process_succeeded=type(term["exit_code"]) is int and term["exit_code"] == 0,
                  termination_reason=term["reason"], external_eos_received=term["external_eos_received"],
                  drain_timed_out=term["drain_timed_out"])
    state = _inspect(run)
    _validate_frozen(run, state, replay=True)
    manifest = state["manifest"]
    config = manifest["config"]
    report.update(config_verified=True, geometry_version=0)
    require(report["process_succeeded"], "Unsuccessful process exit")
    require(state["endpoint"] == config["endpoint"], "Endpoint mismatch")
    _receipt(run, state, "ready")
    if legacy:
        boundary = dict(_receipt(run, state, "eos"), reason="external_eos", external_eos_received=True)
    else:
        boundary = _boundary(run, state)
    require(term["reason"] == boundary["reason"]
            and term["external_eos_received"] is boundary["external_eos_received"]
            and term["operator_stop_requested"] is (boundary["reason"] == "operator_stop")
            and (legacy or type(term["drain_timed_out"]) is bool), "Termination boundary mismatch")
    if not automatic and not legacy:
        expected = "drain_timeout" if term["drain_timed_out"] else (
            "verification_failed" if state["state"] == "failed" else term["reason"])
        require(state["reason"] == expected and state["external_stream_complete"] is
                (state["state"] == "completed" and term["reason"] == "external_eos"), "Final state mismatch")
    require(term["error"] is None, "Termination error")
    if not automatic:
        report.update(run_number=config["run_number"], manifest_sha256=state["manifest_sha256"])
    with closing(Audit(boundary, config["run_number"])) as audit:
        audit.load(run)
        report.update(tf_audit=audit.finish(outputs=False), ack_identity_verified=True,
                      accepted_tf_complete=True, timeframes=audit.count, events=audit.events)
        tracks, selected = audit.totals()
        report.update(tracks=tracks, external_stream_complete=boundary["reason"] == "external_eos")
        errors = {}
        for name, check in (
            ("podio", lambda: podio(run, audit)),
            ("monitoring", lambda: monitoring(run, manifest, audit.count, audit.events, tracks)),
            ("alignment", lambda: alignment(run, manifest, audit, tracks, selected)),
        ):
            try:
                result = check()
                if name == "alignment":
                    report.update(result)
                elif name == "podio":
                    report.update(root_events=result[0], root_tracks=result[1])
                report[name + "_verified"] = True
            except Exception as exc:
                errors[name] = f"{type(exc).__name__}: {exc}"
        if errors:
            report["errors"] = errors
            return
        report["tf_audit"] = audit.finish()
        report.update(files_verified=True, data_verified=True)
        if not automatic and state["state"] == "completed":
            original = _read(run / "verification.json")
            keys = ("timeframes", "events", "tracks", "selected", "complete_batches", "partial_tracks", "tf_audit")
            require(all(original[k] == report[k] for k in keys), "Original verification disagrees with replay")
        report["passed"] = (report["process_succeeded"] and not term["drain_timed_out"]
                            and state["state"] != "failed")


def evaluate(directory, automatic=False):
    report = dict(run_id=directory.name, ack_identity_verified=False, passed=False,
                  sender_ack_verified=None, accepted_tf_complete=False, external_stream_complete=False,
                  config_verified=False, files_verified=False, data_verified=False,
                  podio_verified=False, monitoring_verified=False, alignment_verified=False)
    try:
        require(__debug__, "Verification requires Python assertions")
        verify(directory, report, automatic)
    except Exception as exc:
        report["error"] = repr(exc)
    return report


if __name__ == "__main__":
    _, path, fd, mode = sys.argv
    with os.fdopen(int(fd), "w") as output:
        json.dump(evaluate(Path(path), mode == "auto"), output, allow_nan=False)

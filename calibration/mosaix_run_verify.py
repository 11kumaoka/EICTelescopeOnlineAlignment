"""Read back a closed MOSAIX run in a separate ROOT process."""
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import NamedTuple

from calibration.mosaix_tf_audit import Audit, unsigned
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


def monitoring(run, manifest, count, events, tracks, audit):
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
            number = str(manifest["config"]["run_number"])
            require(set(summary) == {number} and set(summary[number]) == set(map(str, audit.by_version)),
                    "Monitoring run or version")
            for version, (children, resolved, _) in audit.by_version.items():
                block = summary[number][str(version)]
                require((block["events"], block["tracks"]) == (children, resolved), "Monitoring tracks")
        else:
            require(not summary, "Unexpected tracking summary")
        if count and manifest["config"]["monitoring"]["snapshots"]:
            index = _read(run / "snapshots/latest.json")
            require(index["run_id"] == run.name and index["timeframes"] == count
                    and index["run_numbers"] == {str(manifest["config"]["run_number"]): count}
                    and index["alignment_versions"] == audit.parent_counts()
                    and index["reference_layer"] == manifest["config"]["monitoring"]["reference_layer"]
                    and index["active_layer_mask"] == mask and index["track_summary"] == summary, "Final snapshot mismatch")
            name = index["file"]
            require(Path(name).name == name, "Snapshot path")
            with ROOT.TFile.Open(str(run / "snapshots" / name)) as snap:
                require(not snap.TestBit(ROOT.TFile.kRecovered), "Snapshot ROOT recovered")
                for _ in compare_snapshot(f, snap, index):
                    pass


def selected_layers(child, selected, tracking=range(6), minimum=5):
    """Reconstruct physical layer membership from the original child hit indices."""
    active = sorted(tracking)

    def layers(indices, count):
        hits = child["hits"]
        require(type(count) is int and count == len(indices) and
                all(type(i) is int and 0 <= i < len(hits) for i in indices), "Alignment hit indices")
        values = [hits[i]["layer"] for i in indices]
        require(all(type(v) is int and v in active for v in values), "Alignment layer indices")
        return sorted(values)

    used = layers(selected["hitIndices"], selected["measurements"])
    excluded = layers(selected["outlierIndices"], selected["outliers"])
    require(minimum <= len(used) <= len(active) and used == sorted(set(used))
            and used[0] == active[0] and used[-1] == active[-1]
            and len(excluded) <= 1 and not set(used).intersection(excluded),
            "Invalid alignment layer selection")
    return {"used_layers": used, "excluded_layers": excluded}


class _TimedSet(NamedTuple):
    count: int
    first: int
    last: int
    reason: str


def _timed_sets(run, audit, size, windows):
    """Independently replay the set clock from tracked children and builder TF starts.

    A child with no accepted tracks can expire a prior set. A TF without
    children never enters the processor. Count cuts may split a single TF.
    """
    require(unsigned(size) > 0 and unsigned(windows) > 0, "Expected positive Track Set limits")
    sets = defaultdict(list)
    if not audit.count:
        return sets
    by_tf = iter(audit.db.execute("SELECT seq, sum(selected) FROM child GROUP BY seq ORDER BY seq"))
    child = next(by_tf, None)
    version = previous = -1
    count = 0
    with (run/"builder/acquisition.jsonl").open() as stream:
        # A stop may leave additional, unadmitted TFs in the builder journal.
        for tf in range(audit.count):
            line = stream.readline()
            require(line.endswith("\n"), "Incomplete acquisition log")
            origin = json.loads(line)
            audit.check_run(origin["run_number"])
            window = unsigned(origin["offset"])
            require(origin["run_id"] == run.name and unsigned(origin["timeframe_id"]) == tf
                    and window >= previous, "Invalid acquisition history")
            previous = window
            if child is None or tf != child[0]:
                continue
            n = unsigned(child[1])
            child = next(by_tf, None)
            current = bisect_right(audit.starts, tf) - 1
            if count and (current != version or window - first >= windows):
                reason = "end" if current != version else "time"
                sets[version].append(_TimedSet(count, first, last, reason))
                count = 0
            version = current
            while n:
                if not count:
                    first = window
                last = window
                added = min(n, size - count)
                count += added
                n -= added
                if count == size:
                    sets[version].append(_TimedSet(count, first, last, "count"))
                    count = 0
    require(child is None, "Unmatched child in acquisition history")
    if count:
        sets[version].append(_TimedSet(count, first, last, "end"))
    return sets


def journal_records(folder, audit, size, recover=False, timed=None, *, tracking=range(6), minimum=5):
    counters = Counter()
    batches, offsets = Counter(), Counter()
    previous = -1
    child_file = (folder.parent / "children.jsonl").open("rb") if recover else nullcontext()
    with child_file as children, (folder / "events.jsonl").open() as journal, (folder.parent / "tracks.jsonl").open("rb") as fitted:
        for line in journal:
            row = json.loads(line)
            audit.check_run(row["run"])
            audit.check_version(row["version"], row["sequence"])
            if timed is not None:
                require(row["sequence"] >= previous, "Timed Mille journal out of order")
                previous = row["sequence"]
            audit.child("mille", row["sequence"], row["tf"], row["event"], selected=len(row["tracks"]))
            # Progress-aware journals use resolved PODIO indices, not selection order.
            # Older journals and receipts have neither of these extra fields.
            if recover:
                require("resolved_tracks" in row, "Missing recovery journal")
            if "resolved_tracks" in row:
                pos, child_pos = audit.db.execute("SELECT track_pos, child_pos FROM physics WHERE seq=? AND idx=?",
                                                  (row["sequence"], row["event"])).fetchone()
                fitted.seek(pos)
                reference = json.loads(fitted.readline())
                decisions = reference["alignmentDecisions"]
                if recover and row["tracks"]:
                    children.seek(child_pos)
                    child = json.loads(children.readline())
                require(row["resolved_tracks"] == len(decisions) and
                        [t["podio_track_index"] for t in row["tracks"]] ==
                        [i for i, d in enumerate(decisions) if d == "accepted"], "Mille PODIO track identity")
            for index, track in enumerate(row["tracks"]):
                v = row["version"]
                record = counters[v]
                if timed is None:
                    batch, local = divmod(record, size)
                else:
                    batch, local = batches[v], offsets[v]
                    require(batch < len(timed[v]), "Unexpected timed Mille record")
                    offsets[v] += 1
                    if offsets[v] == timed[v][batch].count:
                        batches[v] += 1
                        offsets[v] = 0
                require((track["record"], track["batch_sequence"], track["batch_record"], track["track"])
                        == (record, batch, local, index), "Mille journal record order")
                identity = dict(run_number=row["run"], input_sequence=row["sequence"], tf_id=row["tf"],
                           event_number=row["event"], version=row["version"], track_index=index,
                           committed_unix_ns=track["committed_unix_ns"], record=local)
                if "resolved_tracks" in row:
                    identity["podio_track_index"] = track["podio_track_index"]
                if recover:
                    policy = selected_layers(child, reference["resolvedTracks"][track["podio_track_index"]],
                                             tracking, minimum)
                    require(all(track[k] == v for k, v in policy.items()), "Mille layer identity")
                    identity.update(policy)
                yield identity
                counters[row["version"]] += 1


def identity_digest(value):
    # MosaixIdentity.h uses compact, sorted JSON for these integer/string identities.
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def online_history(run, manifest, audit, report):
    """Bind the immutable sequence intervals to the receiver's approval chain."""
    from calibration.alignment.mosaix import settings

    box = run / "mailbox"
    summary = _read(run / "online_alignment.json")
    require(summary["run_id"] == run.name and summary["closed"] is True, "Worker did not close")
    if not audit.count:
        require(not (box/"active.json").exists() and summary["version"] == 0, "Unexpected activation")
        return
    active = _read(box / "active.json")
    last = active["version"]
    require(active["eos"] is True and type(last) is int and 0 <= last < audit.count
            and summary["version"] == last and summary["updates"] + summary["rollbacks"] == last,
            "Invalid terminal Geometry version")
    policy_hash = manifest["sha256"]["measured_policy.json"]
    identity = dict(settings(run/"alignment.json"),
                    alignment_config_sha256=manifest["sha256"]["alignment.json"],
                    base_geometry_sha256=manifest["sha256"]["geometry.xml"])
    history = []
    for v in range(last+1):
        row = _read(box/f"v{v}.json")
        require(row["run_id"] == run.name and row["run_number"] == manifest["config"]["run_number"]
                and row["identity"] == identity and row["quality_policy_sha256"] == policy_hash
                and row["version"] == v, "Wrong version identity")
        if not v:
            require(row["snapshot_sha256"] == identity_digest([identity, 0, []]), "Invalid base geometry")
        else:
            prev = history[-1]
            require(row["applied"] is True and row["parent_version"] == v-1
                    and row["parent_snapshot_sha256"] == prev["snapshot_sha256"]
                    and row["snapshot_sha256"] != prev["snapshot_sha256"], "Broken Geometry chain")
            publication = _read(box/f"parent-{v-1}.json")
            if "restore_version" in row:
                target = row["restore_version"]
                path = box/f"post-v{v-1}.json"
                evidence = _read(path)
                require(0 <= target < v-1 and target == prev["parent_version"]
                        and row["restore_snapshot_sha256"] == history[target]["snapshot_sha256"]
                        and row["post_sha256"] == _digest(path) and evidence["state"] == "degraded"
                        and evidence["decision"]["status"] == "rollback"
                        and publication == dict(evidence["rollback"], post_sha256=_digest(path)),
                        "Invalid measured rollback")
            else:
                stem = f"v{v-1}-batch-{row['batch_sequence']}"
                job = box/"jobs"/stem
                path = job/"quality/decision.json"
                evidence = _read(path)
                require(row["schema"] == "mosaix-measured-approval-v1" and row["pede_status"] == "0"
                        and row["result_sha256"] == _digest(job/"result.json")
                        and row["quality_sha256"] == _digest(path)
                        and publication == dict(evidence["approved_candidate"], quality_sha256=_digest(path))
                        and row["fit_id"] == publication["fit_id"]
                        and row["corrections"] == publication["corrections"]
                        and evidence["decision"]["status"] == "quality_approved", "Invalid measured approval")
                if v > 1:
                    require(_read(box/f"post-v{v-1}.json")["confirmed"] is True, "Unconfirmed parent")
            require(evidence["policy_sha256"] == policy_hash and evidence["decision"]["holdout_validated"]
                    and evidence["holdout_sha256"] == _digest(run / "mille" /
                        f"v{v-1}-batch-{evidence['holdout_batch']}.complete.json"), "Holdout mismatch")
        history.append(row)
    require(active == dict(history[-1], eos=True), "Mismatched active snapshot")
    audit.set_versions([row["first_sequence"] for row in history])
    report.update(geometry_version=last, alignment_updates=summary["updates"],
                  alignment_rollbacks=summary["rollbacks"], alignment_state=summary["state"])


def alignment(run, manifest, audit, tracks, selected):
    from calibration.alignment.mille import records

    config = manifest["config"]
    folder = run / "mille"
    tracking = config.get("tracking", {}).get("layers", config.get("active_layers", range(6)))
    minimum = config["alignment"].get("min_layers", len(tracking))
    physical = manifest["parameters"].get("MosaixSplitting:layerCount", 6)
    size = config["alignment"]["accepted_tracks_per_batch"]
    online = config["alignment"].get("online", False)
    timed = None
    seconds = config["alignment"].get("max_set_seconds")
    if seconds is not None:
        from calibration.alignment.measured_online import set_windows
        require(config["workers"] == 1, "Timed alignment requires ordered processing")
        windows = set_windows(seconds)
        timed = _timed_sets(run, audit, size, windows)
    full = tail = 0
    snapshots, expected = {}, set()
    for v, (_, resolved, used) in audit.by_version.items():
        if timed is None:
            complete, partial = divmod(used, size)
        else:
            plan = timed[v]
            complete = sum(item.reason != "end" for item in plan)
            partial = plan[-1].count if plan and plan[-1].reason == "end" else 0
            require(sum(item.count for item in plan) == used, "Timed alignment totals")
        full += complete
        tail += partial
        stats = _read(folder / f"v{v}.stats.json")
        require(stats["eos"] and stats["run_number"] == config["run_number"]
                and stats["batch_size"] == size and stats["resolved_tracks"] == resolved
                and stats["version"] == v and stats["batch_sequence"] == complete
                and stats["batch_tracks"] == partial and stats["accepted_tracks"] == used,
                "Alignment statistics")
        snapshot = _read(folder / f"v{v}.surfaces.json")
        positions = snapshot["positions"]
        require(len(positions) == physical * 12 and {(p["layer"], p["tile"]) for p in positions}
                == {(layer, tile) for layer in range(physical) for tile in range(12)}, "Geometry surfaces")
        snapshots[v] = snapshot["snapshot_sha256"]
        if online:
            require(snapshots[v] == _read(run/f"mailbox/v{v}.json")["snapshot_sha256"], "Wrong version pose")
    require(sum(x[1] for x in audit.by_version.values()) == tracks
            and sum(x[2] for x in audit.by_version.values()) == selected, "Wrong version totals")
    # Worker completion may interleave versions. Compare each ordered journal with
    # its own receipts while keeping at most one batch in memory per active version.
    pending = {}
    next_batch = Counter()
    recover = config["alignment"].get("max_outliers", 0)
    recovered = 0
    with closing(journal_records(folder, audit, size, recover, timed, tracking=tracking, minimum=minimum)) as journal:
        for record in journal:
            v = record["version"]
            seen, entries = pending.get(v, (0, None))
            local = record["record"]
            if not local:
                ordinal = next_batch[v]
                next_batch[v] += 1
                stem = f"v{v}-batch-{ordinal}"
                if timed is None:
                    count = min(size, audit.by_version[v][2] - size*ordinal)
                    complete = count == size
                else:
                    item = timed[v][ordinal]
                    count = item.count
                    complete = item.reason != "end"
                path = folder / (stem + (".complete.json" if complete else ".incomplete.json"))
                binary = folder / (stem + (".mille.dat" if complete else ".incomplete.mille.dat"))
                expected.update((path, binary))
                receipt = _read(path)
                if timed is not None:
                    require(unsigned(receipt["track_limit"]) == size
                            and unsigned(receipt["max_set_windows"]) == windows
                            and unsigned(receipt["first_window"]) == item.first
                            and unsigned(receipt["last_window"]) == item.last
                            and receipt["close_reason"] == item.reason, f"Timed Mille boundary {stem}")
                declared = Path(manifest["parameters"]["MosaixMille:output"]) / binary.name
                require(receipt["schema"] == "mosaix-versioned-mille-batch-v1" and receipt["applied"] is False
                        and receipt["run_id"] == run.name and receipt["run_number"] == config["run_number"]
                        and receipt["pede_eligible"] is complete and receipt["mille"] == str(declared)
                        and unsigned(receipt["batch_sequence"]) == ordinal
                        and unsigned(receipt["batch_size"]) == (count if complete else size)
                        and receipt["status"] == ("pending" if complete else "incomplete")
                        and receipt["version"] == receipt["parent_version"] == v
                        and receipt["identity"].get("require_endpoints", False)
                        is (config["alignment"].get("require_endpoints", False) and minimum < len(tracking))
                        and type(receipt["identity"].get("max_outliers", 0)) is int
                        and receipt["identity"].get("max_outliers", 0) == recover
                        and receipt["identity"].get("min_layers", len(tracking)) == minimum
                        and receipt["identity"]["base_geometry_sha256"] == manifest["sha256"]["geometry.xml"]
                        and receipt["snapshot_sha256"] == snapshots[v]
                        and (v or snapshots[v] == identity_digest([receipt["identity"], 0, []]))
                        and receipt["fit_id"] == identity_digest(
                            [run.name, config["run_number"], snapshots[v], ordinal])
                        and unsigned(receipt["accepted_tracks"]) == len(receipt["events"]) == count
                        and receipt["binary_sha256"] == _digest(binary), f"Mille batch {stem}")
                if recover:
                    from calibration.alignment.mosaix import check_measurement_layers, model
                    mapping = model(receipt["identity"])
                decoded_count = 0
                for decoded in records(binary):
                    require(bool(decoded), f"Empty Mille record {stem}")
                    if recover:
                        check_measurement_layers(receipt["events"][decoded_count], decoded, mapping, receipt["identity"])
                    decoded_count += 1
                require(decoded_count == count, f"Mille binary {stem}")
                if online:
                    require(receipt["identity"] == _read(run/f"mailbox/v{v}.json")["identity"],
                            "Inconsistent Mille identity")
                    if complete:
                        result = _read(run / "mailbox/jobs" / stem / "result.json")
                        require(result["receipt_sha256"] == _digest(path) and result["fit_id"] == receipt["fit_id"]
                                and result["status"] in ("fitted", "fitted_with_warnings", "failed"),
                                "Missing or unbound measured fit")
                entries = receipt["events"]
            require(record == entries[local], "Mille record in batch")
            recovered += bool(record.get("excluded_layers"))
            pending[v] = (seen+1, entries)
    require(all(pending.get(v, (0,))[0] == used for v, (_, _, used) in audit.by_version.items()),
            "Missing Mille journal records")
    audit.check_output("mille")
    require(set(folder.glob("*-batch-*")) == expected, "Unexpected Mille batch files")
    totals = dict(selected=selected, complete_batches=full, partial_tracks=tail)
    if recover:
        totals["selected_with_outlier"] = recovered
    return totals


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
        if config["alignment"].get("online"):
            online_history(run, manifest, audit, report)
        audit.load(run)
        report.update(tf_audit=audit.finish(outputs=False), ack_identity_verified=True,
                      accepted_tf_complete=True, timeframes=audit.count, events=audit.events)
        tracks, selected = audit.totals()
        report.update(tracks=tracks, external_stream_complete=boundary["reason"] == "external_eos")
        errors = {}
        for name, check in (
            ("podio", lambda: podio(run, audit)),
            ("monitoring", lambda: monitoring(run, manifest, audit.count, audit.events, tracks, audit)),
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

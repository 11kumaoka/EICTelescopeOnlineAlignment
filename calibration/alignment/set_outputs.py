"""Launch, verify and retain the final outputs of independent MOSAIX track sets."""
import json
from pathlib import Path
import shutil
import sys

from calibration.alignment.set_intervals import read
from calibration.alignment.set_runner import best_candidate
from calibration.reconstruction.set_replay import geometry_hash
from calibration.reconstruction.set_residuals import valid_residuals
from research_common import digest, write_json


def command(cfg, source, output, *, nominal=None, policy=None):
    argv = [sys.executable, "-Bu", "-m", "calibration.alignment.set_runner", str(source), str(output)]
    if nominal:
        argv.extend(["--nominal", str(nominal)])
    if policy:
        argv.extend(["--policy", str(policy)])
    for key in ("tracks", "seconds", "jobs", "iterations", "search_cut"):
        if cfg[key] is not None:
            argv.extend(["--"+key.replace("_", "-"), str(cfg[key])])
    if cfg["debug"]:
        argv.append("--debug")
    if "archive" not in cfg:
        argv.append("--follow")
    elif cfg["first_set"]:
        argv.append("--first-set")
    return argv


def _verify_root(path, receipt):
    """Cross-check the committed file against its receipt in the EIC environment."""
    import ROOT

    final = receipt["final"]
    iteration = (receipt["history"][-1]["iteration"] if receipt["status"] == "STABLE"
                 else receipt.get("candidate_iteration", 0))
    expected = dict(sourceRunID=receipt["run_id"], runNumber=receipt["run_number"],
                    trackSetID=receipt["set_id"], firstTF=receipt["first_tf"],
                    count=receipt["last_tf"]-receipt["first_tf"]+1,
                    initialCalibrationID=receipt["initial_id"], appliedCalibrationID=receipt["calibration_id"],
                    alignmentStatus=receipt["status"], alignmentIteration=iteration, geometryHash=receipt["geometry_hash"],
                    sourceWireSHA256=receipt["wire_sha256"], maskSHA256=receipt["mask_sha256"],
                    events=final["events"], resolvedTracks=final["resolved"], acceptedTracks=final["tracks"],
                    acceptedDigest=final["accepted_digest"])
    with ROOT.TFile.Open(str(path), "READ") as file:
        record = file.Get("MosaixTrackSet")
        if file.TestBit(ROOT.TFile.kRecovered) or not record:
            raise ValueError(f"Missing or recovered ROOT set metadata: {path}")
        actual = json.loads(str(record.GetString()))
        if any(type(actual.get(k)) is not type(v) or actual[k] != v for k, v in expected.items()):
            raise ValueError(f"ROOT set metadata mismatch: {path}")


def verify(output, run, *, first_only=False, check_root=False):
    root = output/"set_alignment"
    progress = read(root/"progress.json")
    manifest = read(run/"manifest.json")
    identity = manifest["run_id"]
    if progress["state"] != "COMPLETED" or progress["run_id"] != identity or not progress["sets"]:
        raise ValueError("Incomplete set alignment")
    initial = read(root/"initial.json")
    layer_count = len(initial["geometry"]["layer_x_mm"])
    if progress.get("layer_count", layer_count) != layer_count:
        raise ValueError("Set progress layer count differs from geometry")
    if initial["calibration_id"] != "v0-"+geometry_hash(initial["geometry"]):
        raise ValueError("Initial geometry hash mismatch")
    known = {initial["calibration_id"]:geometry_hash(initial["geometry"])}
    end = stable = selected = 0
    for index, row in enumerate(progress["sets"]):
        folder = root/f"set-{index:06d}"
        receipt = read(folder/"calibration.json")
        if (row["set_id"] != index or row["first_tf"] != end or row["last_tf"] < end
                or row["status"] not in ("STABLE", "GEOMETRY_CONVERGED", "NOT_CONVERGED", "INCOMPLETE")
                or row["initial_id"] not in known or receipt["run_id"] != identity
                or receipt["run_number"] != manifest["config"]["run_number"]
                or any(receipt[k] != v for k, v in row.items())
                or receipt["root_sha256"] != digest(folder/"reconstructed.root")
                or receipt["mask_sha256"] != initial["mask_sha256"]
                or len(receipt["geometry"]["layer_x_mm"]) != layer_count
                or receipt["geometry_hash"] != geometry_hash(receipt["geometry"])):
            raise ValueError(f"Inconsistent set output {index}")
        if progress.get("chi2_diagnostic_only"):
            if (row["status"] == "STABLE" and not valid_residuals(row.get("stable_residuals"), layer_count)
                    or row["status"] != "STABLE" and "stable_residuals" in row
                    or any("stable_residuals" in step for step in row["history"])):
                raise ValueError("Invalid final residual provenance")
        if any(step["cut"] != initial["settings"]["search_cut"] for step in row["history"]):
            raise ValueError("Tracking cut changed during set replay")
        if "candidate_iteration" in row or row["status"] == "GEOMETRY_CONVERGED":
            if row["status"] == "GEOMETRY_CONVERGED":
                trial = row["history"][-1] if row["history"] else None
                if not trial or trial["status"] != "geometry_converged" or not trial["metrics"]["geometry_converged"]:
                    raise ValueError("Missing geometry convergence evidence")
            else:
                trial = best_candidate(row["history"], legacy="chi2_diagnostic_only" not in progress)
            if (row["status"] not in ("NOT_CONVERGED", "GEOMETRY_CONVERGED") or not trial
                    or trial["iteration"] != row.get("candidate_iteration")
                    or trial["geometry_hash"] != receipt["geometry_hash"]
                    or row["calibration_id"] != f"{identity}-set-{index:06d}-{receipt['geometry_hash']}"
                    or any(trial[k] != receipt["final"][k]
                           for k in ("events", "resolved", "tracks", "accepted_digest"))):
                raise ValueError("Provisional geometry has no matching replay")
        elif row["status"] == "STABLE":
            if (not row["history"]
                    or row["history"][-1]["status"] != "stable"
                    or row["history"][-1]["accepted_digest"] != receipt["final"]["accepted_digest"]):
                raise ValueError("Stable result has no matching final replay")
            if progress.get("chi2_diagnostic_only"):
                trial = row["history"][-1]
                if (not trial["metrics"].get("geometry_converged")
                        or trial["geometry_hash"] != receipt["geometry_hash"]
                        or row["calibration_id"] != f"{identity}-set-{index:06d}-{receipt['geometry_hash']}"
                        or any(trial[k] != receipt["final"][k] for k in ("events", "resolved", "tracks"))):
                    raise ValueError("Stable result does not match its converged geometry")
            known[row["calibration_id"]] = receipt["geometry_hash"]
            stable += 1
        elif receipt["geometry_hash"] != known[row["initial_id"]]:
            raise ValueError("Unapproved geometry was applied")
        elif row["status"] == "NOT_CONVERGED" and progress.get("chi2_diagnostic_only"):
            trial = row["history"][0] if row["history"] else None
            if (not trial or trial["iteration"] != 0 or trial["geometry_hash"] != receipt["geometry_hash"]
                    or any(trial[k] != receipt["final"][k]
                           for k in ("events", "resolved", "tracks", "accepted_digest"))):
                raise ValueError("Rollback does not match the initial replay")
        # INCOMPLETE has no trial to compare. Always check the final replay
        # against its own published counts, not the acquisition's selected count.
        final = receipt["final"]
        if (any(type(final.get(k)) is not int or final[k] < 0 for k in ("events", "resolved", "tracks"))
                or final["tracks"] > final["resolved"] or (not final["events"] and final["resolved"])
                or type(row["tracks"]) is not int or row["tracks"] != final["tracks"]
                or not isinstance(final.get("accepted_digest"), str)
                or any(k in row and row[k] != final[k] for k in ("events", "resolved", "accepted_digest"))):
            raise ValueError(f"Inconsistent final replay for set {index}")
        if check_root:
            _verify_root(folder/"reconstructed.root", receipt)
        end = row["last_tf"]+1
        selected += row["selected"]
    if (first_only and len(progress["sets"]) != 1 or
            not first_only and end != read(run/"boundary.json")["accepted"] or
            initial["mask_sha256"] != digest(root/"pixel_mask.json")):
        raise ValueError("Set coverage or mask checksum mismatch")
    return dict(timeframes=end, selected=selected, sets=len(progress["sets"]), stable=stable,
                peak_scratch_bytes=progress["peak_scratch_bytes"])


def archive(folder, run, cfg):
    """Export while the live journals still exist. Never compact an input archive."""
    from visualization.mosaix.set_monitor import export_set_report
    output = folder if "archive" in cfg else run
    result = verify(output, run, first_only=cfg.get("first_set", False))
    if (not cfg.get("first_set") and (run/"verification.json").exists()
            and result["selected"] != read(run/"verification.json")["selected"]):
        raise ValueError("Archived and selected tracks disagree")
    export_set_report(output, folder/"alignment.html")
    print("Verified set outputs", result, "·", (folder/"alignment.html").resolve(), flush=True)
    if result["stable"] == 0:
        print("No stable calibration. Inspect the reasons in alignment.html.", flush=True)
    if "archive" in cfg:
        write_json(folder/"summary.json", result)


def compact(folder, run, *, monitor=None):
    """Only for a successful, fresh launcher capture after the live monitor closes."""
    folder = folder.resolve()
    run = run.resolve()
    cfg = read(folder/"workflow.json")["sets"]
    if (cfg["debug"] or "archive" in cfg or run.parent != folder/"runs" or
            run.name != read(folder/"configured.json")["run_id"] or
            not read(run/"verification.json")["passed"] or
            not all((folder/name).is_file() for name in ("summary.json", "monitor.html", "alignment.html"))):
        raise ValueError("Refusing cleanup of unverified capture")
    result = verify(run, run)
    if result["selected"] != read(run/"verification.json")["selected"]:
        raise ValueError("Set totals disagree with acquisition")
    # Bind the in-memory completeness check to the bytes actually saved.
    target = folder/"monitor.html"
    if (monitor is None or monitor.run_id != run.name or monitor.timeframes != result["timeframes"]
            or target.is_symlink() or digest(target) != monitor.sha256):
        raise ValueError("Refusing cleanup without a complete matching monitoring archive")
    # No globbing over the source or older runs. Only files made by this launcher.
    for name in ("manifest.json", "verification.json", "termination.json", "boundary.json"):
        shutil.copyfile(run/name, folder/name)
    details = run/"tracks.jsonl.attempts.zlib"
    if details.exists():
        acquisition = folder/"acquisition"
        acquisition.mkdir()
        for path in (run/"tracks.jsonl", details):
            path.rename(acquisition/path.name)
    (run/"set_alignment").rename(folder/"set_alignment")
    for path in (run, folder/"navigation-probe", folder/"derivative-probe",
                 folder/"five-point-probe", folder/"pede-preflight"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
    print("Removed provisional MOSAIX capture. Final ROOT and calibration files:",
          (folder/"set_alignment").resolve(), flush=True)

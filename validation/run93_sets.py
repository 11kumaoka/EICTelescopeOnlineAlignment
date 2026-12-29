"""Run 93 integration for same-interval ACTS + Pede alignment."""
from pathlib import Path
import math
import shutil
import sys

from calibration.alignment.set_intervals import intervals, read, set_windows
from calibration.alignment.set_runner import MIN_SEARCH_CUT, best_candidate
from calibration.reconstruction.set_replay import geometry_hash
from calibration.reconstruction.set_residuals import valid_residuals
from research_common import digest, write_json


NOMINAL = Path("calibration/alignment/config/run93_nominal.json")


def configure(args):
    if args.freeze or args.compare_with or args.coarse_from or args.profile != "direct":
        raise ValueError("Set replay uses direct nominal geometry without a coarse fit or legacy feedback")
    if args.first_set and not args.from_run:
        raise ValueError("--first-set requires --from-run")
    if args.set_seconds is not None:
        set_windows(args.set_seconds)
    if not (1 <= args.jobs <= 32 and 1 <= args.iterations <= 1000 and args.tracks > 0
            and MIN_SEARCH_CUT <= args.search_cut < math.inf):
        raise ValueError("Invalid set limits or CKF search cut")
    cfg = dict(tracks=args.tracks, seconds=args.set_seconds, iterations=args.iterations,
               jobs=args.jobs, debug=args.debug, search_cut=args.search_cut)
    if getattr(args, 'compare_tracking', False):
        cfg['compare_tracking'] = True
    if args.from_run:
        source = args.from_run.resolve().relative_to(Path.cwd())
        manifest = read(source/"manifest.json")
        termination = read(source/"termination.json")
        boundary = read(source/"boundary.json")
        from calibration.mosaix_run_control import _inspect
        state = _inspect(source)
        if (manifest["config"]["run_number"] != 93 or manifest["daq_planes"] != [1,0,2,6,3,4]
                or manifest["expected_active_layer_mask"] != 63 or termination["exit_code"] != 0
                or termination["error"] or termination["drain_timed_out"]
                or any(row["run_id"] != source.name for row in (manifest, termination, boundary))
                or digest(Path("result/libalgorithms_tracking.so")) != read(source/"environment.json")["provider_sha256"]):
            raise ValueError("Expected unchanged Run 93 input, mask and tracking provider")
        if (source/"verification.json").is_file():
            report = read(source/"verification.json")
            if not report["passed"] or report["run_id"] != source.name:
                raise ValueError("Failed or mismatched capture verification")
        elif not (termination["operator_stop_requested"] and boundary["reason"] == "operator_stop"
                  and state["state"] in ("stopped","verifying")):
            raise ValueError("Missing capture verification")
        else:
            print("Operator-stopped source without full verification. Rechecking admitted TFs only.")
            cfg["partial_source"] = True
        cfg.update(archive=str(source), first_set=args.first_set)
        total = 0
        for row in intervals(source, args.tracks, args.set_seconds):
            total += row["selected"]
            print("Set", row["set_id"], "TF", row["first_tf"], "to", row["last_tf"],
                  "accepted", row["selected"], row["close_reason"], flush=True)
            if args.first_set:
                break
        if (not args.first_set and (source/"verification.json").is_file()
                and total != read(source/"verification.json")["selected"]):
            raise ValueError("Selected-track total differs from verified source")
    return cfg


def command(cfg, source, output):
    argv = [sys.executable, "-Bu", "-m", "calibration.alignment.set_runner", str(source), str(output),
            "--nominal", str(NOMINAL)]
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


def verify(output, run, *, first_only=False):
    root = output/"set_alignment"
    progress = read(root/"progress.json")
    identity = read(run/"manifest.json")["run_id"]
    if progress["state"] != "COMPLETED" or progress["run_id"] != identity or not progress["sets"]:
        raise ValueError("Incomplete set alignment")
    initial = read(root/"initial.json")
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
                or any(receipt[k] != v for k, v in row.items())
                or receipt["root_sha256"] != digest(folder/"reconstructed.root")
                or receipt["mask_sha256"] != initial["mask_sha256"]
                or receipt["geometry_hash"] != geometry_hash(receipt["geometry"])):
            raise ValueError(f"Inconsistent set output {index}")
        if progress.get("chi2_diagnostic_only"):
            if (row["status"] == "STABLE" and not valid_residuals(row.get("stable_residuals"))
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


def compact(folder, run):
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
    # No globbing over the source or older runs. Only files made by this launcher.
    for name in ("manifest.json", "verification.json", "termination.json", "boundary.json"):
        shutil.copyfile(run/name, folder/name)
    (run/"set_alignment").rename(folder/"set_alignment")
    for path in (run, folder/"navigation-probe", folder/"derivative-probe",
                 folder/"five-point-probe", folder/"pede-preflight"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
    print("Removed provisional Run 93 capture. Final ROOT and calibration files:",
          (folder/"set_alignment").resolve(), flush=True)

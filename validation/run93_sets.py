"""Run 93 integration for same-interval ACTS + Pede alignment."""
from pathlib import Path
import math
from calibration.alignment.set_outputs import command as set_command, verify, archive, compact

from calibration.alignment.set_intervals import intervals, read, set_windows
from calibration.alignment.set_runner import MIN_SEARCH_CUT
from research_common import digest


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
    return set_command(cfg, source, output, nominal=NOMINAL)

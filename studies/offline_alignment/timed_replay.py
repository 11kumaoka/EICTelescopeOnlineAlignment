#!/usr/bin/env python3
"""Offline one-set study for the current MOSAIX reconstruction.

python3 -B studies/offline_alignment/timed_replay.py RUN_DIR --tracks 500 --plan
bash environment/run.sh python3 -B studies/offline_alignment/timed_replay.py RUN_DIR result/trial500 --tracks 500

RUN_DIR is a verified acquisition with retained journals, not a compact report.
Set numbers are zero-based and change with --tracks. Each trial starts independently.
The output is one standalone set, not a complete run. All times are wall seconds.
fit_s includes Pede. final_replay_s includes PODIO verification. Input selection,
startup and live data collection are excluded from worker_s.
"""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sys
from time import perf_counter
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration.alignment.set_intervals import intervals, read
from calibration.alignment.wire_segments import wire_directory
from research_common import REPO, digest
if __package__:
    from .pede_trace import parse_trace
else:
    from pede_trace import parse_trace


def parse_log(log):
    """Use the it/fc table only. PTLINE iterations and the it=0 baseline do not count."""
    match = re.search(r"maximum number of iterations\s*=\s*(\d+)", log)
    points = parse_trace(log)
    return dict(log_limit=int(match[1]) if match else None, trace=points,
                iterations=points[-1]['it'] if points else None,
                function_evaluations=points[-1]['fc'] if points else None)


def steering_override(original, limit):
    def steering(*args, **kwargs):
        text = original(*args, **kwargs)
        expected = "method inversion 3 0.001\n"
        if text.count(expected) != 1 or sum(line.startswith("method ") for line in text.splitlines()) != 1:
            raise RuntimeError("Unexpected Pede steering. Review this study for the current revision.")
        return text.replace(expected, f"method inversion {limit} 0.001\n")
    return steering


def select(args):
    run = args.run.resolve()
    src, verified = read(run/"manifest.json"), read(run/"verification.json")
    cfg = src['config']
    directory = wire_directory(run, cfg)
    if not ((directory/'wire.jsonl').is_file() or (directory/'wire/000000000000.jsonl').is_file()):
        raise ValueError("Missing retained MXTF data. Capture with --debug before replaying the full run.")
    cursor = directory/"wire/released.json"
    if cursor.is_file() and read(cursor)["segments"]:
        raise ValueError("MXTF data already released. Replay requires a retained --debug run.")
    end = read(run/"termination.json")
    if (verified["passed"] is not True or end["exit_code"] != 0
            or not src["run_id"] == verified["run_id"] == end["run_id"]):
        raise ValueError("Require one verified, cleanly terminated acquisition")
    for name in ("geometry.json", "pixel_mask.json"):
        if digest(run/name) != src["sha256"][name]:
            raise ValueError(f"Changed source file: {name}")
    total = complete = 0
    row = None
    for interval in intervals(run, args.tracks):
        total += interval["selected"]
        if interval["close_reason"] == "tracks":
            if complete == args.set_index:
                row = interval
            complete += 1
    if total != verified["selected"]:
        raise ValueError("Acquisition and journal track counts disagree")
    if row is None:
        raise ValueError(f"{total} accepted tracks, {complete} complete sets. Set {args.set_index} unavailable.")
    files = ['calibration/alignment/'+f+'.py' for f in ('set_intervals','wire_segments','set_fit','set_runner','versioned_pede')]
    files += ['calibration/reconstruction/set_replay.py']
    info = dict(source_sha256={f:digest(REPO / f) for f in files}, manifest_sha256=digest(run/'manifest.json'),
                run_id=src["run_id"], tracks_target=args.tracks, source_selected=total,
                complete_sets=complete, interval=row, iterations_limit=args.iterations,
                pede_limit=args.pede_iterations, jobs=1,
                tf_start_span_s=None if row["first_window"] is None else (row["last_window"]-row["first_window"]) *
                    src["config"].get("integration_window_ps", 50_000_000) / 1e12)
    if args.nominal:
        model = read(args.nominal)
        if "geometry" in model:
            if (model.get("run_id")==src["run_id"] and model.get("last_tf",row["first_tf"])>=row["first_tf"]):
                raise ValueError("Use a previous, disjoint interval for a warm-start receipt")
            if model.get("status") != "STABLE":
                raise ValueError("A calibration receipt must be STABLE")
            import hashlib
            encoded=json.dumps(model["geometry"],allow_nan=False,sort_keys=True,separators=(",",":"))
            if model.get("geometry_hash")!=hashlib.sha256(encoded.encode()).hexdigest():
                raise ValueError("Changed nominal calibration receipt")
            model = model["geometry"]
        if model["layer_x_mm"] is None or len(model["layer_x_mm"]) != len(read(run/"geometry.json")["layer_x_mm"]):
            raise ValueError("Nominal geometry layer count mismatch")
        info["nominal_sha256"] = digest(args.nominal)
    else:
        model = None
    return info, model


def trial(args, info, model):
    from calibration.alignment import set_runner as runner, versioned_pede as pede
    out = args.output.resolve()
    if out.is_relative_to(args.run.resolve()) or args.output.is_symlink():
        raise ValueError("Use a fresh output outside the source run")
    steering = steering_override(pede._steering, args.pede_iterations)
    steering([], "", 0.)  # check compatibility before creating any output
    original_pede, original_replay, original_fit = pede.run_pede, runner.set_replay.replay, runner.set_fit.fit_set
    steps = info["steps"] = []

    def timed_pede(binary, before, job, *a, **kw):
        call = dict(input_sha256=before)
        steps[-1]["pede"].append(call)
        t0 = perf_counter()
        try:
            result = original_pede(binary, before, job, *a, **kw)
            call.update(status=result[1], process_s=result[2])
            return result
        finally:
            call["call_s"] = perf_counter() - t0
            path = job/"millepede.log"
            if path.is_file():
                call.update(parse_log(path.read_text(errors="replace")))
                if call["iterations"] is None or call["log_limit"] != args.pede_iterations:
                    call["warning"] = "Unparsed iteration table or unexpected limit. Inspect the retained log."
                    (out/f"pede-{len(steps)-1}-{len(steps[-1]['pede'])}.log").write_bytes(path.read_bytes())

    def timed_replay(*a, **kw):
        final = kw.get("final", False)
        if final:
            info["to_final_start_s"] = perf_counter()-start
        else:
            steps.append(dict(iteration=kw["iteration"], pede=[]))
        t0 = perf_counter()
        try:
            stats = original_replay(*a, **kw)
            (info if final else steps[-1])["replay_tracks"] = stats["tracks"]
            return stats
        finally:
            if final:
                info["final_replay_s"] = perf_counter() - t0
            else:
                steps[-1]["replay_s"] = perf_counter() - t0

    def timed_fit(*a, **kw):
        t0 = perf_counter()
        try:
            return original_fit(*a, **kw)
        finally:
            steps[-1]["fit_s"] = perf_counter() - t0

    out.mkdir(parents=True, exist_ok=False)
    try:
        nominal = None
        if model is not None:
            nominal = out/"nominal.json"
            nominal.write_text(json.dumps(model, allow_nan=False))
        policy = args.policy or args.run.parent.parent/"policy.json"
        worker = runner.Coordinator(args.run, out, tracks=args.tracks, iterations=args.iterations,
                                    jobs=1, nominal=nominal, policy=read(policy) if args.policy or policy.exists() else None)
        info["initial_id"] = worker.v0
        row = dict(info["interval"], history=[], status="QUEUED", tracks=info["interval"]["selected"])
        worker.progress["sets"].append(row)
        with ExitStack() as stack:
            for obj, name, replacement in [(pede, "_steering", steering), (pede, "run_pede", timed_pede),
                                           (runner.set_replay, "replay", timed_replay),
                                           (runner.set_fit, "fit_set", timed_fit)]:
                stack.enter_context(patch.object(obj, name, replacement))
            start = perf_counter()
            try:
                worker.worker(row)  # same extract, iterate, final replay and receipt checks as production
            finally:
                info["worker_s"] = perf_counter() - start
        worker.check_published(row)
        worker.report(state="COMPLETED")
        info.update(status=row["status"], reason=row["reason"], final_tracks=row["tracks"],
                    evaluations=len(row["history"]), stable_axes=None)
        if len(steps) != len(row["history"]):
            raise ValueError("Mismatched replay history")
        for step, history in zip(steps, row["history"]):
            step.update({k: history[k] for k in ("stage", "status", "reason", "tracks", "residual_um")})
            step.update(mean_chi2=history["mean_chi2"], mean_chi2_ndf=history["chi2_ndf"],
                        geometry_hash=history["geometry_hash"], mille_chi2_ndf=history["metrics"]["chi2_ndf"])
            calls = [item for item in history["trials"] if item.get("pede_status") is not None]
            if len(step["pede"]) != len(calls):
                raise ValueError("Mismatched Pede calls")
            for call, item in zip(step["pede"], calls):
                call.update(stage=item["stage"], sigma_scale=item["sigma_scale"])
                if call.get("status", [None])[0] != str(item["pede_status"]):
                    raise ValueError("Inconsistent solver status")
        if row["status"] == "STABLE":
            info["stable_axes"] = list(runner.set_fit.STAGES[steps[-1]["stage"]])
    except Exception as error:
        info.update(status="FAILED", error=str(error))
        raise
    finally:
        (out/"timing.json").write_text(json.dumps(info, indent=2, allow_nan=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--plan", action="store_true", help="Validate journals and print chosen interval only")
    parser.add_argument("--tracks", type=int, default=100)
    parser.add_argument("--set-index", type=int, default=0)
    parser.add_argument("--iterations", type=int, default=12)
    parser.add_argument("--pede-iterations", type=int, default=3)
    parser.add_argument("--nominal", type=Path, help="Geometry JSON or an independent STABLE calibration.json")
    parser.add_argument("--policy", type=Path, help="Use a saved policy, default to capture's policy or built-in rules")
    args = parser.parse_args()
    if not args.plan and not args.output:
        parser.error("A fresh output directory is required")
    if not (1 <= args.iterations <= 1000 and args.pede_iterations > 0 and args.tracks > 0):
        parser.error("Use positive counts and 1–1000 outer evaluations")
    try:
        info, model = select(args)
        if not args.plan:
            trial(args, info, model)
        if args.plan:
            print(json.dumps(info, indent=2))
        else:
            print(" k    tracks   ACTS mean chi2    replay s      fit s   Pede calls")
            for step in info['steps']:
                chi=step['mean_chi2']
                print(f"{step['iteration']:2d} {step['tracks']:9d} "
                      f"{chi if chi is not None else float('nan'):16.3f} {step['replay_s']:11.3f} "
                      f"{step['fit_s']:10.3f} {len(step['pede']):12d}")
            print(f"{info['status']}  worker_s={info['worker_s']:.3f}  {info['reason']}")
            print("Details:",args.output/'timing.json')
    except (KeyError, OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

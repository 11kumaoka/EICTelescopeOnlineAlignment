#!/usr/bin/env python3
"""Reprocess measured Run 93 with quality-gated, all-plane six-axis feedback.

Launch from the checkout that contains result/run000093 with the verified
baseline and local dependencies. The host uses the pinned Linux container.
Use --check for a host-only configuration and raw-input check.
Use --profile direct --iterative to re-track each set from nominal geometry.
Use --profile direct to test online tracking from nominal geometry without coarse alignment.
Use --profile survey --freeze for the uncorrected six-plane starting point.
Use --profile recovery for the Run 93 measured layout, additional seeds,
both CKF directions and controlled single-outlier five-point fits.
Use --freeze to record v0 only, without Pede or online geometry publication.
Use --coarse-from DIR to estimate a fresh pre-fit from a static measured run.
If replay fails, the monitor stays open on interactive terminals. A read-only
monitor.html is also saved next to web.log if a closed snapshot is available.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time

HERE = Path("result/run000093")


def source():
    if not (HERE/"baseline.json").exists():
        choices = [p for p in HERE.glob("geometry-trial-*/runs/run-93-*")
                   if (p/"verification.json").is_file() and read(p/"verification.json").get("passed")]
        check(len(choices) == 1, "Specify a verified source via result/run000093/baseline.json")
        return choices[0]
    baseline = read(HERE / "baseline.json")
    folder, run_id = baseline["directory"], baseline["run_id"]
    if any(Path(x).name != x or x in ("", ".", "..") for x in (folder, run_id)):
        raise ValueError("Invalid baseline directory")
    return HERE / folder / "runs" / run_id

COMMIT = "d8d26f698efd6bd4d6c3ac3ab31ce4c0cb6d0371"
ORDER = [1, 0, 2, 6, 3, 4]
DEFAULT_TRACKS = 100
SEED_RADIUS_MM = 5.0
PYTHON = [sys.executable, "-Bu"]
CONTROL = PYTHON + ["-m", "calibration.mosaix_run_control"]


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    with path.open("x") as f:
        json.dump(value, f, indent=2, allow_nan=False)
        f.write("\n")


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1024*1024), b""):
            h.update(part)
    return h.hexdigest()


def validate_inputs():
    from visualization.mosaix.server import BUNDLE, SHA256
    ORIGINAL = source()
    BASE = ORIGINAL.parents[1]
    from mosaixReplayer.mxcr import read_header
    sp.run(["git", "merge-base", "--is-ancestor", COMMIT, "HEAD"], check=True)
    check(sha(BUNDLE) == SHA256, "JSROOT checksum mismatch")
    manifest = read(ORIGINAL / "manifest.json")
    check(sha(ORIGINAL / "manifest.json") == read(ORIGINAL / "state.json")["manifest_sha256"],
          "Source manifest changed")
    check(read(ORIGINAL / "verification.json")["passed"], "Original run did not pass verification")
    for name in ("geometry.json", "geometry.xml", "pixel_mask.json"):
        check(sha(ORIGINAL/name) == manifest["sha256"][name], "Changed input: "+name)
    planes = read(BASE / "planes.json")
    check(planes["daq_planes"] == manifest["daq_planes"] == ORDER, "DAQ order mismatch")
    previous = (BASE / "replay.log").read_text()
    receipt = json.loads(previous[previous.index("{"):])
    checksums = {r["plane"]: r["sha256"] for r in receipt["sources"]}
    check(len(planes["sources"]) == 6 and set(checksums) == set(ORDER) ==
          {s["plane"] for s in planes["sources"]}, "Incomplete six-plane wiring")
    for row in planes["sources"]:
        file = Path(row["file"]).relative_to("/work")
        with file.open("rb") as stream:
            check(read_header(stream).metadata["source"]["chip_name"] == row["chip"], str(file))
        check(sha(file) == checksums[row["plane"]], "MXCR changed: "+str(file))
    check(sha(Path("result/libalgorithms_tracking.so")) ==
          read(ORIGINAL / "environment.json")["provider_sha256"], "Tracking provider changed")
    print("Verified Run 93, six MXCR files, geometry, mask, tracking provider and JSROOT.", flush=True)


PROFILES = {"standard":"0", "navigation":"0", "layers":"0", "geometry":"0",
            "seeds":"seeds", "backward":"backward", "combined":"1", "recovery":"1",
            "cold":"1", "survey":"0", "direct":"1"}
FIVE_POINT = ("recovery", "cold", "direct")


def seed_radii(profile):
    from calibration.alignment.set_runner import PREFERRED_SEED_MM
    preferred = PREFERRED_SEED_MM if profile in ("survey", "direct") else 1.
    return {"preferred_seed_residual_mm": preferred, "max_residual": SEED_RADIUS_MM}


def prepare(folder, profile="standard", coarse_from=None, freeze=False, tracks=DEFAULT_TRACKS, set_seconds=None, sets=None):
    from calibration import mosaix_run_control as rc
    ORIGINAL = source()
    BASE = ORIGINAL.parents[1]
    if profile in ("cold", "survey", "direct"):
        if profile in ("survey", "direct"):
            check(not coarse_from, "Nominal profiles cannot use --coarse-from")
            check(profile != "survey" or freeze, "Survey requires --freeze")
            print("Uncorrected nominal geometry, no coarse fit.", flush=True)
            from validation.run93_sets import NOMINAL
            shutil.copyfile(NOMINAL, folder/"geometry.json")
        else:
            check(coarse_from, "Cold start requires --coarse-from with a verified time sample")
            from calibration.alignment import mosaix_cold_start as cold
            stats = cold.prepare(coarse_from, folder, original=ORIGINAL)
            print("Survey X (mm)", stats["survey_x_mm"], "Y = Z = 0",
                  "\nEstimated v0 X (mm)", [round(x, 4) for x in stats["layer_x_mm"]],
                  "\nHoldout before", stats["holdout_before"], "after", stats["holdout_final"], flush=True)
    elif profile not in ("standard", "navigation"):
        from calibration.alignment import mosaix_bootstrap
        check(profile != "layers" or coarse_from, "The layers-only study requires --coarse-from")
        stats = (mosaix_bootstrap.prepare(coarse_from, ORIGINAL, folder, use_shape=profile!="layers")
                 if coarse_from else mosaix_bootstrap.preset(ORIGINAL, folder))
        print("Initial relative alignment", stats["layer_applied"], "central gap (µm)",
              round(stats["gaps_um"][2],2), "validation", stats["holdout_final"], flush=True)
    else:
        check(not coarse_from, "Use a geometry or recovery profile with --coarse-from")
        shutil.copyfile(ORIGINAL/"geometry.json", folder/"geometry.json")
    shutil.copyfile(ORIGINAL/"pixel_mask.json",folder/"pixel_mask.json")
    shutil.copyfile(BASE/"planes.json", folder/"planes.json")
    c = read(ORIGINAL/"manifest.json")["config"]
    c["geometry"]["config"] = str(folder/"geometry.json")
    c["pixel_mask_file"] = str(folder/"pixel_mask.json")
    c["output_directory"] = str(folder/"runs")
    check(c["unfolder"]["event_identification"] == "time", "Need time-selected Run 93 events")
    radii = seed_radii(profile)
    c["unfolder"].update(radii)
    print("Seed search (mm):", radii["preferred_seed_residual_mm"], "then", radii["max_residual"],
          "with unique paths only.", flush=True)
    c["alignment"].update(min_layers=5, require_endpoints=True, accepted_tracks_per_batch=tracks,
                          fit_only=False, online=not freeze, mode="xyzrxyz", fixed_layers=[])
    c["alignment"].pop("max_set_seconds", None)
    if set_seconds is not None:
        c["alignment"]["max_set_seconds"] = set_seconds
        c["workers"] = 1  # Time cuts apply in acquisition order, never in worker completion order.
    if profile != "standard":
        c["tracking"]["recovery"] = PROFILES[profile]
    if profile in FIVE_POINT:
        c["alignment"]["max_outliers"] = 1
    check(c["run_number"] == 93 and c["geometry"]["pose"] == "corrected" and
          c["endpoint"] == "tcp://127.0.0.1:5556" and c["monitoring"]["builder_acquisition"]
          and c["monitoring"]["snapshots"], "Unexpected run configuration")
    check(c["tracking"]["chi2_cut_off"] == 15, "Run 93 comparison requires chi2 < 15")
    if sets:
        check(profile=="direct" and freeze and sets["tracks"]==tracks and set_seconds is None,
              "Set replay requires a dedicated acquisition pass")
        c["tracking"]["chi2_cut_off"] = sets["search_cut"]
        print("Fixed CKF cut", sets["search_cut"], "· set options", sets, flush=True)
    rc._validate(c)
    if tracks < 15 and not freeze:
        print("Fitting only: fewer than 15 independent parent TFs cannot approve an update.", flush=True)
    print("Track limit", tracks, "· acquisition time limit (s)", sets["seconds"] if sets else set_seconds,
          "· acquisition workers", c["workers"], flush=True)
    save(folder/"run.json", c)
    save(folder/"workflow.json", dict(source_run=ORIGINAL.name, tracks=tracks, max_set_seconds=set_seconds,
                                      seed_search_mm=radii, skip_reversed_stf=True, apply_geometry="frozen" if freeze else "quality_approved",
                                      profile=profile, tracking_mode=PROFILES[profile],
                                      navigator=("Acts::Navigator" if profile=="standard" else "Acts::TryAllNavigator"),
                                      alignment_derivative_check=profile!="standard", chi2_cut_off=c["tracking"]["chi2_cut_off"], sets=sets,
                                      initial_geometry_sha256=sha(folder/"geometry.json"),
                                      max_outliers=c["alignment"].get("max_outliers",0),
                                      mode="xyzrxyz", fixed_layers=[]))
    return c


def check_intervals(builder, expected, frames, skipped):
    """Prove coverage using acquisition trigger pairs, independently of dense wire IDs."""
    received, excluded = set(), set()
    with (builder/"subtf-windows.jsonl").open() as stream:
        for index, line in enumerate(stream):
            record = json.loads(line)
            first, last = record["sync"]["trigger_ids"]
            check(record["timeframe_id"] == index and last == first+1 and first not in received,
                  "Repeated or malformed transmitted interval")
            received.add(first)
    with (builder/"audit.jsonl").open() as stream:
        for line in stream:
            if "skipped_reversed_stf" not in line:
                continue
            row = json.loads(line)
            if row["kind"] != "skipped_reversed_stf":
                continue
            first, last = row["trigger_ids"]
            check(last == first+1 and first not in excluded and row["reversed_layers"]
                  and row["dropped_layers"] == list(range(6)), "Incomplete all-layer exclusion")
            excluded.add(first)
    check(len(received) == frames and len(excluded) == skipped and not received & excluded
          and received | excluded == set(range(1, expected+1)), "Input trigger coverage mismatch")
    return sorted(excluded)


def build_step(folder, argv):
    """Keep diagnostics even when a parallel build ends with only gmake Error 2."""
    first_error = None
    with (folder/"build.log").open("a", encoding="utf-8", buffering=1) as log:
        print("$", *argv, file=log)
        with sp.Popen(argv, stdout=sp.PIPE, stderr=sp.STDOUT,
                      encoding="utf-8", errors="replace") as proc:
            for line in proc.stdout:
                log.write(line)
                print(line, end="", flush=True)
                if first_error is None and ("error:" in line.lower() or line.startswith("CMake Error")):
                    first_error = line.strip()
    if proc.returncode:
        detail = f"\n{first_error}" if first_error else ""
        raise RuntimeError(f"{argv[0]} exited with status {proc.returncode}. See {folder/'build.log'}{detail}")


def inside(folder):
    from calibration import mosaix_run_control as rc
    from research_common import prefix
    from visualization.mosaix.event_monitor import event_monitor
    from visualization.mosaix.fit_monitor import run_data
    from mosaixReplayer.mxcr_filesink import load_sources
    import zmq  # Check the transport before starting the receiver.
    prefix()
    workflow = read(folder/"workflow.json")
    profile = workflow["profile"]
    sets = workflow.get("sets")
    from validation import run93_sets
    size = workflow["tracks"]
    check(PROFILES[profile] == workflow["tracking_mode"] and
          sha(folder/"geometry.json") == workflow["initial_geometry_sha256"],
          "Replay configuration changed")
    search = profile!="standard"
    mode = PROFILES[profile]
    os.environ.pop("MOSAIX_RECOVERY_TRACKING",None)
    if sets:
        os.environ.update(MOSAIX_SHORT_SEEDS="1", MOSAIX_TILE_RETRY="1")
    if not (sets and "archive" in sets):
        ORIGINAL = source()
        check([s["plane"] for s in load_sources(folder/"planes.json")] == ORDER, "Wrong wiring")
    print("Building C++ and running CTest...", flush=True)
    build_step(folder, ["cmake","-S","localDetEICrecon/experimental/telescope","-B","build/step1",
            "-DCMAKE_BUILD_TYPE=Release","-DBUILD_TESTING=ON","-DMOSAIX_RUN93_FULL_SEARCH="+("ON" if search else "OFF")] +
           ["-DTELESCOPE_BUILD_"+key+"=ON" for key in ("MOSAIX_SPLITTING","MOSAIX_MONITORING",
            "MILLE_PROBE","STREAMING_SERIALIZATION","ZMQ_EVENT_SOURCE","ZMQ_TRANSPORT")])
    # The local CKF wrapper includes the installed header with the same name.
    # Check the generated search path before compiling the rest of the project.
    flags = Path("build/step1/CMakeFiles/MosaixTracking.dir/flags.make")
    if flags.is_file():
        root = Path("localDetEICrecon/experimental/telescope").resolve()
        check("-I" + str(root) not in flags.read_text().split(),
              "Local telescope root shadows the installed CKFTracking.h")
    build_step(folder, ["cmake","--build","build/step1","--target","MosaixTracking","MosaixMille","-j2"])
    build_step(folder, ["cmake","--build","build/step1","-j2"])
    build_step(folder, ["ctest","--test-dir","build/step1","--output-on-failure"])
    for lib in ("MosaixTracking.so", "MosaixMille.so"):
        check(b"require_endpoints" in (Path("build/step1")/lib).read_bytes(), "Old plugin: "+lib)
    if search:
        check(b"nonFiniteDerivative" in Path("build/step1/MosaixTracking.so").read_bytes(),
          "Rebuild MosaixTracking with the Run 93 derivative check")
    sp.run(PYTHON + ["-m", "unittest", "validation.test_mosaix_gauge",
                      "validation.test_measured_quality", "validation.test_mosaix_measured_online",
                      "validation.test_mosaix_single_outlier", "validation.test_mosaix_bootstrap",
                      "validation.test_run93_diagnostics", "validation.test_mosaix_tracking_monitor",
                      "validation.test_mosaix_timed_quality", "validation.test_mosaix_timed_verify",
                      "validation.test_run93_set_timing"],
           env=dict(os.environ, MOSAIX_PEDE_TEST_OUTPUT=str((folder/"pede-preflight").resolve())),
           check=True)
    if sets:
        for library, switch in (("MosaixSplitting", b"MOSAIX_SHORT_SEEDS"),
                                ("MosaixTracking", b"MOSAIX_TILE_RETRY")):
            check(switch in Path(f"build/step1/{library}.so").read_bytes(), f"Rebuild {library} for Run 93")
        check(b"cholesky_mm" in Path("build/step1/MosaixMille.so").read_bytes(),
              "Rebuild MosaixMille with the measurement factors for set validation")
        sp.run(PYTHON + ["-m","unittest","validation.test_mosaix_set_fit",
                         "validation.test_mosaix_set_replay","validation.test_mosaix_set_runner",
                         "validation.test_mosaix_events", "validation.test_run93_tracking"],
               check=True)
        if "archive" in sets:
            os.environ["MOSAIX_RECOVERY_TRACKING"] = mode
            sp.run(run93_sets.command(sets, sets["archive"], folder), check=True)
            if sets.get("compare_tracking"):
                from validation.run93_tracking import compare
                compare(Path(sets["archive"]), folder, folder/"tracking-comparison.json")
            return
    if search:
        from validation.run93_navigation import probe, compare
        if profile in FIVE_POINT:
            from validation.run93_five_point import probe as five_point_probe
            five_point_probe(folder, ORIGINAL, max(2, size))  # Probe needs one incomplete record.
        os.environ["MOSAIX_RECOVERY_TRACKING"] = mode
        probe(folder, ORIGINAL, backward=mode in ("1","backward"))
    saved = rc.configure(folder/"run.json")
    config = saved["manifest"]["config"]
    frozen = workflow["apply_geometry"] == "frozen"
    check(config["alignment"]["online"] == (not frozen), "Geometry publication mode changed")
    out, rid = config["output_directory"], saved["run_id"]
    run = Path(out)/rid
    validate_geometry(folder,run,ORIGINAL,profile)
    if profile in ("standard","navigation"):
        check(sha(run/"geometry.xml")==sha(ORIGINAL/"geometry.xml"),"Original XML changed")
    print("New run:", run, flush=True)
    save(folder/"configured.json", saved)
    processes = []
    with ExitStack() as stack:
        def start(name, cmd):
            log = stack.enter_context((folder/(name+".log")).open("xb"))
            proc = sp.Popen(cmd, stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT)
            processes.append((name,proc))
            return proc

        def healthy():
            for name, proc in processes:
                if proc.poll() not in (None,0):
                    raise RuntimeError(name+" failed, see "+str(folder/(name+".log")))

        def wait_for(path, owner):
            limit = time.monotonic()+240
            while not path.is_file():
                healthy()
                check(owner.poll() is None and time.monotonic()<limit, "Not ready: "+str(path))
                time.sleep(.5)

        started = time.monotonic()
        control = start("control", CONTROL+["start",out,rid])
        try:
            wait_for(run/"ready.json", control)
            builder = start("builder", PYTHON+["-m","mosaixReplayer.direct_mxcr_zmq",
                "--input-config",str(folder/"planes.json"),"--output-dir",str(run/"builder"),
                "--sync-mode","periodic-trigger","--skip-reversed-stf","--mxtf-sender","build/step1/streaming_zeromq/MosaixMxtfSender",
                "--mxtf-ready",str(run/"ready.json"),"--run-number","93","--output-endpoint",config["endpoint"],
                "--idle-ms","300000","--timeout-ms","5000","--profile-stream"] +
                (["--compact-stream"] if sets and not sets["debug"] else []))
            wait_for(run/"builder/ready.json", builder)
            start("replay", PYTHON+["-m","mosaixReplayer.mxcr_filesink","send",str(folder/"planes.json"),
                "--trigger-synchronized","--chunk-size","32768","--hwm","1","--timeout-ms","120000","--end-marker",
                "--builder-summary",str(run/"builder/summary.json")])
            if sets:
                start("set-worker", run93_sets.command(sets, run, run))
            print(f"Run 93 · target {size} accepted tracks per set · all six layers",
                  "· independent set iterations" if sets else
                  "· fixed geometry v0" if frozen else "· measured feedback", flush=True)
            tick = 0
            while any(p.poll() is None for _, p in processes):
                healthy()
                if time.monotonic() >= tick:
                    tick = time.monotonic()+30
                    if sets and (run/"set_alignment/progress.json").is_file():
                        progress = read(run/"set_alignment/progress.json")
                        print("Track sets:", [(x["set_id"], x["status"], len(x["history"]))
                                             for x in progress["sets"][-4:]], flush=True)
                    path = run/"online_alignment.json"
                    if path.is_file():
                        data = read(path)
                        print(time.strftime("%H:%M:%S"), "v", data["version"], data["state"],
                              data["reason"], "fits", data["batches"], "warnings", data["warnings"],
                              "decisions", data["decisions"], "updates", data["updates"], flush=True)
                time.sleep(1)
            healthy()
            report = read(run/"verification.json")
            transport = read(run/"builder/summary.json")
            elapsed = time.monotonic() - started
            if frozen:
                check(not (run/"online_alignment.json").exists() and report["geometry_version"]==0
                      and not (run/"mailbox").exists(), "Unexpected geometry update during comparison")
                feedback = dict(version=0,state="frozen",batches=report["complete_batches"],fits=0)
            else:
                feedback = read(run/"online_alignment.json")
            check(read(run/"state.json")["state"]=="completed" and report["passed"]
                  and report["alignment_verified"] and transport["clean_input"]
                  and transport["frames"] == report["timeframes"]
                  and report["complete_batches"] == feedback["batches"]
                  and report["geometry_version"] == feedback["version"],
                  "Check verification.json and transport logs")
            if search:
                compare(run, profile)
            removed = check_intervals(run/"builder", 100000, transport["frames"],
                                      transport["skipped_reversed_stf"])
            if sets:
                result = run93_sets.verify(run, run)
                check(result["selected"] == report["selected"], "Acquisition counts differ")
                summary = dict(profile="iterative", replay_seconds=elapsed, **result,
                               excluded_trigger_ids=removed, acquisition_resolved=report["tracks"])
                save(folder/"summary.json", summary)
                print("Verified", summary, flush=True)
                if sets.get("compare_tracking"):
                    from validation.run93_tracking import compare
                    compare(run, run, folder/"tracking-comparison.json")
                return
            events = event_monitor(run)
            fits = run_data(run)
            check(events and events["events"] and fits, "Missing Monitoring data")
            rows = [r for group in fits["versions"] for r in group["rows"]
                    if r["status"] not in ("collecting", "incomplete")]
            check(len(rows) == report["complete_batches"] and
                  all(0 < row["count"] <= size and (row["count"] == size or
                      (workflow["max_set_seconds"] is not None and row["close_reason"] == "time"))
                      for row in rows) and
                  sum(row["count"] for row in rows) + report["partial_tracks"] == report["selected"],
                  "Track set totals disagree with verified receipts")
            summary = dict(profile=profile, replay_seconds=elapsed, timeframes=report["timeframes"], resolved=report["tracks"],
                           selected=report["selected"], partial=report["partial_tracks"],
                           excluded_trigger_ids=removed, feedback=feedback,
                           geometry=report["geometry_version"], event_display=len(events["events"]),
                           versions=fits["versions"])
            from validation.run93_set_timing import summarize
            try:
                timing = summarize(run)
                save(folder/"track-sets.json", timing)
                print("Track set spans (acquisition seconds):", timing["complete_span_s"], flush=True)
            except (OSError, ValueError, KeyError) as error:
                print("Track set timing unavailable:", error, file=sys.stderr, flush=True)
            save(folder/"summary.json",summary)
            print("Verified", {k:v for k,v in summary.items() if k!="versions"}, flush=True)
            if frozen:
                check(len(rows)==report["complete_batches"], "Missing frozen batches")
                return
            if not rows and not feedback["batches"]:
                print("No complete alignment set. Check track counts and set limits.", flush=True)
                return
            deficient = [r for r in rows if r.get("failure_kind") == "rank_deficient"]
            if deficient:
                print("Rank-deficient sets (not applied):", len(deficient), flush=True)
            check(len(rows) == feedback["batches"] and
                  all((r["status"] == "failed" and r.get("failure_kind") == "rank_deficient") or
                      (r["status"] in ("fitted","fitted_with_warnings") and
                       r.get("chi2_sum") is not None and len(r["estimates"]) == 36) for r in rows),
                  "Check Pede fit, rank or parameter errors in mailbox/jobs")
        finally:
            if control.poll() is None:
                try:
                    rc.stop(out,rid)
                except Exception as err:
                    print("Stop:",err,file=sys.stderr)
            for _,proc in reversed(processes[1:]):
                if proc.poll() is None:
                    proc.terminate()
            if control.poll() is None:
                control.wait(timeout=240)


def monitor(folder,run):
    with (folder/"web.log").open("xb") as log:
        server = sp.Popen(PYTHON+["visualization/mosaix/server.py","--snapshots",str(run/"snapshots"),
            "--alignment-run",str(run),"--window-log",str(run/"builder/subtf-windows.jsonl"),
            "--port","0"],stdout=log,stderr=sp.STDOUT)
    for _ in range(120):
        time.sleep(.2)
        lines=(folder/"web.log").read_text(errors="replace").splitlines()
        url=next((line for line in lines if line.startswith("http://127.0.0.1:")),None)
        if url:
            print("Monitoring",url,flush=True)
            if sys.platform=="darwin":
                sp.run(["open",url],check=False)
            return server
        if server.poll() is not None:
            break
    print("Monitor not ready. See",folder/"web.log",file=sys.stderr)
    return server


def finish_replay(folder, run, server, returncode):
    if returncode:
        message = "Run failed. Check the console and " + str(folder.resolve())
        if run is None and (folder/"build.log").is_file():
            message += "\nBuild log: " + str((folder/"build.log").resolve())
        if server and server.poll() is None:
            print(message, file=sys.stderr, flush=True)
        if run is not None and (run/"snapshots/latest.json").is_file():
            try:
                from visualization.mosaix.archive import export
                target = (folder/"monitor.html").resolve()
                export(run, target)
                print("Read-only monitoring snapshot:", target, flush=True)
            except Exception as error:
                # An optional export must never mask the replay failure.
                print("Monitor export failed:", error, file=sys.stderr, flush=True)
    else:
        print("Run complete. Results:", (folder/"summary.json").resolve(), flush=True)
    if server and server.poll() is None and (not returncode or sys.stdin.isatty()):
        print("The monitor remains available. Press Ctrl+C to close it.", flush=True)
        try:
            server.wait()
        except KeyboardInterrupt:
            if not returncode:
                raise
    if returncode:
        raise RuntimeError(message)


def validate_geometry(folder, run, original, profile):
    from geometry.mosaix import Geometry
    from io import BytesIO
    config = read(folder/"geometry.json")
    alignment = read(run/"alignment.json")
    manifest = read(run/"manifest.json")
    workflow = read(folder/"workflow.json")
    check(workflow["seed_search_mm"] == seed_radii(profile) and
          all(manifest["config"]["unfolder"][key] == value ==
              manifest["parameters"]["MosaixTimeframeSplitter:" + key]
              for key, value in seed_radii(profile).items()), "Run 93 seed radii mismatch")
    if workflow.get("sets"):
        check(manifest["parameters"]["MosaixTracking:MosaixCKF:Chi2CutOff"] ==
              workflow["sets"]["search_cut"] == workflow["chi2_cut_off"] and
              not manifest["config"]["alignment"]["online"], "Provisional CKF settings changed")
    seconds = workflow["max_set_seconds"]
    check(seconds == manifest["config"]["alignment"].get("max_set_seconds"), "Set duration changed")
    if seconds is not None:
        from calibration.alignment.measured_online import set_windows
        check(manifest["parameters"]["MosaixMille:maxSetWindows"] == set_windows(seconds)
              and manifest["parameters"]["MosaixMille:acquisitionLog"] == str(run.resolve()/"builder/acquisition.jsonl")
              and manifest["parameters"]["nthreads"] == 1, "Timed track set policy mismatch")
    else:
        check("MosaixMille:maxSetWindows" not in manifest["parameters"] and
              "MosaixMille:acquisitionLog" not in manifest["parameters"], "Unexpected timed track sets")
    check(workflow["tracks"] == manifest["config"]["alignment"]["accepted_tracks_per_batch"]
          == manifest["parameters"]["MosaixMille:acceptedTracksPerBatch"],
          "Run 93 alignment batch size mismatch")
    check(manifest["config"]["tracking"].get("recovery","0")==PROFILES[profile],
          "Tracking mode mismatch")
    check(alignment["require_endpoints"] and alignment["fixed_layers"]==[]
          and alignment.get("max_outliers",0)==int(profile in FIVE_POINT)
          and read(run/"geometry.json")==config, "Frozen geometry or selection mismatch")
    if profile in ("standard","navigation"):
        check(sha(run/"geometry.json")==sha(original/"geometry.json"), "Baseline mismatch")
    elif profile in ("survey", "direct"):
        from validation.run93_sets import NOMINAL
        check(sha(run/"geometry.json") == sha(NOMINAL) and
              (profile != "survey" or not manifest["config"]["alignment"]["online"]),
              "Expected nominal geometry and frozen survey")
    else:
        report = read(folder/"bootstrap.json")
        check(report["geometry_sha256"]==sha(original/"geometry.json"), "Changed bootstrap source")
        if profile == "cold":
            from calibration.alignment.mosaix_cold_start import NOMINAL
            check(report["nominal_sha256"] == sha(folder/"survey.json") == sha(NOMINAL)
                  and report["v0_sha256"] == sha(run/"geometry.json"), "Changed survey or fitted v0")
    xml = BytesIO()
    Geometry(config,pose="corrected").compact(acts_metadata=True).write(
        xml,encoding="utf-8",xml_declaration=True)
    check(xml.getvalue()==(run/"geometry.xml").read_bytes(),"Unexpected XML change")


def host(args):
    os.chdir(args.repo.resolve())
    sys.path.insert(0,str(Path.cwd()))
    from validation import run93_sets
    if (args.from_run or args.first_set or args.debug or args.compare_tracking) and not args.iterative:
        raise ValueError("Use --iterative for set replay options")
    sets = run93_sets.configure(args) if args.iterative else None
    frozen = bool(sets) or args.freeze
    seconds = None if sets else args.set_seconds
    if not args.from_run:
        ORIGINAL = source()
        validate_inputs()
    elif args.check:
        print("Archived set configuration OK. No acquisition started.", sets)
        return
    if args.check:
        from calibration import mosaix_run_control as rc
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            c = prepare(path,args.profile,args.coarse_from,frozen,args.tracks,seconds,sets)
            saved = rc.configure(path/"run.json")
            run = Path(c["output_directory"])/saved["run_id"]
            rc._validate_frozen(run, saved)
            validate_geometry(path,run,ORIGINAL,args.profile)
            if sets:
                print("Acquisition is fixed at nominal v0. Independent ACTS + Pede set worker enabled.")
                print("X/Y/Z/Rx first, then resolvable tilts. Alignment chi2 diagnostic only. "
                      "Residual plots use verified STABLE final replays.")
            print("Configuration check OK, no acquisition started.",sets or c["alignment"])
        return
    docker = sp.run(["docker","version","--format","{{.Server.Version}}"], text=True, stdout=sp.PIPE)
    check(docker.returncode == 0 and docker.stdout.strip(),
          "Cannot reach Docker. No replay started or data changed.")
    folder = Path(tempfile.mkdtemp(prefix=("sets" if sets else args.profile)+"-",dir=str(HERE))).resolve().relative_to(Path.cwd())
    if args.from_run:
        shutil.copyfile(run93_sets.NOMINAL, folder/"geometry.json")
        save(folder/"workflow.json",dict(profile="direct", tracks=args.tracks, sets=sets, tracking_mode="1",
                                         initial_geometry_sha256=sha(folder/"geometry.json")))
    else:
        prepare(folder,args.profile,args.coarse_from,frozen,args.tracks,seconds,sets)
    env = dict(os.environ, MILLEPEDE_PREFIX="/work/external/current")
    for key in ("TESTBENCH_CONTAINER","TESTBENCH_IMAGE","TESTBENCH_PLATFORM"):
        env.pop(key,None)
    print("Output:",folder.resolve(),flush=True)
    proc = sp.Popen(["bash","environment/run.sh","python3","-Bu","-m","validation.replay_mosaix_run93","--inside",str(folder)],
                    env=env, start_new_session=True)
    server=None
    run=None
    clean=False
    try:
        while proc.poll() is None:
            ready=list((folder/"runs").glob("run-93-*/builder/ready.json"))
            if server is None and len(ready)==1 and not args.no_monitor:
                run=ready[0].parents[1]
                server=monitor(folder,run)
            time.sleep(1)
        reference = args.compare_with or args.coarse_from
        if not proc.returncode and args.from_run:
            run93_sets.archive(folder, Path(sets["archive"]), sets)
            if not args.no_monitor and sys.platform=="darwin":
                sp.run(["open",str(folder/"alignment.html")],check=False)
            return
        if not proc.returncode:
            run = run or folder/"runs"/read(folder/"configured.json")["run_id"]
            if sets or args.no_monitor or server is None or server.poll() is not None:
                from visualization.mosaix.archive import export
                export(run, (folder/"monitor.html").resolve())
            if sets:
                run93_sets.archive(folder, run, sets)
                clean = not sets["debug"]
            if reference:
                from validation.run93_diagnostics import compare
                try:
                    comparison = compare(reference,run)
                    save(folder/"tracking-comparison.json",comparison)
                    print("Compared with",reference,"·",folder/"tracking-comparison.json",flush=True)
                except (ValueError,KeyError,OSError,IndexError,TypeError) as error:
                    if args.no_monitor:
                        raise
                    print("Tracking comparison failed:",error,file=sys.stderr,flush=True)
        if sets and not proc.returncode:
            print("Monitoring archive:", (folder/"monitor.html").resolve(), flush=True)
            if not args.no_monitor and sys.platform=="darwin":
                sp.run(["open",str(folder/"monitor.html")],check=False)
            return
        finish_replay(folder,run,server,proc.returncode)
    except KeyboardInterrupt:
        if proc.poll() is None:
            print("Requesting stop of this run. Waiting for the receiver to drain.",flush=True)
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=300)
        raise
    finally:
        if server is not None and server.poll() is None:
            server.terminate()
            server.wait(timeout=5)
        if clean:
            run93_sets.compact(folder, run)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",type=Path,default=Path.cwd())
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--profile",choices=PROFILES,default="standard")
    parser.add_argument("--tracks",type=int,default=DEFAULT_TRACKS,help="Accepted tracks per set (default 100)")
    parser.add_argument("--set-seconds",type=float,help="Optional maximum acquisition span per set, in seconds")
    parser.add_argument("--no-monitor",action="store_true",help="Complete non-interactively and archive the monitor")
    parser.add_argument("--freeze",action="store_true",help="Keep v0 and record Mille batches without feedback")
    parser.add_argument("--compare-with",type=Path,help="Run with the same event keys for track-level comparisons")
    parser.add_argument("--coarse-from",type=Path,help="Verified constant-v0 source run folder")
    parser.add_argument("--iterative",action="store_true")
    parser.add_argument("--compare-tracking", action="store_true",
                        help="Replay old and new tracking on identical set geometries and mixed TF controls")
    parser.add_argument("--from-run",type=Path,help="Existing capture under this checkout, read-only")
    parser.add_argument("--first-set",action="store_true")
    parser.add_argument("--jobs",type=int,default=2)
    parser.add_argument("--iterations",type=int,default=12)
    from calibration.alignment.set_runner import DEFAULT_SEARCH_CUT
    parser.add_argument("--search-cut",type=float,default=DEFAULT_SEARCH_CUT)
    parser.add_argument("--debug",action="store_true",help="Keep iterative scratch files for diagnosis")
    parser.add_argument("--inside",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    try:
        if args.inside is None:
            host(args)
        else:
            check(Path.cwd()==Path("/work") and Path("/.dockerenv").is_file(),"Use the pinned launcher")
            inside(args.inside)
    except KeyboardInterrupt:
        print("Interrupted.",file=sys.stderr)
        sys.exit(130)
    except (OSError,ValueError,KeyError,RuntimeError,sp.SubprocessError) as e:
        sys.exit(str(e))

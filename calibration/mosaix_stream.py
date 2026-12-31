"""Common MOSAIX build and stream lifecycle for replay and live runs."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess as sp
import sys
import time

from calibration import mosaix_run_control as rc
from calibration.alignment import set_outputs
from calibration.alignment.set_intervals import read

PYTHON = [sys.executable, "-Bu"]
CONTROL = PYTHON + ["-m", "calibration.mosaix_run_control"]


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_intervals(builder, expected, frames, skipped, active=range(6), *, counters=None, bounds=None):
    """Merge transmitted TFs and audited omissions into one ordered trigger chain."""
    # A nonconsecutive pair is valid only when the builder recorded that gap.
    # Keep just the omissions in memory, even for a long continuous run.
    omitted, excluded = {}, []
    counts = {"trigger_id_gap": 0, "unchanged_boundary": 0}
    kinds = (*counts, "skipped_reversed_stf")
    with (builder/"audit.jsonl").open() as stream:
        for line in stream:
            if not any(key in line for key in kinds):
                continue
            row = json.loads(line)
            kind = row.get("kind")
            if kind not in kinds:
                continue
            first, last = row["trigger_ids"]
            check(first not in omitted and (last > first+1 if kind == "trigger_id_gap" else last == first+1),
                  "Repeated or malformed omitted interval")
            omitted[first] = last
            if kind == "skipped_reversed_stf":
                check(row["reversed_layers"] and set(row["reversed_layers"]) <= set(active)
                      and row["dropped_layers"] == list(active), "Incomplete all-layer exclusion")
                excluded.append(first)
            else:
                counts[kind] += 1
    check(len(excluded) == skipped, "Excluded trigger count mismatch")
    if counters is not None:
        check(all(v == counters.get(k, 0) for k, v in counts.items()), "Omitted trigger counts differ")
    if expected is not None:
        check(frames + skipped == expected and not any(counts.values()), "Input trigger coverage mismatch")
        bounds = (1, expected+1)

    def advance(next_id):
        while next_id in omitted:
            next_id = omitted.pop(next_id)
        return next_id

    next_id = bounds[0] if bounds else None
    sent = 0
    with (builder/"subtf-windows.jsonl").open() as stream:
        for line in stream:
            record = json.loads(line)
            first, last = record["sync"]["trigger_ids"]
            if next_id is None:
                next_id = min(first, min(omitted, default=first))
            check(record["timeframe_id"] == sent and last == first+1 and first == advance(next_id),
                  "Missing, out-of-order or malformed transmitted interval")
            sent += 1
            next_id = last
    end = advance(min(omitted, default=None) if next_id is None else next_id)
    check(sent == frames and not omitted and (not bounds or end == bounds[1]), "Input trigger coverage mismatch")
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


def build_plugins(folder, search):
    print("Building C++ and running CTest...", flush=True)
    build_step(folder, ["cmake","-S","localDetEICrecon/experimental/telescope","-B","build/step1",
            "-DCMAKE_BUILD_TYPE=Release","-DBUILD_TESTING=ON","-UMOSAIX_RUN93_FULL_SEARCH","-DMOSAIX_FULL_SEARCH="+("ON" if search else "OFF")] +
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
          "Rebuild MosaixTracking with the MOSAIX derivative check")


def commands(folder, run, config, workflow, *, nominal=None, policy=None):
    """Use the same transport and set worker for normal runs and regression fixtures."""
    sets = workflow.get("sets")
    worker = set_outputs.command(sets, run, run, nominal=nominal, policy=policy) if sets else None
    if (config.get("wire_segment_tfs") and sets and not sets["debug"] and "archive" not in sets
            and not sets.get("compare_tracking") and not sets.get("first_set")):
        worker.append("--release-wire")
    if config.get("input_mode") == "direct-mxtf":
        return dict(builder_args=None, replay_args=None, worker_args=worker)
    planes = str(folder/"planes.json")
    periodic = workflow.get("sync_mode", "periodic-trigger") == "periodic-trigger"
    builder = PYTHON + [
        "-m", "mosaixReplayer.direct_mxcr_zmq", "--input-config", planes,
        "--output-dir", str(run/"builder"), "--sync-mode", workflow.get("sync_mode", "periodic-trigger"),
        "--mxtf-sender", "build/step1/streaming_zeromq/MosaixMxtfSender",
        "--mxtf-ready", str(run/"ready.json"), "--run-number", str(config["run_number"]),
        "--output-endpoint", config["endpoint"], "--idle-ms", "300000", "--timeout-ms", "5000"]
    if "wire_segment_tfs" not in config:
        builder.append("--profile-stream")  # legacy tools that consume the Builder journal
    if periodic:
        builder.append("--skip-reversed-stf" if workflow.get("skip_reversed_stf", True) else "--no-skip-reversed-stf")
    else:
        builder += ["--tf-width-us", str(workflow["tf_width_us"]),
                    "--reference-layer", str(config["monitoring"]["reference_layer"])]
    if sets and not sets["debug"]:
        builder.append("--compact-stream")
    replay = None
    if not workflow.get("live"):
        replay = PYTHON + [
            "-m", "mosaixReplayer.mxcr_filesink", "send", planes, "--chunk-size", "32768",
            "--hwm", "1", "--timeout-ms", "120000", "--end-marker",
            "--builder-summary", str(run/"builder/summary.json")]
        if periodic:
            replay.append("--trigger-synchronized")
    return dict(builder_args=builder, replay_args=replay, worker_args=worker)


def capture(folder, run, config, *, builder_args, replay_args, worker_args):
    """Start consumers before producers. A failure at any stage stops this run only."""
    out, rid = run.parent, run.name
    number = config["run_number"]
    size = config["alignment"]["accepted_tracks_per_batch"]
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
            if builder_args is None:
                check(config.get("input_mode") == "direct-mxtf" and not replay_args,
                      "Missing MXCR builder for this input")
                print("Ready for external MXTF", read(run/"ready.json"), flush=True)
            else:
                builder = start("builder", builder_args)
                wait_for(run/"builder/ready.json", builder)
                if replay_args:
                    start("replay", replay_args)
                else:
                    print("Ready for live MXCR input", read(run/"builder/ready.json"), flush=True)
            if worker_args:
                start("set-worker", worker_args)
            print(f"Run {number} · {size} accepted tracks per set · {len(config['active_layers'])} layers",
                  "· independent set iterations" if worker_args else "· acquisition", flush=True)
            tick = 0
            while any(p.poll() is None for _, p in processes):
                healthy()
                if time.monotonic() >= tick:
                    tick = time.monotonic()+30
                    if worker_args and (run/"set_alignment/progress.json").is_file():
                        progress = read(run/"set_alignment/progress.json")
                        print("Track sets:", [(x["set_id"], x["status"], len(x["history"]))
                                             for x in progress["sets"][-4:]], flush=True)
                    backlog = run/"set_alignment/backlog.json"
                    if worker_args and backlog.is_file():
                        q = read(backlog)
                        print(f"Alignment · {q['queued_sets']} queued · {q['active_sets']} active · "
                              f"{q['pending_tf']} TF pending · MXTF {q['buffered_bytes'] / 2**20:.1f} MiB "
                              f"held / {q['released_bytes'] / 2**20:.1f} MiB released", flush=True)
                    path = run/"online_alignment.json"
                    if path.is_file():
                        data = read(path)
                        print(time.strftime("%H:%M:%S"), "v", data["version"], data["state"],
                              data["reason"], "fits", data["batches"], "warnings", data["warnings"],
                              "decisions", data["decisions"], "updates", data["updates"], flush=True)
                time.sleep(1)
            healthy()
            report = read(run/"verification.json")
            if builder_args is None:
                # Direct streams have no sender-side logs. Cross-check the receiver
                # stop boundary, ACK audit and configured integration window instead.
                boundary = read(run/"boundary.json")
                ready = read(run/"ready.json")
                check(boundary["run_id"] == ready["run_id"] == rid and report["ack_identity_verified"]
                      and report["accepted_tf_complete"] and boundary["external_eos_received"],
                      "Incomplete direct MXTF capture")
                transport = dict(frames=boundary["accepted"], integration_window_ps=ready["integration_window_ps"],
                                 clean_input=report["external_stream_complete"])
            else:
                transport = read(run/"builder/summary.json")
            elapsed = time.monotonic() - started
            check(read(run/"state.json")["state"] == "completed" and report["passed"]
                  and report["alignment_verified"] and transport["clean_input"]
                  and transport["frames"] == report["timeframes"],
                  "Check verification.json and transport logs")
            return report, transport, elapsed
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


def monitor(folder, run, intervals=None):
    options = [arg for view, seconds in (intervals or {}).items() for arg in ("--refresh", f"{view}={seconds}")]
    with (folder/"web.log").open("xb") as log:
        server = sp.Popen(PYTHON+["visualization/mosaix/server.py","--snapshots",str(run/"snapshots"),
            "--alignment-run",str(run),"--window-log",str(run/"builder/subtf-windows.jsonl"),
            "--port","0",*options],stdout=log,stderr=sp.STDOUT)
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

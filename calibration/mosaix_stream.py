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


def check_intervals(builder, expected, frames, skipped, active=range(6)):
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
                  and row["dropped_layers"] == list(active), "Incomplete all-layer exclusion")
            excluded.add(first)
    check(len(received) == frames and len(excluded) == skipped and not received & excluded
          and (expected is None or received | excluded == set(range(1, expected+1))), "Input trigger coverage mismatch")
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
    planes = str(folder/"planes.json")
    periodic = workflow.get("sync_mode", "periodic-trigger") == "periodic-trigger"
    builder = PYTHON + [
        "-m", "mosaixReplayer.direct_mxcr_zmq", "--input-config", planes,
        "--output-dir", str(run/"builder"), "--sync-mode", workflow.get("sync_mode", "periodic-trigger"),
        "--mxtf-sender", "build/step1/streaming_zeromq/MosaixMxtfSender",
        "--mxtf-ready", str(run/"ready.json"), "--run-number", str(config["run_number"]),
        "--output-endpoint", config["endpoint"], "--idle-ms", "300000", "--timeout-ms", "5000",
        "--profile-stream"]
    if periodic:
        builder.append("--skip-reversed-stf" if workflow.get("skip_reversed_stf", True) else "--no-skip-reversed-stf")
    else:
        builder += ["--tf-width-us", str(workflow["tf_width_us"]),
                    "--reference-layer", str(config["monitoring"]["reference_layer"])]
    sets = workflow.get("sets")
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
    worker = set_outputs.command(sets, run, run, nominal=nominal, policy=policy) if sets else None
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

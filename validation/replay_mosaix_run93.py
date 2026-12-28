#!/usr/bin/env python3
"""Reprocess measured Run 93 with quality-gated, all-plane six-axis feedback.

Launch from the checkout that contains result/run000093 with the verified
baseline and local dependencies. The host uses the pinned Linux container.
Use --check for a host-only configuration and raw-input check.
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
SIZE = 50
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


def prepare(folder):
    from calibration import mosaix_run_control as rc
    ORIGINAL = source()
    BASE = ORIGINAL.parents[1]
    for name in ("geometry.json", "pixel_mask.json"):
        shutil.copyfile(ORIGINAL/name, folder/name)
    shutil.copyfile(BASE/"planes.json", folder/"planes.json")
    c = read(ORIGINAL/"manifest.json")["config"]
    c["geometry"]["config"] = str(folder/"geometry.json")
    c["pixel_mask_file"] = str(folder/"pixel_mask.json")
    c["output_directory"] = str(folder/"runs")
    c["alignment"].update(min_layers=5, require_endpoints=True, accepted_tracks_per_batch=SIZE,
                          fit_only=False, online=True, mode="xyzrxyz", fixed_layers=[])
    check(c["run_number"] == 93 and c["geometry"]["pose"] == "corrected" and
          c["endpoint"] == "tcp://127.0.0.1:5556" and c["monitoring"]["builder_acquisition"]
          and c["monitoring"]["snapshots"], "Unexpected run configuration")
    rc._validate(c)
    save(folder/"run.json", c)
    save(folder/"workflow.json", dict(source_run=ORIGINAL.name, tracks=SIZE,
                                      skip_reversed_stf=True, apply_geometry="quality_approved",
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


def inside(folder):
    ORIGINAL = source()
    from calibration import mosaix_run_control as rc
    from research_common import prefix
    from visualization.mosaix.event_monitor import event_monitor
    from visualization.mosaix.fit_monitor import run_data
    from mosaixReplayer.mxcr_filesink import load_sources
    import zmq  # Check the transport before starting the receiver.
    prefix()
    check([s["plane"] for s in load_sources(folder/"planes.json")] == ORDER, "Wrong wiring")
    print("Building C++ and running CTest...", flush=True)
    sp.run(["cmake","-S","localDetEICrecon/experimental/telescope","-B","build/step1",
            "-DCMAKE_BUILD_TYPE=Release","-DBUILD_TESTING=ON"] +
           ["-DTELESCOPE_BUILD_"+key+"=ON" for key in ("MOSAIX_SPLITTING","MOSAIX_MONITORING",
            "MILLE_PROBE","STREAMING_SERIALIZATION","ZMQ_EVENT_SOURCE","ZMQ_TRANSPORT")], check=True)
    sp.run(["cmake","--build","build/step1","-j2"], check=True)
    sp.run(["ctest","--test-dir","build/step1","--output-on-failure"], check=True)
    for lib in ("MosaixTracking.so", "MosaixMille.so"):
        check(b"require_endpoints" in (Path("build/step1")/lib).read_bytes(), "Old plugin: "+lib)
    sp.run(PYTHON + ["-m", "unittest", "validation.test_mosaix_gauge",
                      "validation.test_measured_quality", "validation.test_mosaix_measured_online"],
           env=dict(os.environ, MOSAIX_PEDE_TEST_OUTPUT=str((folder/"pede-preflight").resolve())),
           check=True)
    saved = rc.configure(folder/"run.json")
    config = saved["manifest"]["config"]
    out, rid = config["output_directory"], saved["run_id"]
    run = Path(out)/rid
    check(sha(run/"geometry.xml") == read(ORIGINAL/"manifest.json")["sha256"]["geometry.xml"],
          "Geometry differs from original run")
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

        control = start("control", CONTROL+["start",out,rid])
        try:
            wait_for(run/"ready.json", control)
            builder = start("builder", PYTHON+["-m","mosaixReplayer.direct_mxcr_zmq",
                "--input-config",str(folder/"planes.json"),"--output-dir",str(run/"builder"),
                "--sync-mode","periodic-trigger","--skip-reversed-stf","--mxtf-sender","build/step1/streaming_zeromq/MosaixMxtfSender",
                "--mxtf-ready",str(run/"ready.json"),"--run-number","93","--output-endpoint",config["endpoint"],
                "--idle-ms","300000","--timeout-ms","5000","--profile-stream"])
            wait_for(run/"builder/ready.json", builder)
            start("replay", PYTHON+["-m","mosaixReplayer.mxcr_filesink","send",str(folder/"planes.json"),
                "--trigger-synchronized","--chunk-size","32768","--hwm","1","--timeout-ms","120000","--end-marker"])
            print("Run 93 · 50 accepted tracks per fit · measured feedback · all six layers", flush=True)
            tick = 0
            while any(p.poll() is None for _, p in processes):
                healthy()
                if time.monotonic() >= tick:
                    tick = time.monotonic()+30
                    path = run/"online_alignment.json"
                    if path.is_file():
                        data = read(path)
                        print(time.strftime("%H:%M:%S"), "v", data["version"], data["state"],
                              data["reason"], "fits", data["batches"], flush=True)
                time.sleep(1)
            healthy()
            report = read(run/"verification.json")
            transport = read(run/"builder/summary.json")
            feedback = read(run/"online_alignment.json")
            check(read(run/"state.json")["state"]=="completed" and report["passed"]
                  and report["alignment_verified"] and transport["clean_input"]
                  and transport["frames"] == report["timeframes"]
                  and report["complete_batches"] == feedback["batches"]
                  and report["geometry_version"] == feedback["version"]
                  and report["selected"] == feedback["batches"]*SIZE + report["partial_tracks"],
                  "Check verification.json and transport logs")
            removed = check_intervals(run/"builder", 100000, transport["frames"],
                                      transport["skipped_reversed_stf"])
            events = event_monitor(run)
            fits = run_data(run)
            check(events and events["events"] and fits, "Missing Monitoring data")
            rows = [r for group in fits["versions"] for r in group["rows"] if r["count"] == SIZE]
            summary = dict(timeframes=report["timeframes"], resolved=report["tracks"],
                           selected=report["selected"], partial=report["partial_tracks"],
                           excluded_trigger_ids=removed, feedback=feedback,
                           geometry=report["geometry_version"], event_display=len(events["events"]),
                           versions=fits["versions"])
            save(folder/"summary.json",summary)
            print("Verified", {k:v for k,v in summary.items() if k!="versions"}, flush=True)
            check(rows and len(rows) == feedback["batches"] and
                  all(r["status"] in ("fitted","fitted_with_warnings") and
                      r.get("chi2_sum") is not None and len(r["estimates"]) == 36 for r in rows),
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


def host(args):
    os.chdir(args.repo.resolve())
    sys.path.insert(0,str(Path.cwd()))
    ORIGINAL = source()
    validate_inputs()
    if args.check:
        from calibration import mosaix_run_control as rc
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            c = prepare(path)
            saved = rc.configure(path/"run.json")
            run = Path(c["output_directory"])/saved["run_id"]
            rc._validate_frozen(run, saved)
            check(read(run/"alignment.json")["require_endpoints"] and
                  sha(run/"geometry.json")==read(ORIGINAL/"manifest.json")["sha256"]["geometry.json"],
                  "Frozen geometry or selection mismatch")
            if sha(run/"geometry.xml") != sha(ORIGINAL/"geometry.xml"):
                # Host libm can differ in the last bit. Enforce an exact XML hash again
                # in the pinned Linux environment before the receiver is launched.
                import math, re
                left=(run/"geometry.xml").read_text().split('"')
                right=(ORIGINAL/"geometry.xml").read_text().split('"')
                check(len(left)==len(right) and all(a==b or
                    (i%2 and re.fullmatch(r"[-+.eE0-9]+",a) and
                     math.isclose(float(a),float(b),rel_tol=1e-14,abs_tol=1e-30))
                    for i,(a,b) in enumerate(zip(left,right))), "Unexpected XML change")
                print("Host XML differs only by rounding. Docker requires an exact match.")
            print("Configuration check OK, no acquisition started.",c["alignment"])
        return
    check(sp.check_output(["docker","version","--format","{{.Server.Version}}"],text=True).strip(),
          "Docker daemon not available")
    folder = Path(tempfile.mkdtemp(prefix="online-",dir=str(HERE))).resolve().relative_to(Path.cwd())
    prepare(folder)
    env = dict(os.environ, MILLEPEDE_PREFIX="/work/external/current")
    for key in ("TESTBENCH_CONTAINER","TESTBENCH_IMAGE","TESTBENCH_PLATFORM"):
        env.pop(key,None)
    print("Output:",folder.resolve(),flush=True)
    proc = sp.Popen(["bash","environment/run.sh","python3","-Bu","-m","validation.replay_mosaix_run93","--inside",str(folder)],
                    env=env, start_new_session=True)
    server=None
    run=None
    try:
        while proc.poll() is None:
            ready=list((folder/"runs").glob("run-93-*/builder/ready.json"))
            if server is None and len(ready)==1:
                run=ready[0].parents[1]
                server=monitor(folder,run)
            time.sleep(1)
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


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",type=Path,default=Path.cwd())
    parser.add_argument("--check",action="store_true")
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

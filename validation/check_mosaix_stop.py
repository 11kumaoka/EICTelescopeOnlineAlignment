"""Real MXTF sender and EICrecon Stop scenarios. The harness owns only test inputs."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from unittest.mock import patch

from calibration import mosaix_run_control as rc
from validation.check_mosaix_run_control import cli, wait

# The test-only plugin is built from the real source with explicit barriers.
# Configure and Start both resolve its name; production has no test switch.
def instrumented_cli():
    target = sys.argv.pop(1)
    os.environ["MOSAIX_TEST_BARRIER"] = target
    resolve = rc._parameters

    def instrument(config, run):
        params = resolve(config, run)
        params["plugins"] = params["plugins"].replace("TelescopeStreaming", "MosaixStopTestSource")
        return params

    with patch.object(rc, "_parameters", instrument):
        rc.main()


def until(predicate, run, seconds=90):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline or (run / "termination.json").exists():
            raise RuntimeError(f"Unexpected termination or timeout: {run}")
        time.sleep(.02)


def scenario(output, case, number, workers, target, frames):
    def control(*args):
        if not target:
            return cli(*args)
        return json.loads(subprocess.check_output(
            [sys.executable, "-B", "-m", "validation.check_mosaix_stop", target, *args], timeout=60))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"tcp://127.0.0.1:{sock.getsockname()[1]}"
    c = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
    c.update(run_number=number, workers=workers, endpoint=endpoint, output_directory=str(output))
    c["alignment"]["accepted_tracks_per_batch"] = 5
    if case in ("measured", "measured1"):
        c["active_layers"] = [0, 1, 2, 4]
    path = output / f"{case}.json"
    rc._save(path, c)
    run = output / control("configure", path)["run_id"]
    control("start", output, run.name, "--detach")
    assert wait(run, "running")["identity_verified"]
    sender = None
    peer_log = output / f"{case}.acks"
    if frames:
        source = output / f"{case}.jsonl"
        with source.open("x") as f:
            for i, row in enumerate(frames):
                print(json.dumps(dict(row, timeframe_id=i)), file=f)
            if case == "race":
                print("EOS", len(frames), file=f)
        with source.open("rb") as data, (output / f"{case}.sender.log").open("xb") as log:
            sender = subprocess.Popen([rc.REPO / "build/step1/streaming_zeromq/MosaixMxtfSender",
                                       endpoint, "73", peer_log], stdin=data, stderr=log)
    try:
        if target:
            until((run / "barrier.ready").exists, run)
        if case == "full":
            # 10 slots. Keep Emit blocked while the sender offers an 11th TF.
            time.sleep(1)
        if case in ("measured", "measured1", "silent"):
            assert sender.wait(timeout=120) == 1  # stdin EOF, no wire EOS
        if case == "live":
            until((run / "mille/v0-batch-0.complete.json").exists, run)
            assert sender.poll() is None
        if case == "child":
            until((run / "mille/v0.stats.json").exists, run)
            stats = rc._read(run / "mille/v0.stats.json")
            assert not stats["eos"] and stats["batch_tracks"] > 0, stats
            rc._save(output / "child-at-stop.json", stats)
        extra = ["--drain-timeout", "0.15"] if case == "timeout" else []
        request = cli("stop", output, run.name, *extra)
        assert request["accepted"] and not request["duplicate"], request
        duplicate = cli("stop", output, run.name)
        assert duplicate["duplicate"] and duplicate["deadline_ns"] == request["deadline_ns"]
        if case == "timeout":
            until(lambda: rc._read(run / "state.json").get("phase") == "drain_timeout", run)
            assert not (run / "termination.json").exists()
    finally:
        if target:
            (run / "barrier.release").touch()
    if sender:
        code = sender.wait(timeout=120)
        assert code == (0 if case == "race" else 1), code
    final = wait(run, "failed" if case == "timeout" else "completed")
    boundary = rc._read(run / "boundary.json")
    report = rc._read(run / "verification.json")
    n = boundary["accepted"]
    assert final["termination_reason"] == "operator_stop" and final["exit_code"] == 0
    assert final["drain_timed_out"] == (case == "timeout")
    assert (run / "eos.json").exists() == report["external_eos_received"] == (case == "race")
    assert not report["external_stream_complete"] and not final["external_stream_complete"]
    assert report["passed"] == (case != "timeout") and report["accepted_tf_complete"]
    assert report["ack_identity_verified"] and report["tf_audit"]["completed"] == n
    assert report["podio_verified"] and report["monitoring_verified"] and report["alignment_verified"]
    if sender:
        assert [int(line.split()[0]) for line in peer_log.read_text().splitlines()] == list(range(n))
    if case == "full":
        assert n == boundary["capacity"] == boundary["queued_at_close"] and boundary["unaccepted_data"]
    elif case == "live":
        assert 0 < n < len(frames) and report["complete_batches"]
    elif case == "ack":
        assert n == 1
    else:
        assert n == len(frames), (n, len(frames))
    print(case, workers, n, final["state"], report["events"], report["tracks"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--simulation", type=Path, default=Path("result/e2e/small/built/frames.jsonl"))
    parser.add_argument("--measured", type=Path, default=Path("result/step1a/frames.jsonl"))
    parser.add_argument("--cases", nargs="+")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    sim = [json.loads(line) for line in args.simulation.read_text().splitlines() if not line.startswith("EOS")]
    measured = list(map(json.loads, args.measured.read_text().splitlines()))
    cases = [
        ("ack", 1, "before_ack:0", sim[:1]),
        ("full", 4, "before_pop:0", sim),
        ("child", 1, "child:4", sim[:5]),
        ("race", 4, "received_eos:0", sim),
        ("timeout", 1, "before_ack:0", sim[:1]),
        ("idle", 1, None, []),
        ("live", 4, None, sim * 400),
        ("measured", 4, None, measured),
        ("silent", 1, None, sim),
        ("measured1", 1, None, measured),
    ]
    for number, (case, workers, target, frames) in enumerate(cases, 301):
        if not args.cases or case in args.cases:
            print("starting", case, flush=True)
            scenario(output, case, number, workers, target, frames)


if __name__ == "__main__":
    if len(sys.argv) > 1 and ":" in sys.argv[1]:
        instrumented_cli()
    else:
        main()

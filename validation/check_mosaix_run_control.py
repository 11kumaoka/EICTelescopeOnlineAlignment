"""Docker integration driver. Only this test harness owns the external MXTF sender."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

from calibration.mosaix_run_control import REPO, _read


def cli(*args, reject=False):
    proc = subprocess.run([sys.executable, "-B", "-m", "calibration.mosaix_run_control", *args],
                          capture_output=True, text=True, timeout=90)
    if reject:
        assert proc.returncode != 0, proc.stdout
        return proc.stderr
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def wait(run, target):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        state = _read(run / "state.json")
        if state["state"] == target:
            return cli("status", run.parent, run.name)
        if state["state"] in ("failed", "completed"):
            raise AssertionError(state)
        time.sleep(.2)
    raise TimeoutError(run)


def prepare(root, number, workers, measured, endpoint):
    c = _read(REPO / "calibration/config/mosaix_run_example.json")
    c.update(output_directory=str(root), workers=workers, run_number=number, endpoint=endpoint)
    c["alignment"]["accepted_tracks_per_batch"] = 5
    if measured:
        c["active_layers"] = [0, 1, 2, 4]
    path = root / f"{number}.json"
    path.write_text(json.dumps(c))
    return root / cli("configure", path)["run_id"]


def exercise(root, number, workers, measured, frames):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"tcp://127.0.0.1:{sock.getsockname()[1]}"
    run = prepare(root, number, workers, measured, endpoint)
    assert cli("status", root, run.name)["state"] == "configured"
    assert cli("start", root, run.name, "--detach")["state"] == "starting"
    ready = wait(run, "running")
    assert ready["identity_verified"], ready
    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(lambda _: cli("status", root, run.name), range(2)))
    assert all(s["state"] == "running" and s["identity_verified"] for s in states)
    cli("start", root, run.name, reject=True)
    if number == 101:
        conflict = prepare(root, 999, workers, measured, endpoint)
        cli("start", root, conflict.name, "--detach")
        failure = wait(conflict, "failed")
        assert failure["exit_code"] and failure["reason"] == "startup_failed", failure
        assert not (conflict / "ready.json").exists()
        assert "Address already in use" in (conflict / "eicrecon.log").read_text()
        print("endpoint conflict", failure["exit_code"], flush=True)
    data = frames.read_bytes()
    if measured:
        data = data.rstrip() + f"\nEOS {len(data.splitlines())}\n".encode()
    peer_log = root / f"{number}.sender-acks"
    subprocess.run([REPO / "build/step1/streaming_zeromq/MosaixMxtfSender", endpoint, "73", peer_log],
                   input=data, check=True, timeout=120)
    final = wait(run, "completed")
    assert final["reason"] == "external_eos" and final["exit_code"] == 0
    assert _read(run / "termination.json")["reason"] == "external_eos"
    report = _read(run / "verification.json")
    assert report["passed"] and report["ack_identity_verified"]
    audit = report["tf_audit"]
    assert audit["receiver_ack_verified"] and not audit["sender_ack_verified"]
    assert audit["completed"] == audit["ack"] == report["timeframes"] == len(data.splitlines()) - 1
    assert audit["stream_id"] == 73
    # Independent evidence from MosaixMxtfSender after REQ received the matching ACK.
    assert [int(line.split()[0]) for line in peer_log.read_text().splitlines()] == list(range(audit["ack"]))
    if number in (201, 202):
        assert report["events"] == 0 and audit["zero_child_tfs"] == audit["completed"]
        assert (run / "reconstructed.root").stat().st_size > 0
    elif measured:
        assert report["events"] and any(json.loads(line)["children"] > 1
                                        for line in (run / "parents.jsonl").read_text().splitlines())
        assert report["tracks"] == report["selected"] == 0
    else:
        assert report["tracks"] and report["complete_batches"] and report["partial_tracks"]
    cli("start", root, run.name, reject=True)
    print(number, workers, report, flush=True)
    audits = sorted(map(json.loads, (run / "tracks.jsonl").read_text().splitlines()),
                    key=lambda row: (row["tfID"], row["eventID"]))
    audit.pop("finish_order_inversions")
    audit.pop("repeated_acks")
    return {k: v for k, v in report.items() if k != "run_id"}, audits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--simulation", type=Path, default=Path("result/e2e/small/built/frames.jsonl"))
    parser.add_argument("--measured", type=Path, default=Path("result/step1a/frames.jsonl"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    for measured, frames in enumerate((args.simulation, args.measured)):
        one, four = [exercise(output, 100 + 10 * measured + w, w, measured, frames) for w in (1, 4)]
        assert one[0] == four[0], (one[0], four[0])
        assert one[1] == four[1], "Worker-dependent track audit"
    for number, frames in ((201, []), (202, [[], [[0, 0, 10, 10, 1]]])):
        source = output / f"{number}.jsonl"
        with source.open("x") as f:
            for seq, hits in enumerate(frames):
                print(json.dumps(dict(timeframe_id=seq, hits=hits)), file=f)
            print("EOS", len(frames), file=f)
        exercise(output, number, 4, False, source)

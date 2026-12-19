"""Recheck real external EOS and operator-stop fixtures, mutating only private copies."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from calibration.mosaix_run_control import _digest, _read


def fingerprint(run):
    return {p: (_digest(p), p.stat().st_mtime_ns) for p in run.rglob("*") if p.is_file()}


def check(run, success=True):
    before = fingerprint(run)
    proc = subprocess.run([sys.executable, "-B", "-m", "calibration.mosaix_run_control",
                           "verify", run.parent, run.name], capture_output=True, text=True, timeout=180)
    assert before == fingerprint(run), run
    assert proc.returncode == (0 if success else 1), (proc.stdout, proc.stderr)
    report = json.loads(proc.stdout)
    assert report["passed"] is success and _read(Path(report["report_path"])) == report
    return report


def fixture(root, number):
    run, = root.glob(f"run-{number}-*")
    return run


def positive(external, stop):
    for number in (101, 111, 201, 202, 309, 304, 305):
        run = fixture(external if number < 300 else stop, number)
        r = check(run, number != 305)
        assert r["data_verified"] and r["files_verified"] and r["accepted_tf_complete"]
        assert r["process_succeeded"] and r["ack_identity_verified"] and r["sender_ack_verified"] is None
        assert r["external_stream_complete"] == (number < 300)
        assert r["external_eos_received"] == (number < 300 or number == 304)
        assert r["drain_timed_out"] == (number == 305)
        assert r["events"] == r["root_events"] and r["tracks"] == r["root_tracks"]
        if number == 101:
            assert r["complete_batches"] and r["partial_tracks"]
            second = check(run)
            assert second["report_path"] != r["report_path"] and _read(Path(r["report_path"])) == r
        elif number == 111:
            assert r["events"] and not r["tracks"]
        elif number in (201, 202):
            assert not r["events"] and bool(r["timeframes"]) == (number == 202)
        elif number == 305:
            assert r["original_state"] == "failed" and r["original_reason"] == "drain_timeout"
        print(number, r["original_reason"], r["events"], r["tracks"], flush=True)


def edit(path, mutate):
    data = _read(path)
    mutate(data)
    path.write_text(json.dumps(data))


def replace_row(path, change):
    lines = path.read_text().splitlines()
    lines[0] = change(lines)
    path.write_text("\n".join(lines) + "\n")


def negative(source):
    def change_config(run):
        path = run / "manifest.json"
        edit(path, lambda m: m["config"].update(workers=2))
        edit(run / "state.json", lambda s: s.update(manifest_sha256=_digest(path)))

    def wrong_track(lines):
        row = json.loads(lines[0])
        row["resolvedTracks"][0]["chi2"] += 1
        row["alignmentTracks"][0]["chi2"] += 1
        return json.dumps(row)

    for name, stage, damage in (
        ("config", "config", change_config),
        ("geometry", "config", lambda p: (p / "geometry.xml").write_text("broken")),
        ("termination", "config", lambda p: edit(p / "termination.json", lambda t: t.update(reason="operator_stop"))),
        ("audit", "ack_identity", lambda p: (p / "transport.log").write_text("bad audit")),
        ("tf", "accepted_tf", lambda p: replace_row(p / "parents.jsonl", lambda lines: lines[1])),
        ("child", "accepted_tf", lambda p: replace_row(p / "children.jsonl", lambda lines: lines[1])),
        ("event-id", "accepted_tf", lambda p: replace_row(p / "children.jsonl",
            lambda lines: json.dumps(dict(json.loads(lines[0]), physicsEventNumber=500)))),
        ("version", "accepted_tf", lambda p: replace_row(p / "parents.jsonl",
            lambda lines: json.dumps(dict(json.loads(lines[0]), alignmentVersion=1)))),
        ("root-missing", "podio", lambda p: (p / "reconstructed.root").unlink()),
        ("root-damaged", "podio", lambda p: (p / "reconstructed.root").write_bytes(b"broken")),
        ("resolved", "podio", lambda p: replace_row(p / "tracks.jsonl", wrong_track)),
        ("snapshot", "monitoring", lambda p: (p / "snapshots/latest.json").unlink()),
        ("mille", "alignment", lambda p: (p / "mille/v0-batch-0.mille.dat").unlink()),
        ("partial", "alignment", lambda p: edit(p / "mille/v0-batch-3.incomplete.json",
            lambda b: b.update(pede_eligible=True))),
        ("record", "alignment", lambda p: edit(p / "mille/v0-batch-0.complete.json",
            lambda b: b["events"][0].update(tf_id=20))),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            run = shutil.copytree(source, Path(tmp) / source.name)
            damage(run)
            report = check(run, False)
            key = "accepted_tf_complete" if stage == "accepted_tf" else stage + "_verified"
            assert not report[key] and not report["data_verified"], report
            if stage in ("podio", "monitoring", "alignment"):
                assert report["accepted_tf_complete"] and set(report["errors"]) == {stage}, report
            print(name, report.get("errors", report.get("error")), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("external", type=Path)
    parser.add_argument("stop", type=Path)
    parser.add_argument("--only", choices=["positive", "negative"])
    args = parser.parse_args()
    if args.only != "positive":
        negative(fixture(args.external, 101))
    if args.only != "negative":
        positive(args.external, args.stop)

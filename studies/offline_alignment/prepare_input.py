"""Export selected records when acquisition, calibration and final tracks were saved separately."""
import argparse
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration.alignment.set_intervals import read
from calibration.alignment.wire_segments import wire_directory
from research_common import digest


def copy(src, dest, files):
    for rel in files:
        source = src / rel
        target = dest / rel
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"Expected saved file: {source}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if digest(source) != digest(target):
            raise ValueError(f"Copy mismatch: {source}")


def prepare(root, run, final, capture):
    cfg = read(run/"manifest.json")["config"]
    copy(run, root/"run", ["manifest.json", "termination.json", "verification.json", "geometry.json",
                           "pixel_mask.json", "boundary.json", "parents.jsonl", "mille/events.jsonl"])
    if cfg.get("input_mode") != "direct-mxtf":
        copy(run, root/"run", ["builder/acquisition.jsonl"])
    directory = wire_directory(run, cfg)
    parts = directory/"wire"
    if parts.is_dir():
        if (parts/"released.json").exists() or not (parts/"000000000000.jsonl").is_file():
            raise ValueError("Missing complete receiver data. Use a retained --debug capture.")
        payloads = sorted(f.relative_to(directory) for f in parts.glob("*.jsonl"))
        files = ["wire/manifest.json", "wire/sealed.u64", *payloads]
    else:
        files = ["wire.jsonl"]
    copy(directory, root/"run"/directory.name, files)
    copy(run.parent.parent, root, ["policy.json"])
    copy(final, root/"final", ["set.json", "alignment.json", "tracks.jsonl",
                               "mille/events.jsonl", "mille/v0.bin", "mille/surfaces.json"])
    copy(capture, root/"capture", ["summary.json"])
    records = capture/"set_alignment"
    if not records.is_dir():
        rid = read(capture/"configured.json")["run_id"]
        if not rid.startswith("run-") or Path(rid).name != rid:
            raise ValueError("Invalid capture run ID")
        records = capture/"runs"/rid/"set_alignment"
    progress = read(records/"progress.json")
    if progress["state"] != "COMPLETED":
        raise ValueError("Incomplete calibration")
    copy(records, root/"capture/set_alignment", ["initial.json", "progress.json"] +
         [f"set-{s['set_id']:06d}/calibration.json" for s in progress["sets"]])
    (root/"origins.txt").write_text(f"run={run}\nfinal={final}\ncapture={capture}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "final", "capture", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    a = parser.parse_args()
    if a.output.exists() or a.output.is_symlink():
        parser.error("Use a new output directory")
    with tempfile.TemporaryDirectory(dir=a.output.parent) as tmp:
        root = Path(tmp)/"input"
        prepare(root, a.run.resolve(), a.final.resolve(), a.capture.resolve())
        if a.output.exists() or a.output.is_symlink():
            parser.error("Output appeared during preparation")
        root.rename(a.output)
    print(a.output.resolve())


if __name__ == "__main__":
    main()

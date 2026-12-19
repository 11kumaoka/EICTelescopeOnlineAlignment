"""Configure and inspect MOSAIX MXTF runs. No process lifecycle operations."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import uuid

from calibration.reconstruction.mosaix import PODIO_COLLECTIONS
from geometry.mosaix import Geometry, encode

REPO = Path(__file__).resolve().parents[1]
MAX_INT = 2**31 - 1
RUN_ID = re.compile(r"run-([1-9][0-9]{0,9})-[0-9a-f]{32}")
ARTIFACTS = {
    "log": "eicrecon.log", "podio": "reconstructed.root",
    "monitoring": "monitoring.root", "snapshots": "snapshots",
    "alignment": "mille", "children": "children.jsonl", "tracks": "tracks.jsonl",
    "ready": "ready.json", "progress": "progress.json", "eos": "eos.json",
    "termination": "termination.json", "verification": "verification.json",
}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _read(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Expected a regular file: {path}")
    value = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    json.dumps(value, allow_nan=False)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return value


def _fields(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys.split()):
        raise ValueError(f"Expected fields {keys}")


def _integer(value, low=1, high=MAX_INT):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Expected integer in [{low}, {high}], got {value!r}")


def _path(value):
    if type(value) is not str or not value.strip() or any(c in value for c in '\r\n\0,'):
        raise ValueError("Invalid path")
    return (REPO / value).resolve()


def _validate(c):
    _fields(c, "run_number geometry endpoint active_layers workers clustering unfolder "
            "tracking alignment monitoring output_directory")
    _integer(c["run_number"])
    _integer(c["workers"], 1, 256)
    _fields(c["geometry"], "config pose")
    _path(c["geometry"]["config"])
    if type(c["geometry"]["pose"]) is not str:
        raise ValueError("Invalid geometry pose")
    endpoint = c["endpoint"]
    match = isinstance(endpoint, str) and re.fullmatch(r"tcp://([0-9.]+|\*):([1-9][0-9]{0,4})", endpoint)
    if not match or int(match[2]) > 65535:
        raise ValueError("Expected tcp://IPv4:port or tcp://*:port")
    if match[1] != "*":
        addr = ipaddress.IPv4Address(match[1])
        if addr.is_multicast or addr.is_reserved:
            raise ValueError("Invalid bind address")
    layers = c["active_layers"]
    if type(layers) is not list or not 3 <= len(layers) <= 6:
        raise ValueError("Expected 3 to 6 active layers for tracking")
    for layer in layers:
        _integer(layer, 0, 5)
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate active layer")
    _fields(c["unfolder"], "min_track_hits search_window_range")
    _integer(c["unfolder"]["min_track_hits"], 3, len(layers))
    _integer(c["unfolder"]["search_window_range"], 0)
    _fields(c["tracking"], "chi2_cut_off")
    cut = c["tracking"]["chi2_cut_off"]
    if type(cut) not in (int, float) or not 0 < cut < math.inf:
        raise ValueError("Expected positive finite CKF cut")
    _fields(c["alignment"], "accepted_tracks_per_batch diagnostics")
    _integer(c["alignment"]["accepted_tracks_per_batch"])
    _fields(c["monitoring"], "reference_layer snapshots")
    ref = c["monitoring"]["reference_layer"]
    _integer(ref, 0, 5)
    if ref not in layers:
        raise ValueError("Inactive monitoring reference")
    for flag in (c["clustering"], c["alignment"]["diagnostics"], c["monitoring"]["snapshots"]):
        if type(flag) is not bool:
            raise ValueError("Expected boolean switch")
    root = _path(c["output_directory"])
    if any(RUN_ID.fullmatch(p.name) for p in (root, *root.parents)):
        raise ValueError("Cannot nest outputs inside a Run Directory")
    return root


def _parameters(c, run):
    # Values are resolved JANA parameters, never shell arguments.
    files = {key: str(run / name) for key, name in ARTIFACTS.items()}
    source = "telescope_zmq_source:"
    return {
        "plugins_to_ignore": "default",
        "plugins": "log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,"
                   "MosaixSplitting,MosaixChildAudit,MosaixTracking,MosaixMille,MosaixMonitoring,podio",
        "nthreads": c["workers"],
        "dd4hep:xml_files": str(run / "geometry.xml"),
        "acts:MaterialMap": "",
        source + "run_id": run.name,
        source + "run_number": c["run_number"],
        **{source + key + "_file": files[key] for key in ("ready", "progress", "eos")},
        "MosaixSplitting:MosaixHitReconstruction:enableClustering": int(c["clustering"]),
        "mosaix_split_timeframes": 1,
        **{"MosaixTimeframeSplitter:" + k: v for k, v in c["unfolder"].items()},
        "mosaix_seed_tracks": 1,
        "MosaixTracking:MosaixCKF:Chi2CutOff": c["tracking"]["chi2_cut_off"],
        "mosaix_child_audit:output": files["children"],
        "mosaix_tracking_audit:output": files["tracks"],
        # Initialize the existing alignment context without scheduling a physical shift.
        "MosaixSplitting:eventAlignment": 1,
        source + "alignment_volume": encode(4, 0, 0, 0),
        source + "alignment_first_sequence": str(2**64 - 1),
        source + "alignment_global_y_mm": 0,
        "MosaixMille:output": files["alignment"],
        "MosaixMille:versioned": 1,
        "MosaixMille:diagnostics": int(c["alignment"]["diagnostics"]),
        "MosaixMille:acceptedTracksPerBatch": c["alignment"]["accepted_tracks_per_batch"],
        "MosaixMonitoring:referenceLayer": c["monitoring"]["reference_layer"],
        "MosaixMonitoring:trackEnabled": 1,
        "MosaixMonitoring:snapshotEnabled": int(c["monitoring"]["snapshots"]),
        "MosaixMonitoring:snapshotDirectory": files["snapshots"],
        "MosaixMonitoring:output": files["monitoring"],
        "podio:output_file": files["podio"],
        "podio:output_collections": ",".join(PODIO_COLLECTIONS),
    }


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _environment():
    git = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                         capture_output=True, text=True)
    provider = REPO / "result/libalgorithms_tracking.so"
    return dict(commit=git.stdout.strip() or None, image=os.getenv("TESTBENCH_IMAGE"),
                python=platform.python_version(), platform=platform.platform(),
                eicrecon=shutil.which("eicrecon"), mille_prefix=os.getenv("MILLEPEDE_PREFIX"),
                provider_sha256=_digest(provider) if provider.is_file() else None,
                controller_sha256=_digest(Path(__file__)))


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _lock(root, exclusive):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _save(path, value):
    data = json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    _sync(path.parent)


def _inspect(run):
    match = RUN_ID.fullmatch(run.name)
    if not match or run.is_symlink() or not run.is_dir():
        raise ValueError("Invalid Run Directory")
    identity = dict(run_id=run.name, run_number=int(match[1]))
    state_file = run / "state.json"
    if not os.path.lexists(state_file):
        return dict(**identity, state="incomplete")
    state = _read(state_file)
    _fields(state, "run_id run_number state configured_at manifest_sha256")
    datetime.fromisoformat(state["configured_at"] if isinstance(state["configured_at"], str) else "")
    _integer(state["run_number"])
    if any(state.get(k) != v for k, v in identity.items()) or state.get("state") != "configured":
        raise ValueError("Invalid run state")
    manifest = run / "manifest.json"
    frozen = _read(manifest)
    if _digest(manifest) != state.get("manifest_sha256") or frozen.get("run_id") != run.name:
        raise ValueError("Run manifest mismatch")
    for name in ("geometry.json", "geometry.xml", "environment.json"):
        path = run / name
        if path.is_symlink() or not path.is_file() or _digest(path) != frozen["sha256"][name]:
            raise ValueError(f"Snapshot mismatch: {name}")
    return dict(**state, manifest=frozen)


def status(output_directory, run_id):
    root = _path(str(output_directory))
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid Run ID")
    with _lock(root, False):
        return _inspect(root / run_id)


def configure(config_file, *, reprocess_of=None):
    c = _read(Path(config_file))
    root = _validate(c)
    geometry = _read(_path(c["geometry"]["config"]))
    try:
        xml = Geometry(geometry, pose=c["geometry"]["pose"]).compact(acts_metadata=True)
    except (TypeError, KeyError, IndexError, ArithmeticError) as exc:
        raise ValueError("Invalid geometry") from exc
    environment = _environment()
    root.mkdir(parents=True, exist_ok=True)
    if not root.stat().st_mode & 0o222:
        raise PermissionError(root)
    number = c["run_number"]
    with _lock(root, True):
        previous = {p.name for p in root.glob(f"run-{number}-*")}
        if reprocess_of is None:
            if previous:
                raise FileExistsError(f"Run number {number} already reserved in {root}")
        elif reprocess_of not in previous or _inspect(root / reprocess_of)["state"] != "configured":
            raise ValueError("Expected an existing complete Configure for the same run number")
        run = root / f"run-{number}-{uuid.uuid4().hex}"
        run.mkdir(mode=0o700)
        _sync(root)
        _save(run / "geometry.json", geometry)
        with (run / "geometry.xml").open("xb") as stream:
            xml.write(stream, encoding="utf-8", xml_declaration=True)
            stream.flush()
            os.fsync(stream.fileno())
        _save(run / "environment.json", environment)
        manifest = dict(schema=1, run_id=run.name, config=c, reprocess_of=reprocess_of,
                        resource="mosaix-mxtf-ack:" + c["endpoint"],
                        expected_active_layer_mask=sum(1 << i for i in c["active_layers"]),
                        parameters=_parameters(c, run), artifacts=ARTIFACTS,
                        sha256={n: _digest(run / n) for n in
                                ("geometry.json", "geometry.xml", "environment.json")})
        _save(run / "manifest.json", manifest)
        # Commit marker written last. A crash leaves a visible, reserved incomplete run.
        _save(run / "state.json", dict(run_id=run.name, run_number=number, state="configured",
                                       configured_at=datetime.now(timezone.utc).isoformat(),
                                       manifest_sha256=_digest(run / "manifest.json")))
        return _inspect(run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("configure")
    create.add_argument("config")
    create.add_argument("--reprocess-of")
    show = commands.add_parser("status")
    show.add_argument("output_directory")
    show.add_argument("run_id")
    args = parser.parse_args()
    try:
        result = (configure(args.config, reprocess_of=args.reprocess_of)
                  if args.command == "configure" else status(args.output_directory, args.run_id))
    except (ValueError, OSError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

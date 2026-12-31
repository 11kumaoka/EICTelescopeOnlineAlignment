"""Configure, supervise and inspect MOSAIX MXTF EICrecon runs."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import socket
import sys
import tempfile
import time
import uuid

from calibration.reconstruction.mosaix import (PODIO_COLLECTIONS, alignment_selection,
                                              split_parameters, tracking_parameters)
from geometry.mosaix import Geometry, encode
from geometry.mosaix.cellid import MAX_LAYERS, MIN_LAYERS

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


def _pixel_mask(path):
    # Validate and freeze the very same bytes, including original formatting.
    if not path.is_file():
        raise ValueError(f"Expected a pixel mask file: {path}")
    content = path.read_bytes()
    pixels = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(pixels, list):
        raise ValueError("Expected a JSON array of MOSAIX mask pixels")
    for pixel in pixels:
        _fields(pixel, "layer tile column row")
        encode(**pixel)
    return content


def _validate(c, *, replay=False):
    _fields(c, "run_number geometry endpoint active_layers workers clustering unfolder "
            "tracking alignment monitoring output_directory" +
            (" input_mode" if "input_mode" in c else "") +
            (" wire_segment_tfs" if "wire_segment_tfs" in c else "") +
            (" integration_window_ps" if "integration_window_ps" in c else "") +
            (" max_raw_hits_per_tf" if "max_raw_hits_per_tf" in c else "") +
            (" pixel_mask_file" if "pixel_mask_file" in c else ""))
    if "pixel_mask_file" in c:
        _path(c["pixel_mask_file"])
    if "input_mode" in c:
        if (c["input_mode"] != "direct-mxtf" or not isinstance(c["monitoring"], dict)
                or c["monitoring"].get("builder_acquisition")):
            raise ValueError("Direct MXTF cannot provide Builder acquisition offsets")
    if "wire_segment_tfs" in c:
        _integer(c["wire_segment_tfs"], 0 if replay else 1)
    _integer(c.get("max_raw_hits_per_tf", 0), 0)
    # The source translates 32-bit window indices to 64-bit picoseconds.
    _integer(c.get("integration_window_ps", 50_000_000), 1, (2**64 - 1) // (2**32 - 1))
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
    if type(layers) is not list or not MIN_LAYERS <= len(layers) <= MAX_LAYERS:
        raise ValueError(f"Expected {MIN_LAYERS} to {MAX_LAYERS} active layers for tracking")
    for layer in layers:
        _integer(layer, 0, MAX_LAYERS - 1)
    if len(set(layers)) != len(layers):
        raise ValueError("Duplicate active layer")
    unfolder = c["unfolder"]
    optional = ("event_identification", "search_time_ns", "min_coincident_layers",
                "recovery_min_layers", "recovery_max_residual_z_mm",
                "max_residual", "preferred_seed_residual_mm", "max_initial_slope")
    _fields(unfolder, "min_track_hits search_window_range" +
            "".join(" " + key for key in optional if isinstance(unfolder, dict) and key in unfolder))
    if unfolder.get("event_identification", "time") not in ("time", "track"):
        raise ValueError("Unknown event identification mode")
    minimum = unfolder.get("min_coincident_layers", 5)
    _integer(minimum, 3, MAX_LAYERS)
    recovery_min = unfolder.get("recovery_min_layers", 4)
    _integer(recovery_min, 3, minimum)
    for key in ("search_time_ns", "recovery_max_residual_z_mm", "max_residual",
                "preferred_seed_residual_mm", "max_initial_slope"):
        value = unfolder.get(key, 1)
        if type(value) not in (int, float) or not 0 < value < math.inf:
            raise ValueError(f"Expected positive finite {key}")
    if "preferred_seed_residual_mm" in unfolder:
        if (unfolder.get("event_identification", "time") != "time" or
                unfolder["preferred_seed_residual_mm"] >= unfolder.get("max_residual", 1.)):
            raise ValueError("Preferred seed radius must be smaller than max_residual in time mode")
    _integer(c["unfolder"]["min_track_hits"], 3, len(layers))
    _integer(c["unfolder"]["search_window_range"], 0)
    tracking = c["tracking"]
    optional = ("layers", "recovery", "beam_q_over_p", "min_track_layers")
    _fields(tracking, "chi2_cut_off" +
            "".join(" " + key for key in optional if isinstance(tracking, dict) and key in tracking))
    if "layers" in tracking:
        selected = tracking["layers"]
        if (not isinstance(selected, list) or len(selected) < 4
                or any(type(i) is not int or i not in layers for i in selected)
                or len(set(selected)) != len(selected)
                or c["unfolder"]["min_track_hits"] > len(selected)):
            raise ValueError("Tracking requires at least four distinct readout layers and enough hits")
    # Time clustering runs after the tracking mask. Only the recovery threshold
    # must be reachable: a four-layer detector can still recover a five-layer cut.
    used = sorted(tracking.get("layers", layers))
    n_tracking = len(used)
    ends = [used[0], used[-1]]
    _integer(tracking.get("min_track_layers", 4), MIN_LAYERS, n_tracking)
    if unfolder.get("event_identification", "time") == "time" and recovery_min > n_tracking:
        raise ValueError(f"recovery_min_layers={recovery_min} exceeds {n_tracking} tracking layers in time mode")
    recovery = tracking.get("recovery", "0")
    if recovery not in ("0", "seeds", "backward", "1"):
        raise ValueError("Expected tracking recovery mode 0, seeds, backward or 1")
    beam = tracking.get("beam_q_over_p", -1.)
    if type(beam) not in (int, float) or not 0 < abs(beam) < math.inf:
        raise ValueError("Expected finite nonzero beam_q_over_p in 1/GeV")
    cut = tracking["chi2_cut_off"]
    if type(cut) not in (int, float) or not 0 < cut < math.inf:
        raise ValueError("Expected positive finite CKF cut")
    alignment = c["alignment"]
    optional = ("min_layers", "require_endpoints", "max_outliers", "fit_only", "online", "mode", "fixed_layers",
                "max_set_seconds")
    _fields(alignment, "accepted_tracks_per_batch diagnostics" +
            "".join(" " + key for key in optional if isinstance(alignment, dict) and key in alignment))
    if any(type(alignment.get(key, False)) is not bool for key in ("require_endpoints", "fit_only", "online")):
        raise ValueError("Expected boolean alignment switches")
    min_used = alignment.get("min_layers", n_tracking)
    _integer(min_used, MIN_LAYERS, n_tracking)
    if alignment.get("require_endpoints") and min_used == n_tracking:
        raise ValueError("Endpoint selection is only needed for partial tracks")
    _integer(alignment.get("max_outliers", 0), 0, 1)
    if alignment.get("max_outliers") and (not alignment.get("require_endpoints") or min_used == n_tracking):
        raise ValueError("max_outliers=1 requires both endpoints and room for a missing measurement")
    _integer(c["alignment"]["accepted_tracks_per_batch"])
    if "max_set_seconds" in alignment:
        # Retain historical manifest verification, but never start a timed capture.
        if not replay:
            raise ValueError("Remove max_set_seconds. Sets close on track count only.")
        from calibration.alignment.measured_online import set_windows
        if c.get("integration_window_ps", 50_000_000) != 50_000_000:
            raise ValueError("Legacy max_set_seconds requires a 50 µs integration window")
        set_windows(alignment["max_set_seconds"])
        if (c["workers"] != 1 or not isinstance(c["monitoring"], dict)
                or not c["monitoring"].get("builder_acquisition")
                or alignment.get("fit_only") or unfolder.get("event_identification", "time") != "time"):
            raise ValueError("Timed track sets require ordered single-worker time events, "
                             "builder acquisition offsets and no post-run fit_only")
    if alignment.get("online") or "fixed_layers" in alignment or "mode" in alignment:
        # The original mailbox updater is distinct from the per-set coordinator.
        if alignment.get("online") and (used != list(range(6)) or min_used < 5):
            raise ValueError("Legacy online mailbox requires six tracking layers and at least five measurements")
        if alignment.get("fit_only"):
            raise ValueError("Online alignment and post-run Fit only are mutually exclusive")
        if alignment.get("mode", "yz") not in ("yz", "yzrx", "xyzrxyz"):
            raise ValueError("Expected yz, yzrx or xyzrxyz")
        refs = alignment.get("fixed_layers", ends)
        if (not isinstance(refs, list) or len(refs) not in (0, 2)
                or any(type(i) is not int or i not in used for i in refs)
                or refs != sorted(set(refs))
                or (alignment.get("require_endpoints") and refs not in ([], ends))):
            raise ValueError("Choose no fixed layers or two ordered references compatible with selection")
        # Small samples can still be fitted. Independent validation retains
        # its own minimum number of distinct full-layer parent TFs.
    monitoring = c["monitoring"]
    optional = ("builder_acquisition", "snapshot_interval_seconds", "snapshot_timing",
                "compact_diagnostics", "full_snapshot_every", "example_events")
    _fields(monitoring, "reference_layer snapshots" +
            "".join(" " + key for key in optional if isinstance(monitoring, dict) and key in monitoring))
    examples = monitoring.get("example_events", [])
    if not isinstance(examples, list):
        raise ValueError("monitoring.example_events must be a list of [TF ID, event ID] pairs")
    for pair in examples:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("Expected [TF ID, event ID] in monitoring.example_events")
        for index in pair:
            _integer(index, 0, 2**64 - 1)
    if len(set(map(tuple, examples))) != len(examples):
        raise ValueError("Duplicate monitoring.example_events")
    if "full_snapshot_every" in monitoring:
        _integer(monitoring["full_snapshot_every"], 1, 32)
    for key in ("builder_acquisition", "snapshot_timing", "compact_diagnostics"):
        if key in monitoring and type(monitoring[key]) is not bool:
            raise ValueError(f"Expected boolean {key}")
    if "snapshot_interval_seconds" in monitoring:
        interval = monitoring["snapshot_interval_seconds"]
        if type(interval) not in (int, float) or not 0.001 <= interval <= 86400:
            raise ValueError("snapshot_interval_seconds must be in [0.001, 86400]")
    ref = monitoring["reference_layer"]
    _integer(ref, 0, MAX_LAYERS - 1)
    if ref not in layers:
        raise ValueError("Inactive monitoring reference")
    for flag in (c["clustering"], c["alignment"]["diagnostics"], c["monitoring"]["snapshots"]):
        if type(flag) is not bool:
            raise ValueError("Expected boolean switch")
    root = _path(c["output_directory"])
    if any(RUN_ID.fullmatch(p.name) for p in (root, *root.parents)):
        raise ValueError("Cannot nest outputs inside a Run Directory")
    return root


def _five_planes(c):
    return sorted(c["active_layers"]) == list(range(5))


def _parameters(c, run, layer_count=6, *, legacy_subset=False):
    # Values are resolved JANA parameters, never shell arguments.
    files = {key: str(run / name) for key, name in ARTIFACTS.items()}
    source = "telescope_zmq_source:"
    mask = None
    used = c["tracking"].get("layers", c["active_layers"])
    # Infer a partial readout at the parameter boundary. Keep the user's input
    # config unchanged for Web/CLI comparisons and old frozen capture replay.
    if (layer_count != 6 or "layers" in c["tracking"] or
            (not legacy_subset and len(used) != layer_count) or
            c["alignment"].get("min_layers", len(used)) < len(used)):
        mask = sum(1 << i for i in used)
    use_alignment = (mask is not None or _five_planes(c) or c["alignment"].get("online")
                     or {"mode", "fixed_layers"} & c["alignment"].keys())
    selection = split_parameters(c, layer_mask=mask, layer_count=layer_count,
                                 alignment_file=run / "alignment.json" if use_alignment else None,
                                 pixel_mask=run / "pixel_mask.json" if "pixel_mask_file" in c else None)
    if mask is None and _five_planes(c):
        # Older five-plane manifests only set the alignment mask.
        selection["MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask"] = 31
    if c["alignment"].get("online"):
        alignment_source = {source + "alignment_mailbox": str(run / "mailbox"),
                            source + "mosaix_measured": 1,
                            source + "mosaix_quality_policy": str(run / "measured_policy.json")}
    else:
        alignment_source = {source + "alignment_volume": encode(min(4, layer_count - 1), 0, 0, 0),
                            source + "alignment_first_sequence": str(2**64 - 1),
                            source + "alignment_global_y_mm": 0}
    if "integration_window_ps" in c:
        selection[source + "integration_window_ps"] = c["integration_window_ps"]
    if "wire_segment_tfs" in c:
        selection[source + "replay_directory"] = str(run/"received")
        selection[source + "wire_segment_tfs"] = c["wire_segment_tfs"]
    if c.get("input_mode") == "direct-mxtf":
        selection[source + "advertised_endpoint"] = "tcp://127.0.0.1:" + c["endpoint"].rsplit(":", 1)[1]
    # Reproduce parameters recorded in archived, time-limited runs for rechecks.
    if "max_set_seconds" in c["alignment"]:
        from calibration.alignment.measured_online import set_windows
        selection["MosaixMille:maxSetWindows"] = set_windows(c["alignment"]["max_set_seconds"])
        selection["MosaixMille:acquisitionLog"] = str(run / "builder/acquisition.jsonl")
    # MXTF carries relative windows. Only opt in when the same run's Builder
    # publishes the discarded acquisition origins before sending each TF.
    if c["monitoring"].get("builder_acquisition"):
        selection["MosaixMonitoring:acquisitionLog"] = str(run / "builder/acquisition.jsonl")
    if c["monitoring"].get("compact_diagnostics"):
        selection["mosaix_tracking_audit:diagnostics"] = "sidecar"
    if "full_snapshot_every" in c["monitoring"]:
        selection["MosaixMonitoring:fullSnapshotEvery"] = c["monitoring"]["full_snapshot_every"]
    if "snapshot_interval_seconds" in c["monitoring"]:
        selection["MosaixMonitoring:snapshotIntervalSeconds"] = c["monitoring"]["snapshot_interval_seconds"]
    if "snapshot_timing" in c["monitoring"]:
        selection["MosaixMonitoring:snapshotTiming"] = int(c["monitoring"]["snapshot_timing"])
    return {
        **selection,
        "plugins_to_ignore": "default",
        "plugins": "log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,"
                   "MosaixSplitting,MosaixChildAudit,MosaixTracking,MosaixMille,MosaixMonitoring,podio",
        "nthreads": c["workers"],
        "dd4hep:xml_files": str(run / "geometry.xml"),
        "acts:MaterialMap": "",
        source + "run_id": run.name,
        source + "run_number": c["run_number"],
        **{source + key + "_file": files[key] for key in ("ready", "progress", "eos")},
        **tracking_parameters(c["tracking"]["chi2_cut_off"]),
        "mosaix_child_audit:output": files["children"],
        "mosaix_tracking_audit:output": files["tracks"],
        **alignment_source,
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
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
    if state.get("state") == "configured":
        _fields(state, "run_id run_number state configured_at manifest_sha256")
    elif state.get("state") not in ("starting", "running", "verifying", "completed", "failed", "incomplete"):
        raise ValueError("Unknown run state")
    datetime.fromisoformat(state["configured_at"] if isinstance(state["configured_at"], str) else "")
    _integer(state["run_number"])
    if any(state.get(k) != v for k, v in identity.items()):
        raise ValueError("Invalid run state")
    manifest = run / "manifest.json"
    frozen = _read(manifest)
    if _digest(manifest) != state.get("manifest_sha256") or frozen.get("run_id") != run.name:
        raise ValueError("Run manifest mismatch")
    names = ["geometry.json", "geometry.xml", "environment.json"]
    if "pixel_mask_file" in frozen["config"]:
        names.append("pixel_mask.json")
    if "alignment.json" in frozen["sha256"]:
        names.append("alignment.json")
    if frozen["config"]["alignment"].get("online"):
        names.append("measured_policy.json")
    for name in names:
        path = run / name
        if path.is_symlink() or not path.is_file() or _digest(path) != frozen["sha256"][name]:
            raise ValueError(f"Snapshot mismatch: {name}")
    if state["state"] == "completed":
        termination = _read(run / "termination.json")
        report = _read(run / "verification.json")
        if (termination.get("run_id") != run.name or termination.get("exit_code") != 0
                or termination.get("reason") not in ("external_eos", "operator_stop")
                or report.get("run_id") != run.name
                or report.get("passed") is not True or state.get("exit_code") != 0):
            raise ValueError("Invalid completion evidence")
        if termination["reason"] == "operator_stop" or "drain_timed_out" in termination:
            if (state.get("drain_timed_out") is not False or termination["drain_timed_out"]
                    or report["termination_reason"] != termination["reason"]
                    or report["external_stream_complete"] != (termination["reason"] == "external_eos")
                    or not all(report.get(key) is True for key in (
                        "accepted_tf_complete", "ack_identity_verified", "podio_verified",
                        "monitoring_verified", "alignment_verified"))):
                raise ValueError("Inconsistent drain verification")
    return dict(**state, manifest=frozen)


def status(output_directory, run_id):
    root = _path(str(output_directory))
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid Run ID")
    with _lock(root, False):
        run = root / run_id
        result = _inspect(run)
        if result["state"] in ("starting", "running", "verifying"):
            try:
                with _lock(run, False):
                    # If the supervisor just finished, read its final publication.
                    result = _inspect(run)
                    if result["state"] in ("starting", "running", "verifying"):
                        result.update(state="incomplete", reason="supervisor_lost")
            except BlockingIOError:
                result = _inspect(run)
                _observe(result)
        return result


def configure(config_file, *, reprocess_of=None):
    c = _read(Path(config_file))
    root = _validate(c)
    mask = _pixel_mask(_path(c["pixel_mask_file"])) if "pixel_mask_file" in c else None
    geometry = _read(_path(c["geometry"]["config"]))
    try:
        xml = Geometry(geometry, pose=c["geometry"]["pose"]).compact(acts_metadata=True)
    except (TypeError, KeyError, IndexError, ArithmeticError) as exc:
        raise ValueError("Invalid geometry") from exc
    layer_count = len(geometry["layer_x_mm"])
    if max(c["active_layers"]) >= layer_count:
        raise ValueError("Active layers must belong to the configured geometry")
    if c["alignment"].get("online") and layer_count != 6:
        raise ValueError("Legacy online mailbox requires six physical layers")
    if c["unfolder"].get("min_coincident_layers", 4) > layer_count:
        raise ValueError("min_coincident_layers exceeds physical geometry size")
    if mask and any(pixel["layer"] >= layer_count for pixel in json.loads(mask)):
        raise ValueError("Pixel mask layer outside the configured geometry")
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
        elif reprocess_of not in previous or _inspect(root / reprocess_of)["state"] not in (
                "configured", "completed", "failed"):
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
                        parameters=_parameters(c, run, layer_count), artifacts=ARTIFACTS,
                        sha256={n: _digest(run / n) for n in
                                ("geometry.json", "geometry.xml", "environment.json")})
        if mask is not None:
            with (run / "pixel_mask.json").open("xb") as stream:
                stream.write(mask)
                stream.flush()
                os.fsync(stream.fileno())
            manifest["sha256"]["pixel_mask.json"] = hashlib.sha256(mask).hexdigest()
        if "daq_planes" in geometry:
            manifest["daq_planes"] = geometry["daq_planes"]
        if "MosaixSplitting:alignmentConfig" in manifest["parameters"]:
            alignment = run / "alignment.json"
            a = c["alignment"]
            used = sorted(c["tracking"].get("layers", c["active_layers"]))
            refs = a.get("fixed_layers", [used[0], used[-1]])
            model = dict(schema="mosaix-layer-rigid-v1", mode=a.get("mode", "yz"),
                         active_layers=used, fixed_layers=refs, target_layers=[i for i in used if i not in refs])
            if a.get("online"):
                from calibration.alignment.measured_online import policy_document
                policy_file = run / "measured_policy.json"
                _save(policy_file, policy_document(a))
                manifest["sha256"][policy_file.name] = _digest(policy_file)
            model.update(alignment_selection(a, layer_count=len(used)))
            _save(alignment, model)
            manifest["sha256"][alignment.name] = _digest(alignment)
        _save(run / "manifest.json", manifest)
        # Commit marker written last. A crash leaves a visible, reserved incomplete run.
        _save(run / "state.json", dict(run_id=run.name, run_number=number, state="configured",
                                       configured_at=datetime.now(timezone.utc).isoformat(),
                                       manifest_sha256=_digest(run / "manifest.json")))
        return _inspect(run)


IMAGE = "eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05"
PROVIDER = REPO / "result/libalgorithms_tracking.so"


def _namespace():
    return dict(host=socket.gethostname(), pid_namespace=os.readlink("/proc/self/ns/pid"),
                boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())


def _process(pid):
    proc = Path("/proc") / str(pid)
    stat = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    if stat[0] == "Z":
        raise ProcessLookupError(pid)
    return dict(pid=pid, start_ticks=int(stat[19]), executable=os.readlink(proc / "exe"),
                argv_sha256=_digest(proc / "cmdline"))


def _observe(state):
    if state["state"] not in ("starting", "running", "verifying"):
        return
    state["identity_verified"] = False
    if not Path("/proc/self/ns/pid").exists() or state["namespace"] != _namespace():
        state["observation"] = "different_namespace"
        return
    try:
        # Rosetta exposes a different /proc/self/exe to the process itself.
        owner = state["supervisor"]
        if _process(owner["pid"])["start_ticks"] != owner["start_ticks"]:
            raise ProcessLookupError("supervisor")
        if state["state"] == "running" and _process(state["receiver"]["pid"]) != state["receiver"]:
            raise ProcessLookupError("receiver")
        state["identity_verified"] = True
    except OSError:
        state["observation"] = "process_unavailable"
        if state["state"] == "running":
            state.update(state="incomplete", reason="receiver_not_confirmed")


def _validate_frozen(run, saved, *, replay=False):
    m = saved["manifest"]
    c = m["config"]
    declared = _validate(c, replay=replay) / run.name
    geometry = _read(run / "geometry.json")
    params = _parameters(c, declared, len(geometry["layer_x_mm"]),
                         legacy_subset=replay and "MosaixTimeframeSplitter:tracking_layer_mask" not in m["parameters"])
    if _five_planes(c) and "alignment.json" not in m["sha256"]:
        if not replay:
            raise ValueError("Configure a new five-plane run with frozen alignment settings")
        # Read-only verification of older runs used six-hit selection.
        params.pop("MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask")
        params.pop("MosaixSplitting:alignmentConfig")
    if replay and (run / "barrier.ready").is_file():
        # Archived integration-test runs use the instrumented source.
        params["plugins"] = params["plugins"].replace("TelescopeStreaming", "MosaixStopTestSource")
    if ((not replay and declared != run) or c["run_number"] != saved["run_number"]
            or m["schema"] != 1 or m["parameters"] != params
            or m["resource"] != "mosaix-mxtf-ack:" + c["endpoint"]
            or m["expected_active_layer_mask"] != sum(1 << i for i in c["active_layers"])
            or m["artifacts"] != ARTIFACTS):
        raise ValueError("Inconsistent frozen parameters")
    xml = io.BytesIO()
    if geometry.get("daq_planes") != m.get("daq_planes"):
        raise ValueError("Frozen DAQ mapping differs from geometry")
    Geometry(geometry, pose=c["geometry"]["pose"]).compact(
        acts_metadata=True).write(xml, encoding="utf-8", xml_declaration=True)
    if xml.getvalue() != (run / "geometry.xml").read_bytes():
        raise ValueError("Geometry XML differs from frozen model")


def _preflight(run, saved):
    if saved["state"] != "configured":
        raise ValueError("Only a configured run can start")
    _validate_frozen(run, saved)
    if {p.name for p in run.iterdir()} != {"manifest.json", "state.json", *saved["manifest"]["sha256"]}:
        raise FileExistsError("Run contains existing outputs or an earlier start attempt")
    if saved["manifest"]["config"]["alignment"].get("online"):
        from calibration.alignment.measured_online import policy_document
        from research_common import prefix
        prefix()
        if _read(run / "measured_policy.json") != policy_document(saved["manifest"]["config"]["alignment"]):
            raise ValueError("Unexpected measured quality policy")
    original = _read(run / "environment.json")
    if (os.getenv("TESTBENCH_IMAGE") != IMAGE or original["image"] != IMAGE
            or not Path("/.dockerenv").exists() or platform.machine() != "x86_64"):
        raise ValueError("Use the pinned EIC Docker environment for configure and start")
    if not PROVIDER.is_file() or original["provider_sha256"] != _digest(PROVIDER):
        raise ValueError("Missing or changed aligned geometry provider")


def _receipt(run, state, kind):
    receipt = _read(run / (kind + ".json"))
    endpoint = state["endpoint"].replace("tcp://*:", "tcp://0.0.0.0:")
    expected = dict(schema=f"telescope-zmq-source-{kind}-v1", protocol="ack-v3",
                    flatbuffer_identifier="MXTF", payload_encoding="mxtf-flatbuffers",
                    pid=state["receiver"]["pid"], run_id=run.name, bound_endpoint=endpoint)
    if kind == "ready":
        expected["run_number"] = state["run_number"]
        config = _read(run / "manifest.json")["config"]
        if "integration_window_ps" in config:
            expected["integration_window_ps"] = config["integration_window_ps"]
    else:
        _integer(receipt["eos_sequence"], 0, 2**64 - 1)
        expected["data_messages_emitted"] = receipt["eos_sequence"]
    if any(receipt.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Invalid {kind} receipt")
    return receipt


def _now():
    return datetime.now(timezone.utc).isoformat()


def stop(output_directory, run_id, *, drain_timeout=120.0):
    """Submit once. Only the supervisor updates state.json."""
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid Run ID")
    if type(drain_timeout) not in (int, float) or not 0 < drain_timeout <= 86400:
        raise ValueError("Drain timeout must be in (0, 86400] seconds")
    root = _path(str(output_directory))
    run = root / run_id
    if run.is_symlink():
        raise ValueError("Invalid Run Directory")
    with (run / "admission.lock").open("r+") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        request = run / "stop.json"
        if request.exists():
            return dict(_read(request), duplicate=True)
        state = status(root, run_id)
        if (run / "boundary.json").exists():
            return dict(run_id=run_id, accepted=False, reason="input_already_closed")
        if state["state"] != "running" or not state.get("identity_verified"):
            raise ValueError("Stop requires the running receiver in its own container")
        receipt = dict(run_id=run_id, pid=state["receiver"]["pid"], accepted=True,
                       requested_at=_now(), drain_timeout_seconds=drain_timeout,
                       deadline_ns=time.monotonic_ns() + int(drain_timeout * 1e9))
        _save(request, receipt)
        return dict(receipt, duplicate=False)


def _watch_drain(run, state, child):
    request = None
    while True:
        exited = child.poll() is not None
        if request is None and (run / "stop.json").exists():
            request = _read(run / "stop.json")
            state["stop_requested_at"] = request["requested_at"]
        if request:
            phase = "stop_requested"
            if (run / "boundary.json").exists():
                phase = "draining"
            drained = run / "drained.json"
            if drained.exists():
                end = _read(drained)["monotonic_ns"]
                phase = "finalizing"
            else:
                end = time.monotonic_ns()
            if end > request["deadline_ns"]:
                state["drain_timed_out"] = True
            if state.get("drain_timed_out"):
                phase = "drain_timeout"
            if phase != state.get("phase"):
                state["phase"] = phase
                _save(run / "state.json", state)
        if exited:
            return
        time.sleep(.025)


def _boundary(run, state):
    """Validate the local cutoff independently of the optional wire EOS."""
    boundary = _read(run / "boundary.json")
    pid = state["receiver"]["pid"]
    count = boundary["accepted"]
    _integer(count, 0, 2**64 - 1)
    if boundary["pid"] != pid or boundary["run_id"] != run.name:
        raise ValueError("Wrong input boundary identity")
    stopped = (run / "stop.json").exists()
    if stopped:
        request = _read(run / "stop.json")
        if request["run_id"] != run.name or request["pid"] != pid or request["accepted"] is not True:
            raise ValueError("Wrong stop request identity")
    expected = "operator_stop" if stopped else "external_eos"
    external = boundary["external_eos_received"]
    if (boundary["reason"] != expected or type(external) is not bool
            or external != (run / "eos.json").exists() or not (external or stopped)):
        raise ValueError("Inconsistent termination evidence")
    if external:
        eos = _receipt(run, state, "eos")
        if (count, boundary["stream_id"]) != (eos["eos_sequence"], eos["stream_id"]):
            raise ValueError("External EOS disagrees with admission boundary")
    for name, key in (("input_end", "emitted"), ("drained", "finished")):
        evidence = _read(run / (name + ".json"))
        if evidence["pid"] != pid or evidence[key] != count:
            raise ValueError(f"Invalid {name} count or owner")
    return boundary


def _fit_verified_batches(run, manifest, report, log):
    """Run the standalone MOSAIX solver on verified v0 data. Never publish geometry."""
    if (report.get("passed") is not True or report.get("alignment_verified") is not True
            or report.get("run_id") != run.name or report.get("geometry_version") != 0):
        raise ValueError("Fit only requires a verified v0 run")
    count = report["complete_batches"]
    size = manifest["config"]["alignment"]["accepted_tracks_per_batch"]
    _integer(count, 0)
    if not count:
        return dict(status="no_complete_batches", batches=0, applied=False)
    jobs = run / "jobs"
    # A second independent worker may own existing jobs. Never reuse its partial outputs.
    jobs.mkdir(exist_ok=False)
    cmd = [sys.executable, "-B", "-m", "calibration.alignment.versioned_pede",
           "--mosaix", "--once", "--build", str(REPO / "build/step1"),
           "--batches", str(run / "mille"), "--jobs", str(jobs), "--tracks", str(size)]
    proc = subprocess.run(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise ValueError(f"Pede worker exited with {proc.returncode}")
    warnings = failed = 0
    first_error = None
    for ordinal in range(count):
        stem = f"v0-batch-{ordinal}"
        receipt = run / "mille" / (stem + ".complete.json")
        batch = _read(receipt)
        job = jobs / stem
        if job.is_symlink():
            raise ValueError("Unexpected symlink in fit jobs")
        result = _read(job / "result.json")
        if (result.get("run_id") != run.name or result.get("parent_version") != 0
                or result.get("batch_sequence") != ordinal or result.get("accepted_tracks") != size
                or result.get("receipt_sha256") != _digest(receipt) or result.get("applied") is not False
                or any(result.get(k) != batch[k] for k in
                       ("fit_id", "run_number", "identity", "snapshot_sha256", "binary_sha256"))):
            raise ValueError(f"Wrong fit identity for {stem}")
        status = result["status"]
        if status == "failed":
            failed += 1
            if first_error is None:
                first_error = f"{stem}: {result.get('error', 'Pede fit failed')}"
        elif status in ("fitted", "fitted_with_warnings") and result.get("estimates"):
            if result.get("res_sha256") != _digest(job / "millepede.res"):
                raise ValueError(f"Changed Pede result for {stem}")
            warnings += int(status == "fitted_with_warnings")
        else:
            raise ValueError(f"No final fit for {stem}")
    status = "failed" if failed else ("fitted_with_warnings" if warnings else "fitted")
    summary = dict(status=status, batches=count, failed=failed, warnings=warnings, applied=False)
    if first_error:
        summary["error"] = first_error
    return summary


def _post_run_fit(run, state, manifest, report, log):
    # Data verification and numerical fit outcomes are independent.
    state.update(phase="fitting", alignment_fit=dict(status="running", applied=False,
                                                     batches=report["complete_batches"]))
    _save(run / "state.json", state)
    try:
        state["alignment_fit"] = _fit_verified_batches(run, manifest, report, log)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        state["alignment_fit"].update(status="failed", error=str(exc))


def _supervise(run, state, manifest, log):
    from calibration.reconstruction.operations import environment

    code = None
    reason = "launch_failed"
    boundary = None
    detail = None
    try:
        state.update(supervisor=_process(os.getpid()), namespace=_namespace())
        _save(run / "state.json", state)
        (run / "admission.lock").touch(exist_ok=False)
        runtime = _environment()
        # Runtime instrumentation is independent of the frozen physics settings.
        runtime["audit_parameters"] = {
            "telescope_zmq_source:mxtf_control": str(run),
            "telescope_zmq_source:mxtf_audit": str(run / "transport.log"),
            "MosaixTimeframeSplitter:parent_audit": str(run / "parents.jsonl"),
            "MosaixMonitoring:audit": str(run / "monitored.txt"),
        }
        _save(run / "runtime.json", runtime)
        env = environment(REPO / "build/step1")
        env["LD_PRELOAD"] = str(PROVIDER)
        # Never inherit the direction/seed scan from a preceding run.
        env["MOSAIX_RECOVERY_TRACKING"] = manifest["config"]["tracking"].get("recovery", "0")
        env.pop("MOSAIX_SHORT_SEEDS", None)
        env.pop("MOSAIX_TILE_RETRY", None)
        if not runtime["eicrecon"] or runtime["eicrecon"] != _read(run / "environment.json")["eicrecon"]:
            raise ValueError("EICrecon executable missing or changed")
        parameters = manifest["parameters"] | runtime["audit_parameters"]
        cmd = [runtime["eicrecon"], *(f"-P{k}={v}" for k, v in parameters.items()),
               manifest["resource"]]
        with subprocess.Popen(cmd, env=env, cwd=run, stdin=subprocess.DEVNULL,
                              stdout=log, stderr=subprocess.STDOUT) as child:
            try:
                state["receiver"] = _process(child.pid)
                _save(run / "state.json", state)
                while child.poll() is None:
                    if (run / "ready.json").exists():
                        try:
                            _receipt(run, state, "ready")
                        except (ValueError, OSError, KeyError) as exc:
                            state.update(state="failed", reason="invalid_ready", error=str(exc))
                            _save(run / "state.json", state)
                            reason = "invalid_ready"
                            raise
                        receiver = _process(child.pid)
                        if receiver["start_ticks"] != state["receiver"]["start_ticks"]:
                            raise ProcessLookupError(child.pid)
                        state.update(state="running", receiver=receiver, ready_at=_now())
                        _save(run / "state.json", state)
                        if manifest["config"]["alignment"].get("online"):
                            from calibration.alignment.measured_online import supervise
                            with supervise(run, manifest, log) as worker:
                                _watch_drain(run, state, child)
                            state["alignment_fit"] = worker.summary()
                        else:
                            _watch_drain(run, state, child)
                        break
                    time.sleep(.05)
            finally:
                code = child.wait()
        if code:
            reason = "eicrecon_failed" if "ready_at" in state else "startup_failed"
            raise ValueError(f"EICrecon exit {code}")
        reason = "invalid_ready"
        _receipt(run, state, "ready")
        reason = "invalid_stop_boundary" if (run / "stop.json").exists() else "missing_or_invalid_eos"
        boundary = _boundary(run, state)
        reason = boundary["reason"]
    except Exception as exc:
        detail = str(exc)
    termination = dict(run_id=run.name, exit_code=code, reason=reason, ended_at=_now(), error=detail,
                       operator_stop_requested=(run / "stop.json").exists(),
                       external_eos_received=(run / "eos.json").exists(),
                       drain_timed_out=state.get("drain_timed_out", False))
    _save(run / "termination.json", termination)
    state.update(exit_code=code, reason=reason, ended_at=termination["ended_at"])
    state.update(termination_reason=reason, external_eos_received=termination["external_eos_received"],
                 operator_stop_requested=termination["operator_stop_requested"],
                 drain_timed_out=termination["drain_timed_out"], external_stream_complete=False)
    if boundary is not None:
        state.update(state="verifying", phase="verifying")
        _save(run / "state.json", state)
        # Keep native ROOT failures isolated from the state writer.
        try:
            report = _run_verifier(run, automatic=True, log=log)
            _save(run / "verification.json", report)
            if report.get("run_id") != run.name:
                raise ValueError("Wrong verification identity")
            if state["drain_timed_out"]:
                state["error"] = "Drain exceeded its deadline; see verification.json for late output checks"
            elif report.get("passed") is not True:
                raise ValueError("Output verification failed")
            else:
                if manifest["config"]["alignment"].get("fit_only"):
                    _post_run_fit(run, state, manifest, report, log)
                state.update(state="completed", phase="verified",
                             external_stream_complete=report["external_stream_complete"])
        except Exception as exc:
            state.update(state="failed", reason="verification_failed", error=str(exc))
    else:
        state.update(state="failed", error=detail)
    if state["drain_timed_out"]:
        state.update(state="failed", reason="drain_timeout", phase="drain_timeout")
    _save(run / "state.json", state)
    return state


def start(output_directory, run_id, *, detach=False):
    root = _path(str(output_directory))
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid Run ID")
    if detach and os.getpid() == 1:
        raise ValueError("--detach needs a persistent container. Use foreground start as PID 1")
    run = root / run_id
    with _lock(run, True):
        with _lock(root, True):
            state = _inspect(run)
            _preflight(run, state)
            manifest = state.pop("manifest")
            state.update(state="starting", started_at=_now(), endpoint=manifest["config"]["endpoint"],
                         namespace=_namespace(), supervisor=_process(os.getpid()))
            log = (run / "eicrecon.log").open("xb")
            _save(run / "state.json", state)
        with log:
            if detach:
                if os.fork():
                    # The child publishes its own process identity after setsid.
                    return {k: v for k, v in state.items() if k != "supervisor"}
                os.setsid()
                with open(os.devnull, "rb") as null:
                    os.dup2(null.fileno(), 0)
                for fd in (1, 2):
                    os.dup2(log.fileno(), fd)
                try:
                    _supervise(run, state, manifest, log)
                finally:
                    os._exit(0)
            return _supervise(run, state, manifest, log)


def _run_verifier(run, *, automatic=False, log=subprocess.DEVNULL):
    # Keep native ROOT failures and diagnostics away from the CLI JSON stream.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.run([sys.executable, "-B", "-m", "calibration.mosaix_run_verify",
                               str(run), str(output.fileno()), "auto" if automatic else "recheck"],
                              cwd=REPO, pass_fds=(output.fileno(),), stdout=log, stderr=subprocess.STDOUT)
        if proc.returncode:
            return dict(run_id=run.name, passed=False, data_verified=False,
                        error=f"Verifier process exited with {proc.returncode}")
        output.seek(0)
        return json.load(output)


def verify(output_directory, run_id):
    """Recheck a closed run without writing anywhere in its directory."""
    root = _path(str(output_directory))
    run = root / run_id
    if not RUN_ID.fullmatch(run_id) or run.is_symlink() or not run.is_dir():
        raise ValueError("Invalid Run Directory")
    with _lock(run, False):
        state = _read(run / "state.json")
        if state["state"] not in ("completed", "failed"):
            raise ValueError("Verify requires a terminal state")
        report = _run_verifier(run)
        history = root / "rechecks"
        history.mkdir(exist_ok=True)
        if history.is_symlink():
            raise ValueError("Unsafe recheck directory")
        path = history / (run_id + "-" + uuid.uuid4().hex + ".json")
        report.update(original_state=state["state"], original_reason=state.get("reason"),
                      verified_at=_now(), report_path=str(path))
        _save(path, report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("configure")
    create.add_argument("config")
    create.add_argument("--reprocess-of")
    show = commands.add_parser("status")
    launch = commands.add_parser("start")
    launch.add_argument("--detach", action="store_true", help="Only in a persistent container")
    halt = commands.add_parser("stop")
    halt.add_argument("--drain-timeout", type=float, default=120.0)
    for command in (show, launch, halt, commands.add_parser("verify")):
        command.add_argument("output_directory")
        command.add_argument("run_id")
    args = parser.parse_args()
    try:
        if args.command == "configure":
            result = configure(args.config, reprocess_of=args.reprocess_of)
        elif args.command == "verify":
            result = verify(args.output_directory, args.run_id)
        elif args.command == "stop":
            result = stop(args.output_directory, args.run_id, drain_timeout=args.drain_timeout)
        elif args.command == "status":
            result = status(args.output_directory, args.run_id)
        else:
            result = start(args.output_directory, args.run_id, detach=args.detach)
    except (ValueError, OSError, OverflowError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    if ((args.command == "start" and (result["state"] == "failed"
                                    or result.get("alignment_fit", {}).get("status") == "failed"))
            or (args.command == "verify" and not result["passed"])):
        sys.exit(1)


if __name__ == "__main__":
    main()

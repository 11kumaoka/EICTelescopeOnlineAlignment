"""Receiver-first Telescope Run Control (Phase 1).

This module owns only the processes downstream of an external ZeroMQ Sender.
It deliberately does not simulate data, generate misalignment, control the
Sender, or activate a Geometry candidate.  One Phase-1 run uses one immutable
Geometry, one acknowledged input stream, and one exact Alignment Batch.
"""

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import traceback

from calibration.controller import (
    atomic_json,
    build_identity,
    check_identity,
    identity,
    recover_guard,
    seal,
    selected_mode,
    source_identity,
    verify as verify_tree,
)
from calibration.queue_manager import exclusive
from calibration.reconstruction.operations import (
    DATA_REUSE_POLICY,
    GEOMETRY_TRANSITION_POLICY,
    MILLE_COLLECTOR_READY_SCHEMA,
    MILLE_COLLECTOR_TIMEOUT_MS,
    PEDE_EXECUTION_CONDITION,
    _batch_events,
    _selected_batch,
    _validate_collector_batch,
    channel_digest,
    environment,
)
from research_common import REPO, digest, write_json


CONFIG_SCHEMA = "telescope-receiver-run-v1"
MANIFEST_SCHEMA = "telescope-receiver-run-manifest-v1"
SOURCE_READY_SCHEMA = "telescope-zmq-source-ready-v1"
SOURCE_EOS_SCHEMA = "telescope-zmq-source-eos-v1"
PUBLIC_READY_SCHEMA = "telescope-run-receiver-ready-v1"
VERIFYING_SCHEMA = "telescope-run-verifying-v1"
FINAL_SCHEMA = "telescope-run-result-v1"
PROTOCOL = "ack-v3"
PAYLOAD_ENCODING = "telescope-flatbuffers"
TIMEFRAME_WIRE_SCHEMA_VERSION = 1
PAYLOAD_COMPATIBILITY_FIELDS = (
    "payload_encoding",
    "timeframe_wire_schema_version",
    "event_header_podio_schema_version",
    "raw_tracker_hit_podio_schema_version",
)


def _sha256(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and value == value.lower()
        and all(character in "0123456789abcdef" for character in value)
    )


def _integer(value, name, minimum=1, maximum=None):
    if type(value) is not int or value < minimum or (
        maximum is not None and value > maximum
    ):
        raise ValueError(f"{name} が許容範囲外です")
    return value


def _number(value, name, *, positive=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or (positive and value <= 0)
    ):
        raise ValueError(f"{name} には有限の正値が必要です")
    return value


def _section(value, name, allowed):
    selected = value.get(name)
    if not isinstance(selected, dict) or set(selected) - set(allowed):
        raise ValueError(f"未対応または不正な設定sectionです: {name}")
    return selected


def validate_configuration(value):
    """Validate the complete public contract and reject unknown fields."""
    value = copy.deepcopy(value)
    allowed = {
        "schema",
        "run_id",
        "build",
        "receiver",
        "reconstruction",
        "mille",
        "post_eos",
    }
    if (
        not isinstance(value, dict)
        or set(value) - allowed
        or value.get("schema") != CONFIG_SCHEMA
    ):
        raise ValueError(f"{CONFIG_SCHEMA} の文書化済みkeyだけを指定してください")
    run_id = value.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", run_id):
        raise ValueError("run_id は64文字以内の安全な識別子にしてください")
    if not isinstance(value.get("build"), str) or not value["build"]:
        raise ValueError("build directoryが必要です")

    receiver = _section(
        value,
        "receiver",
        {
            "protocol",
            "bind_endpoint",
            "advertised_endpoint",
            "poll_timeout_ms",
            "startup_timeout_ms",
            "finalization_timeout_ms",
            "max_payload_bytes",
            "high_water_mark",
        },
    )
    receiver.setdefault("protocol", PROTOCOL)
    receiver.setdefault("poll_timeout_ms", 250)
    receiver.setdefault("startup_timeout_ms", 30000)
    receiver.setdefault("finalization_timeout_ms", 60000)
    receiver.setdefault("max_payload_bytes", 64 * 1024 * 1024)
    receiver.setdefault("high_water_mark", 10)
    if receiver["protocol"] != PROTOCOL:
        raise ValueError("Phase 1はack-v3だけを許可します")
    for name in ("bind_endpoint", "advertised_endpoint"):
        endpoint = receiver.get(name)
        if not isinstance(endpoint, str) or not endpoint:
            raise ValueError(f"receiver.{name} が必要です")
    bind = receiver["bind_endpoint"]
    advertised = receiver["advertised_endpoint"]
    if bind.startswith("tcp://"):
        match = re.fullmatch(r"tcp://(?:0\.0\.0\.0|127\.0\.0\.1):([0-9]{1,5})", bind)
        if not match or not 1 <= int(match.group(1)) <= 65535:
            raise ValueError("TCP bindは固定portの0.0.0.0または127.0.0.1に限定します")
        if not re.fullmatch(r"tcp://[^/:\s]+:[0-9]{1,5}", advertised):
            raise ValueError("TCP advertised_endpointには接続可能なhost名と固定portが必要です")
        if int(advertised.rsplit(":", 1)[1]) != int(match.group(1)):
            raise ValueError("bindとadvertised endpointのTCP portが異なります")
    elif bind.startswith("ipc://"):
        if not advertised.startswith("ipc://"):
            raise ValueError("IPC bindにはIPC advertised endpointが必要です")
    else:
        raise ValueError("receiver endpointはtcp://またはipc://に限定します")
    for name in ("poll_timeout_ms", "startup_timeout_ms", "finalization_timeout_ms"):
        _integer(receiver[name], "receiver." + name, maximum=24 * 60 * 60 * 1000)
    _integer(receiver["max_payload_bytes"], "receiver.max_payload_bytes", maximum=2**31 - 1)
    _integer(receiver["high_water_mark"], "receiver.high_water_mark", maximum=100000)

    reconstruction = _section(
        value,
        "reconstruction",
        {"geometry", "alignment_config", "threads", "chi2_cut", "expected_run_number"},
    )
    for name in ("geometry", "alignment_config"):
        if not isinstance(reconstruction.get(name), str) or not reconstruction[name]:
            raise ValueError(f"reconstruction.{name} が必要です")
    reconstruction.setdefault("threads", 1)
    reconstruction.setdefault("chi2_cut", 1000.0)
    if reconstruction["threads"] != 1:
        raise ValueError("Phase 1は科学的順序を固定するためthreads=1に限定します")
    _number(reconstruction["chi2_cut"], "reconstruction.chi2_cut", positive=True)
    if "expected_run_number" in reconstruction:
        _integer(reconstruction["expected_run_number"], "expected_run_number", minimum=0)

    mille = _section(
        value,
        "mille",
        {"accepted_tracks_per_batch", "expected_batches", "expected_data_id", "data_reuse_policy"},
    )
    _integer(mille.get("accepted_tracks_per_batch"), "mille.accepted_tracks_per_batch")
    mille.setdefault("expected_batches", 1)
    if mille["expected_batches"] != 1:
        raise ValueError("Phase 1 Run Controlは1 stream = 1 exact Batchに限定します")
    if not _sha256(mille.get("expected_data_id")):
        raise ValueError("mille.expected_data_idにはcanonical lowercase SHA-256が必要です")
    mille.setdefault("data_reuse_policy", DATA_REUSE_POLICY)
    if mille["data_reuse_policy"] != DATA_REUSE_POLICY:
        raise ValueError("既存Pede gateと同じ明示的data reuse policyが必要です")

    post = _section(value, "post_eos", {"action", "correction_index", "maximum_corrections"})
    post.setdefault("action", "verify_only")
    post.setdefault("correction_index", 0)
    post.setdefault("maximum_corrections", 1)
    if post["action"] not in ("verify_only", "pede_candidate"):
        raise ValueError("post_eos.actionはverify_onlyまたはpede_candidateです")
    if post["correction_index"] != 0 or post["maximum_corrections"] != 1:
        raise ValueError("Phase 1は初回fitと未適用candidate 1件だけを許可します")
    return value


def _input_path(value, config_path):
    path = Path(value)
    if not path.is_absolute():
        repository_path = (REPO / path).resolve()
        config_relative = (config_path.parent / path).resolve()
        path = repository_path if repository_path.exists() else config_relative
    return path.resolve()


def _run_path(path):
    path = Path(path).resolve()
    result_root = (REPO / "result").resolve()
    if (
        path == result_root
        or not path.is_relative_to(result_root)
        or any(character.isspace() for character in str(path))
    ):
        raise ValueError("run directoryはresult/直下の空白を含まない子directoryにしてください")
    return path


def _streaming_build_identity(build):
    record = build_identity(build, mille_transport="zeromq")
    streaming = build / "TelescopeStreaming.so"
    if not streaming.is_file():
        raise FileNotFoundError(streaming)
    record["files"][str(streaming)] = digest(streaming)
    return record


def configure(run, config_path):
    """Freeze all Receiver-first inputs without starting any process."""
    run = _run_path(run)
    config_path = Path(config_path).resolve()
    value = validate_configuration(json.loads(config_path.read_text()))
    build = _input_path(value["build"], config_path)
    geometry = _input_path(value["reconstruction"]["geometry"], config_path)
    alignment = _input_path(value["reconstruction"]["alignment_config"], config_path)
    for path in (geometry, alignment):
        if not path.is_file():
            raise FileNotFoundError(path)
    if not build.is_dir():
        raise FileNotFoundError(build)
    mode, _ = selected_mode(alignment)
    build_record = _streaming_build_identity(build)
    sources = source_identity()
    if run.exists():
        raise FileExistsError("未使用のrun directoryを指定してください")
    run.mkdir(parents=True)
    inputs = run / "input"
    inputs.mkdir()
    control = run / "control"
    control.mkdir()
    jobs = run / "jobs"
    jobs.mkdir()
    snapshots = {}
    for name, source, target_name in (
        ("geometry", geometry, "geometry.xml"),
        ("alignment_config", alignment, "alignment.json"),
    ):
        target = inputs / target_name
        shutil.copyfile(source, target)
        snapshots[name] = identity(target)
        if snapshots[name]["sha256"] != digest(source):
            raise RuntimeError("入力snapshot中に内容が変化しました: " + str(source))
    stream_material = json.dumps(
        {
            "run_id": value["run_id"],
            "geometry_id": snapshots["geometry"]["sha256"],
            "configuration_id": snapshots["alignment_config"]["sha256"],
            "data_id": value["mille"]["expected_data_id"],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    mille_stream_id = int.from_bytes(hashlib.sha256(stream_material).digest()[:8], "big") or 1
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "run_id": value["run_id"],
        "configuration": value,
        "mode": mode,
        "build_dir": str(build),
        "build": build_record,
        "sources": sources,
        "input": snapshots,
        "geometry_id": snapshots["geometry"]["sha256"],
        "configuration_id": snapshots["alignment_config"]["sha256"],
        "expected_data_id": value["mille"]["expected_data_id"],
        "mille_stream_id": mille_stream_id,
        "geometry_activated": False,
    }
    atomic_json(run / "manifest.json", manifest)
    seal(inputs, passed=True, kind="receiver-run-input-v1")
    atomic_json(run / "manifest.seal.json", identity(run / "manifest.json"))
    return run


def _validate_manifest(run):
    check_identity(json.loads((run / "manifest.seal.json").read_text()))
    manifest = json.loads((run / "manifest.json").read_text())
    if manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("geometry_activated") is not False:
        raise RuntimeError("Receiver-first manifestが不正です")
    verify_tree(run / "input")
    for item in manifest["input"].values():
        check_identity(item)
    if source_identity() != manifest["sources"]:
        raise RuntimeError("configure後に実装sourceが変更されました")
    for path, expected in manifest["build"]["files"].items():
        if digest(path) != expected:
            raise RuntimeError("configure後にbuild/runtimeが変更されました: " + path)
    value = validate_configuration(manifest["configuration"])
    if manifest["expected_data_id"] != value["mille"]["expected_data_id"]:
        raise RuntimeError("expected data identityが変更されました")
    return manifest


def _run_short(command, directory, env, lock_fd):
    directory.mkdir()
    write_json(directory / "command.json", {"argv": list(map(str, command)), "cwd": str(directory)})
    with (directory / "stdout.log").open("x") as output:
        process = subprocess.Popen(
            list(map(str, command)),
            cwd=directory,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=(lock_fd,),
        )
        write_json(directory / "process.json", {"pid": process.pid, "process_group": process.pid})
        try:
            code = process.wait()
        except BaseException:
            _stop_process(process, directory)
            raise
    _record_exit(directory, process)
    if code:
        raise RuntimeError(f"commandが{code}で終了しました: {directory}/stdout.log")


def _spawn(command, directory, env, lock_fd):
    directory.mkdir()
    write_json(directory / "command.json", {"argv": list(map(str, command)), "cwd": str(REPO)})
    log = (directory / "stdout.log").open("x")
    try:
        process = subprocess.Popen(
            list(map(str, command)),
            cwd=REPO,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=(lock_fd,),
        )
    except BaseException:
        log.close()
        raise
    write_json(directory / "process.json", {"pid": process.pid, "process_group": process.pid})
    return process, log


def _record_exit(directory, process, *, terminated=False):
    path = directory / "exit.json"
    if not path.exists():
        write_json(path, {"exit_code": process.returncode, "terminated_by_controller": terminated})


def _stop_process(process, directory):
    if process is None or process.poll() is not None:
        if process is not None:
            _record_exit(directory, process)
        return False
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        _record_exit(directory, process)
        return False
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    _record_exit(directory, process, terminated=True)
    return True


def _wait_json(path, process, expected, timeout_ms, description):
    deadline = time.monotonic() + timeout_ms / 1000.0
    last_error = None
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                value = json.loads(path.read_text())
                for key, item in expected.items():
                    if value.get(key) != item:
                        raise RuntimeError(f"{description} identity mismatch: {key}")
                return value
            except (OSError, json.JSONDecodeError) as error:
                last_error = error
        code = process.poll()
        if code is not None:
            raise RuntimeError(f"{description}前にprocessが終了しました: {code}")
        time.sleep(0.02)
    suffix = "" if last_error is None else ": " + str(last_error)
    raise TimeoutError(f"{description}がtimeoutしました{suffix}")


def _payload_compatibility(receipt):
    """Validate and return the EventSource's application-payload contract."""
    if receipt.get("payload_encoding") != PAYLOAD_ENCODING:
        raise RuntimeError("EventSource payload encodingが未対応です")
    if receipt.get("timeframe_wire_schema_version") != TIMEFRAME_WIRE_SCHEMA_VERSION:
        raise RuntimeError("EventSource timeframe wire schema versionが未対応です")
    for key in (
        "event_header_podio_schema_version",
        "raw_tracker_hit_podio_schema_version",
    ):
        value = receipt.get(key)
        if type(value) is not int or value < 1:
            raise RuntimeError("EventSource PODIO schema versionが不正です: " + key)
    return {key: receipt[key] for key in PAYLOAD_COMPATIBILITY_FIELDS}


def _collector_command(manifest, output, control, model_id):
    value = manifest["configuration"]
    batch = output / "mille-batches"
    return [
        Path(manifest["build_dir"]) / "TelescopeMilleCollector",
        "--bind", "tcp://127.0.0.1:*",
        "--ready", control / "mille-collector-ready.json",
        "--output-directory", batch,
        "--session-report", batch / "session.json",
        "--accepted-tracks-per-batch", value["mille"]["accepted_tracks_per_batch"],
        "--expected-batches", 1,
        "--model-id", model_id,
        "--configuration-id", manifest["configuration_id"],
        "--geometry-id", manifest["geometry_id"],
        "--data-id", manifest["expected_data_id"],
        "--data-reuse-policy", value["mille"]["data_reuse_policy"],
        "--timeout-ms", MILLE_COLLECTOR_TIMEOUT_MS,
        "--maximum-consecutive-timeouts", 0,
    ]


def _eicrecon_command(manifest, output, control, model_id, collector_endpoint):
    del model_id  # The compiled producer validates the same derivative-gate model.
    value = manifest["configuration"]
    receiver = value["receiver"]
    reconstruction = value["reconstruction"]
    geometry = Path(manifest["input"]["geometry"]["path"])
    alignment = Path(manifest["input"]["alignment_config"]["path"])
    gate = output / "gate" / "derivatives.json"
    command = [
        "eicrecon",
        "-Pplugins_to_ignore=default",
        "-Pplugins=log,dd4hep,evaluator,acts,algorithms_init,beam,podio,TelescopeStreaming,TelescopeTracking,TelescopeMille",
        "-Pnthreads=1",
        f"-Pdd4hep:xml_files={geometry}",
        "-Pacts:MaterialMap=",
        "-PTelescopeTracking:channelInput=true",
        "-PTelescopeAudit:multipleEvents=true",
        "-PTelescopeMille:multipleEvents=true",
        f"-PTelescopeAudit:output={output / 'audit.json'}",
        f"-PTelescopeMille:report={output / 'mille.json'}",
        f"-PTelescopeMille:config={alignment}",
        f"-PTelescopeMille:derivativeGate={gate}",
        "-PTelescopeMille:outputMode=zeromq",
        f"-PTelescopeMille:endpoint={collector_endpoint}",
        f"-PTelescopeMille:streamId={manifest['mille_stream_id']}",
        f"-PTelescopeMille:configurationId={manifest['configuration_id']}",
        f"-PTelescopeMille:geometryId={manifest['geometry_id']}",
        f"-PTelescopeMille:timeoutMs={MILLE_COLLECTOR_TIMEOUT_MS}",
        f"-PTelescopeTracking:TelescopeCKF:Chi2CutOff={reconstruction['chi2_cut']}",
        f"-Ppodio:output_file={output / 'reco.partial.root'}",
        "-Ppodio:output_collections=EventHeader,TelescopeChannels,TelescopeHits,TelescopeHitAssociations,TelescopeMeasurements,TelescopeSeeds,TelescopeSeedParameters,TelescopeTrajectories,TelescopeTrackParameters,TelescopeTracks,TelescopeTrackLinks,TelescopeTrackAssociations",
        f"-Ptelescope_zmq_source:timeout_ms={receiver['poll_timeout_ms']}",
        f"-Ptelescope_zmq_source:max_payload_bytes={receiver['max_payload_bytes']}",
        f"-Ptelescope_zmq_source:high_water_mark={receiver['high_water_mark']}",
        f"-Ptelescope_zmq_source:ready_file={control / 'source-ready.json'}",
        f"-Ptelescope_zmq_source:eos_file={control / 'source-eos.json'}",
        f"-Ptelescope_zmq_source:progress_file={control / 'source-progress.json'}",
        "-Ptelescope_zmq_source:progress_interval_events=10",
        f"-Ptelescope_zmq_source:run_id={manifest['run_id']}",
        f"-Ptelescope_zmq_source:advertised_endpoint={receiver['advertised_endpoint']}",
        "telescope-zmq-ack:" + receiver["bind_endpoint"],
    ]
    if any(argument.startswith("-Pjana:nevents=") for argument in command):
        raise AssertionError("Receiver-first command must be terminated only by EOS")
    return command


def _read_root_identity(path, expected_run_number=None):
    """Read back the persisted PODIO data using the offline canonical digest."""
    import ROOT  # noqa: F401 - loads EDM dictionaries before podio access
    from podio import reading

    reader = reading.get_reader(str(path))
    payload = []
    identities = []
    for frame in reader.get("events"):
        names = set(frame.getAvailableCollections())
        if "EventHeader" not in names or "TelescopeChannels" not in names:
            raise RuntimeError("ROOT出力にEventHeaderまたはTelescopeChannelsがありません")
        headers = frame.get("EventHeader")
        if len(headers) != 1:
            raise RuntimeError("ROOT eventにはEventHeaderが1件必要です")
        header = headers[0]
        run_number = int(header.getRunNumber())
        event_number = int(header.getEventNumber())
        if expected_run_number is not None and run_number != expected_run_number:
            raise RuntimeError("ROOT EventHeaderのrun番号が設定と異なります")
        hits = [
            (int(hit.getCellID()), int(hit.getCharge()), int(hit.getTimeStamp()))
            for hit in frame.get("TelescopeChannels")
        ]
        identities.append({"run_number": run_number, "event_number": event_number})
        payload.append((event_number, hits))
    payload_sha256 = channel_digest(payload)
    data_id = hashlib.sha256(
        json.dumps(
            {
                "event_identities": identities,
                "selected_channel_payload_sha256": payload_sha256,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {"events": identities, "channel_payload_sha256": payload_sha256, "data_id": data_id}


def _publish_file(source, target):
    if target.exists():
        raise FileExistsError(target)
    os.link(source, target)
    source.unlink()
    descriptor = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_verifying(run, manifest, model_id, source_eos):
    """Publish the durable boundary before persisted output verification."""
    value = {
        "schema": VERIFYING_SCHEMA,
        "state": "VERIFYING",
        "pid": os.getpid(),
        "run_id": manifest["run_id"],
        "model_id": model_id,
        "eos_sequence": source_eos["eos_sequence"],
        "data_messages_emitted": source_eos["data_messages_emitted"],
    }
    atomic_json(run / "verifying.json", value)
    return value


def _finalize_output(run, manifest, model_id, source_eos):
    output = run / "output"
    value = manifest["configuration"]
    tracks = value["mille"]["accepted_tracks_per_batch"]
    eos_sequence = source_eos.get("eos_sequence")
    emitted = source_eos.get("data_messages_emitted")
    stream_id = source_eos.get("stream_id")
    if (
        type(eos_sequence) is not int
        or type(emitted) is not int
        or type(stream_id) is not int
        or eos_sequence < 0
        or emitted < 0
        or stream_id <= 0
        or eos_sequence != emitted
    ):
        raise RuntimeError("input EOS sequenceとemit event数が一致しません")
    event_count = emitted
    if event_count != tracks:
        raise RuntimeError("Phase 1 exact BatchではDATA event数とaccepted track数の一致が必要です")
    partial_root = output / "reco.partial.root"
    if not partial_root.is_file():
        raise RuntimeError("EICreconがROOT出力を作成しませんでした")
    root = _read_root_identity(
        partial_root,
        value["reconstruction"].get("expected_run_number"),
    )
    if len(root["events"]) != event_count:
        raise RuntimeError("input EOSとROOT event数が一致しません")
    if root["data_id"] != manifest["expected_data_id"]:
        raise RuntimeError("EOS後ROOT readback data identityがexpected_data_idと異なります")
    audit = json.loads((output / "audit.json").read_text())
    native = json.loads((output / "mille.json").read_text())
    events = _batch_events(audit, tracks)
    event_identities = [
        {"run_number": item["run_number"], "event_number": item["event_number"]}
        for item in events
    ]
    native_events = native.get("events")
    native_identities = (
        [
            {"run_number": item.get("run_number"), "event_number": item.get("event_number")}
            for item in native_events
        ]
        if isinstance(native_events, list)
        else None
    )
    if (
        audit.get("passed") is not True
        or audit.get("processed") != tracks
        or audit.get("accepted") != tracks
        or audit.get("rejected") != 0
        or native.get("passed") is not True
        or native.get("processed") != tracks
        or native.get("accepted") != tracks
        or native.get("rejected") != 0
        or native.get("records") != tracks
        or not isinstance(native_events, list)
        or len(native_events) != tracks
        or any(
            item.get("accepted") is not True
            or item.get("scalar_measurements") != 10
            for item in native_events
        )
        or native_identities != event_identities
        or root["events"] != event_identities
    ):
        raise RuntimeError("ROOT、Tracking audit、Mille recordのevent順序または件数が異なります")
    batch_directory = output / "mille-batches"
    session_path = batch_directory / "session.json"
    binary, collector_report, report_path, complete_path, collector_session = _validate_collector_batch(
        batch_directory,
        session_path,
        tracks=tracks,
        stream_id=manifest["mille_stream_id"],
        model_id=model_id,
        configuration_id=manifest["configuration_id"],
        geometry_id=manifest["geometry_id"],
        data_id=manifest["expected_data_id"],
        data_reuse_policy=value["mille"]["data_reuse_policy"],
    )
    received = [
        {"run_number": item["run_number"], "event_number": item["event_number"]}
        for item in collector_report["events"]
    ]
    if received != root["events"]:
        raise RuntimeError("Mille CollectorとROOTのevent順序が一致しません")
    final_binary = output / "mille.dat"
    os.link(binary, final_binary)
    selected = _selected_batch(
        transport="zeromq",
        binary=final_binary,
        batch_sequence=0,
        geometry_id=manifest["geometry_id"],
        configuration_id=manifest["configuration_id"],
        model_id=model_id,
        data_id=manifest["expected_data_id"],
        data_reuse_policy=value["mille"]["data_reuse_policy"],
        correction_index=value["post_eos"]["correction_index"],
        maximum_corrections=value["post_eos"]["maximum_corrections"],
        events=events,
        collector_report={"path": str(report_path), "sha256": digest(report_path)},
        collector_complete={"path": str(complete_path), "sha256": digest(complete_path)},
        collector_session={"path": str(collector_session), "sha256": digest(collector_session)},
    )
    atomic_json(output / "selected-batch.json", selected)
    _publish_file(partial_root, output / "reco.root")
    seal(
        output,
        passed=True,
        kind="receiver-run-output-v1",
        events=event_count,
        accepted_tracks=tracks,
        data_id=root["data_id"],
        batch_id=selected["batch_id"],
    )
    return root, selected


def _post_eos_alignment(run, manifest):
    value = manifest["configuration"]
    if value["post_eos"]["action"] == "verify_only":
        return None
    from calibration.alignment.operations import solve
    from geometry.operations import correct, geometry_audit

    alignment = run / "alignment"
    alignment.mkdir()
    build = Path(manifest["build_dir"])
    reconstruction = run / "output"
    tracks = value["mille"]["accepted_tracks_per_batch"]
    solve_output = alignment / "solve"
    solve(build, solve_output, reconstruction, manifest["mode"], tracks)
    independent = json.loads((solve_output / "independent.json").read_text())
    parameters = independent.get("parameters", independent.get("parameters_mm"))
    if not isinstance(parameters, dict):
        raise RuntimeError("Pede solutionにcandidate parameterがありません")
    parameters = {int(key): item for key, item in parameters.items()}
    _, alignment_config = selected_mode(Path(manifest["input"]["alignment_config"]["path"]))
    audit_output = alignment / "current-geometry-audit"
    geometry = Path(manifest["input"]["geometry"]["path"])
    geometry_report = geometry_audit(build, audit_output, geometry, config=alignment_config)
    candidate = alignment / "candidate"
    candidate.mkdir()
    result = correct(
        build,
        candidate / "candidate.xml",
        geometry,
        geometry_report["sensors"],
        parameters,
        manifest["mode"],
    )
    atomic_json(
        candidate / "candidate.json",
        {
            "schema": "telescope-geometry-candidate-v1",
            "passed": True,
            "activated": False,
            "parent_geometry_id": manifest["geometry_id"],
            "candidate_geometry_id": digest(candidate / "candidate.xml"),
            "batch_id": json.loads((run / "output/selected-batch.json").read_text())["batch_id"],
            "solution": identity(solve_output / "independent.json"),
            "correction": result,
        },
    )
    seal(candidate, passed=True, activated=False, kind="receiver-geometry-candidate-v1")
    seal(alignment, passed=True, activated=False, kind="receiver-alignment-v1")
    return identity(candidate / "candidate.xml")


def _final_receipt(run, manifest, root, selected, candidate):
    value = {
        "schema": FINAL_SCHEMA,
        "status": "completed",
        "run_id": manifest["run_id"],
        "geometry_activated": False,
        "events": len(root["events"]),
        "data_id": root["data_id"],
        "batch_id": selected["batch_id"],
        "output": identity(run / "output/complete.json"),
        "control": identity(run / "control/complete.json"),
        "jobs": identity(run / "jobs/complete.json"),
        "geometry_candidate": candidate,
    }
    atomic_json(run / "completed.json", value)
    return value


def start(run):
    """Run the foreground supervisor until EOS and durable verification."""
    run = _run_path(run)
    manifest = _validate_manifest(run)
    if any(
        (run / name).exists()
        for name in ("completed.json", "quality-blocked.json", "failure.json", "interrupted.json")
    ):
        raise RuntimeError("このrunには既にterminal receiptがあります")
    value = manifest["configuration"]
    receiver = value["receiver"]
    output = run / "output"
    control = run / "control"
    jobs = run / "jobs"
    collector = eicrecon = None
    collector_log = eicrecon_log = None
    collector_dir = jobs / "mille-collector"
    eicrecon_dir = jobs / "eicrecon"
    terminal = None
    with exclusive(run) as lock_fd:
        try:
            if output.exists():
                raise FileExistsError("既存outputを再利用しません")
            output.mkdir()
            (output / "mille-batches").mkdir()
            (output / "gate").mkdir()
            build = Path(manifest["build_dir"])
            env = environment(build)
            gate_dir = jobs / "derivative-gate"
            _run_short(
                [
                    build / "TelescopeMilleDerivatives",
                    manifest["input"]["geometry"]["path"],
                    "geometry-center",
                    output / "gate/derivatives.json",
                ],
                gate_dir,
                env,
                lock_fd,
            )
            gate = json.loads((output / "gate/derivatives.json").read_text())
            model_id = gate.get("model_sha256")
            if gate.get("passed") is not True or not _sha256(model_id):
                raise RuntimeError("Mille derivative gateが有効なmodel identityを公開しませんでした")

            collector_command = _collector_command(manifest, output, control, model_id)
            collector, collector_log = _spawn(collector_command, collector_dir, env, lock_fd)
            collector_ready_path = control / "mille-collector-ready.json"
            collector_ready = _wait_json(
                collector_ready_path,
                collector,
                {
                    "schema": MILLE_COLLECTOR_READY_SCHEMA,
                    "pid": collector.pid,
                    "accepted_tracks_per_batch": value["mille"]["accepted_tracks_per_batch"],
                    "expected_batches": 1,
                    "model_id": model_id,
                    "configuration_id": manifest["configuration_id"],
                    "geometry_id": manifest["geometry_id"],
                    "data_id": manifest["expected_data_id"],
                    "data_reuse_policy": value["mille"]["data_reuse_policy"],
                    "maximum_consecutive_timeouts": 0,
                },
                receiver["startup_timeout_ms"],
                "Mille Collector ready",
            )
            endpoint = collector_ready.get("endpoint")
            if not isinstance(endpoint, str) or not endpoint.startswith("tcp://127.0.0.1:"):
                raise RuntimeError("Collectorがresolved loopback endpointを公開しませんでした")

            eicrecon_command = _eicrecon_command(manifest, output, control, model_id, endpoint)
            eicrecon, eicrecon_log = _spawn(eicrecon_command, eicrecon_dir, env, lock_fd)
            source_ready = _wait_json(
                control / "source-ready.json",
                eicrecon,
                {
                    "schema": SOURCE_READY_SCHEMA,
                    "pid": eicrecon.pid,
                    "run_id": manifest["run_id"],
                    "protocol": PROTOCOL,
                    "payload_encoding": PAYLOAD_ENCODING,
                    "timeframe_wire_schema_version": TIMEFRAME_WIRE_SCHEMA_VERSION,
                    "advertised_endpoint": receiver["advertised_endpoint"],
                    "poll_timeout_ms": receiver["poll_timeout_ms"],
                    "max_payload_bytes": receiver["max_payload_bytes"],
                    "high_water_mark": receiver["high_water_mark"],
                },
                receiver["startup_timeout_ms"],
                "EICrecon Receiver ready",
            )
            if (
                not isinstance(source_ready.get("bound_endpoint"), str)
                or source_ready.get("bound_endpoint") != receiver["bind_endpoint"]
            ):
                raise RuntimeError("Receiver bound endpointが設定と異なります")
            payload_compatibility = _payload_compatibility(source_ready)
            atomic_json(
                control / "receiver-ready.json",
                {
                    "schema": PUBLIC_READY_SCHEMA,
                    "state": "receiver_ready",
                    "run_id": manifest["run_id"],
                    "protocol": PROTOCOL,
                    **payload_compatibility,
                    "connect_endpoint": receiver["advertised_endpoint"],
                    "bound_endpoint": source_ready["bound_endpoint"],
                    "eicrecon_pid": eicrecon.pid,
                    "collector_pid": collector.pid,
                    "geometry_id": manifest["geometry_id"],
                    "configuration_id": manifest["configuration_id"],
                    "model_id": model_id,
                    "expected_data_id": manifest["expected_data_id"],
                    "accepted_tracks_per_batch": value["mille"]["accepted_tracks_per_batch"],
                },
            )
            print("Receiverの準備が完了しました: " + receiver["advertised_endpoint"], flush=True)

            finalization_deadline = None
            while eicrecon.poll() is None:
                if (control / "source-eos.json").is_file() and finalization_deadline is None:
                    finalization_deadline = (
                        time.monotonic() + receiver["finalization_timeout_ms"] / 1000.0
                    )
                if finalization_deadline is not None and time.monotonic() >= finalization_deadline:
                    raise RuntimeError("input EOS後にEICreconのdrainがtimeoutしました")
                collector_code = collector.poll()
                if collector_code is not None and (
                    collector_code != 0 or not (control / "source-eos.json").is_file()
                ):
                    raise RuntimeError("EICrecon終了前にMille Collectorが停止しました")
                time.sleep(0.1)
            _record_exit(eicrecon_dir, eicrecon)
            if eicrecon.returncode != 0:
                raise RuntimeError("EICreconが非zeroで終了しました")
            source_eos_path = control / "source-eos.json"
            if not source_eos_path.is_file():
                raise RuntimeError("EICrecon終了時にinput EOS receiptがありません")
            source_eos = json.loads(source_eos_path.read_text())
            for key, expected in {
                "schema": SOURCE_EOS_SCHEMA,
                "pid": eicrecon.pid,
                "run_id": manifest["run_id"],
                "protocol": PROTOCOL,
                "bound_endpoint": receiver["bind_endpoint"],
                "advertised_endpoint": receiver["advertised_endpoint"],
                **payload_compatibility,
            }.items():
                if source_eos.get(key) != expected:
                    raise RuntimeError("source EOS receipt mismatch: " + key)
            if finalization_deadline is None:
                finalization_deadline = (
                    time.monotonic() + receiver["finalization_timeout_ms"] / 1000.0
                )
            remaining = max(0.0, finalization_deadline - time.monotonic())
            try:
                collector_code = collector.wait(timeout=remaining)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError("EOS後にMille Collectorが終了しませんでした") from error
            _record_exit(collector_dir, collector)
            if collector_code != 0:
                raise RuntimeError("Mille Collectorが非zeroで終了しました")
            if eicrecon_log is not None:
                eicrecon_log.close()
                eicrecon_log = None
            if collector_log is not None:
                collector_log.close()
                collector_log = None
            _publish_verifying(run, manifest, model_id, source_eos)
            root, selected = _finalize_output(run, manifest, model_id, source_eos)
            seal(
                control,
                passed=True,
                kind="receiver-run-control-v1",
                eos_sequence=source_eos["eos_sequence"],
            )
            seal(jobs, passed=True, kind="receiver-run-jobs-v1")
            candidate = _post_eos_alignment(run, manifest)
            terminal = _final_receipt(run, manifest, root, selected, candidate)
            return terminal
        except BaseException as error:
            from calibration.policy import QualityGateError
            interrupted = isinstance(error, (KeyboardInterrupt, InterruptedError))
            quality_blocked = isinstance(error, QualityGateError)
            _stop_process(eicrecon, eicrecon_dir)
            _stop_process(collector, collector_dir)
            terminal_path = run / (
                "interrupted.json"
                if interrupted
                else ("quality-blocked.json" if quality_blocked else "failure.json")
            )
            if not terminal_path.exists() and not (run / "completed.json").exists():
                preserved = {}
                for name in ("output", "control", "jobs"):
                    marker = run / name / "complete.json"
                    if marker.is_file():
                        preserved[name] = identity(marker)
                atomic_json(
                    terminal_path,
                    {
                        "schema": FINAL_SCHEMA,
                        "status": (
                            "interrupted"
                            if interrupted
                            else ("quality_blocked" if quality_blocked else "failed")
                        ),
                        "run_id": manifest["run_id"],
                        "geometry_activated": False,
                        "type": type(error).__name__,
                        "message": str(error),
                        "traceback": traceback.format_exc(),
                        "verified_artifacts": preserved,
                    },
                )
            raise
        finally:
            if eicrecon_log is not None:
                eicrecon_log.close()
            if collector_log is not None:
                collector_log.close()


def status(run):
    run = _run_path(run)
    manifest = json.loads((run / "manifest.json").read_text())
    for name in ("completed", "quality-blocked", "failure", "interrupted"):
        path = run / (name + ".json")
        if path.is_file():
            return json.loads(path.read_text())
    if (run / "control/source-eos.json").is_file():
        state = "draining"
    elif (run / "control/receiver-ready.json").is_file():
        state = "receiver_ready"
    elif (run / "jobs").exists() and any((run / "jobs").iterdir()):
        state = "starting"
    else:
        state = "configured"
    result = {
        "schema": "telescope-run-status-v1",
        "run_id": manifest["run_id"],
        "state": state,
        "geometry_activated": False,
        "receiver_ready": (run / "control/receiver-ready.json").is_file(),
        "eos_received": (run / "control/source-eos.json").is_file(),
    }
    ready_path = run / "control/receiver-ready.json"
    if ready_path.is_file():
        ready = json.loads(ready_path.read_text())
        result["receiver"] = {
            key: ready.get(key)
            for key in (
                "protocol",
                "connect_endpoint",
                "bound_endpoint",
                *PAYLOAD_COMPATIBILITY_FIELDS,
            )
        }
    eos_path = run / "control/source-eos.json"
    if eos_path.is_file():
        eos = json.loads(eos_path.read_text())
        result["input"] = {
            key: eos.get(key)
            for key in ("stream_id", "eos_sequence", "data_messages_emitted")
        }
    return result


def verify(run):
    run = _run_path(run)
    manifest = _validate_manifest(run)
    terminal_path = run / "completed.json"
    if not terminal_path.is_file():
        terminal_path = run / "quality-blocked.json"
    completed = json.loads(terminal_path.read_text())
    if (
        completed.get("schema") != FINAL_SCHEMA
        or completed.get("status") not in ("completed", "quality_blocked")
        or completed.get("run_id") != manifest["run_id"]
        or completed.get("geometry_activated") is not False
    ):
        raise RuntimeError("terminal receiptが不正です")
    output = verify_tree(run / "output")
    expected_output = completed.get("output", completed.get("verified_artifacts", {}).get("output"))
    if output.get("passed") is not True or expected_output != identity(run / "output/complete.json"):
        raise RuntimeError("completed receiptとsealed outputが一致しません")
    control = verify_tree(run / "control")
    jobs = verify_tree(run / "jobs")
    if (
        control.get("passed") is not True
        or jobs.get("passed") is not True
        or completed.get("control", completed.get("verified_artifacts", {}).get("control"))
        != identity(run / "control/complete.json")
        or completed.get("jobs", completed.get("verified_artifacts", {}).get("jobs"))
        != identity(run / "jobs/complete.json")
    ):
        raise RuntimeError("completed receiptとcontrol/jobs sealが一致しません")
    candidate = completed.get("geometry_candidate")
    if candidate is not None:
        check_identity(candidate)
        alignment = verify_tree(run / "alignment")
        if alignment.get("activated") is not False:
            raise RuntimeError("Phase 1 candidateはactivateできません")
    return completed


def identify_input(root, expected_run_number=None):
    """Compute the exact Phase-1 data identity without creating any output."""
    root = Path(root).resolve()
    if not root.is_file():
        raise FileNotFoundError(root)
    result = _read_root_identity(root, expected_run_number)
    return {
        "schema": "telescope-receiver-input-identity-v1",
        "root": identity(root),
        "events": len(result["events"]),
        "event_identities": result["events"],
        "channel_payload_sha256": result["channel_payload_sha256"],
        "expected_data_id": result["data_id"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    configure_parser = commands.add_parser("configure", help="run設定と入力を固定します")
    configure_parser.add_argument("--run", type=Path, required=True)
    configure_parser.add_argument("--config", type=Path, required=True)
    identify_parser = commands.add_parser(
        "identify-input", help="既存ROOTのcanonical expected_data_idを表示します"
    )
    identify_parser.add_argument("--root", type=Path, required=True)
    identify_parser.add_argument("--expected-run-number", type=int)
    helps = {
        "start": "foregroundでReceiver、EICrecon、Mille Collectorを監視します",
        "status": "receiptから現在状態をJSONで表示します",
        "verify": "完了runの全sealと成果物identityを再検証します",
        "recover-lock": "停止済みprocessを確認後にoperator guardを回復します",
    }
    for action in ("start", "status", "verify", "recover-lock"):
        command = commands.add_parser(action, help=helps[action])
        command.add_argument("--run", type=Path, required=True)
        if action == "recover-lock":
            command.add_argument("--reason", required=True)
    args = parser.parse_args()
    try:
        if args.action == "identify-input":
            result = identify_input(args.root, args.expected_run_number)
        elif args.action == "configure":
            run = configure(args.run, args.config)
            result = status(run)
        elif args.action == "start":
            previous = signal.getsignal(signal.SIGTERM)
            def interrupted(signum, _frame):
                raise InterruptedError("Run Controlがsignalで中断されました: " + str(signum))
            signal.signal(signal.SIGTERM, interrupted)
            try:
                result = start(args.run)
            finally:
                signal.signal(signal.SIGTERM, previous)
        elif args.action == "status":
            result = status(args.run)
        elif args.action == "verify":
            result = verify(args.run)
        else:
            recover_guard(_run_path(args.run), args.reason)
            result = {"status": "guard_recovered", "geometry_activated": False}
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(1, "ERROR: " + str(error) + "\npartial成果物は保持されます。\n")


if __name__ == "__main__":
    main()

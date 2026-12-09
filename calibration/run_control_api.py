"""Local HTTP API and process-independent Web Run Control for Telescope DAQ.

The browser is only a client of this service.  A DAQ run is executed by the
existing :mod:`calibration.run_control` supervisor in a new Unix session, so
closing the browser (or restarting this HTTP service) never sends a signal to
the DAQ job.  A graceful Stop is a durable request to the external Sender; it
is deliberately not a process-termination operation.
"""

import argparse
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit
import uuid

from calibration import run_control
from calibration.controller import atomic_json
from research_common import REPO


API_VERSION = "v1"
STATUS_SCHEMA = "telescope-web-run-status-v1"
STOP_SCHEMA = "telescope-graceful-stop-request-v1"
WORKER_SCHEMA = "telescope-run-controller-worker-v1"
VERIFYING_SCHEMA = "telescope-run-verifying-v1"
PROGRESS_SCHEMA = "telescope-zmq-source-progress-v1"
RECEIVER_READY_SCHEMA = "telescope-run-receiver-ready-v1"
SOURCE_EOS_SCHEMA = "telescope-zmq-source-eos-v1"
MAX_JSON_BYTES = 1024 * 1024
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class RunState(str, Enum):
    CONFIGURED = "CONFIGURED"
    STARTING = "STARTING"
    RECEIVER_READY = "RECEIVER_READY"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    DRAINING = "DRAINING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"


STATE_TRANSITIONS = {
    RunState.CONFIGURED: (RunState.STARTING,),
    RunState.STARTING: (
        RunState.RECEIVER_READY,
        RunState.STOPPING,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.RECEIVER_READY: (
        RunState.RUNNING,
        RunState.STOPPING,
        RunState.DRAINING,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.RUNNING: (
        RunState.STOPPING,
        RunState.DRAINING,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.STOPPING: (
        RunState.DRAINING,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.DRAINING: (
        RunState.VERIFYING,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.VERIFYING: (
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.INTERRUPTED,
    ),
    RunState.COMPLETED: (),
    RunState.FAILED: (),
    RunState.INTERRUPTED: (),
}


class APIError(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def safe_run_id(value):
    if not isinstance(value, str) or RUN_ID_PATTERN.fullmatch(value) is None:
        raise APIError(400, "invalid_run_id", "run_idが不正です")
    return value


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def pid_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def derive_state(evidence):
    """Reduce immutable/atomic receipts to one public state.

    Terminal receipts and a dead detached supervisor take precedence over
    optimistic readiness/progress files.  The function is intentionally pure
    so every state can be regression-tested without EICrecon.
    """
    if evidence.get("completed"):
        return RunState.COMPLETED
    if evidence.get("interrupted"):
        return RunState.INTERRUPTED
    if evidence.get("failed") or evidence.get("quality_blocked"):
        return RunState.FAILED
    if evidence.get("controller_started") and evidence.get("controller_alive") is False:
        return RunState.FAILED
    if evidence.get("verifying"):
        return RunState.VERIFYING
    if evidence.get("eos"):
        return RunState.DRAINING
    if evidence.get("stop_requested"):
        return RunState.STOPPING
    if evidence.get("processed_events", 0) > 0:
        return RunState.RUNNING
    if evidence.get("receiver_ready"):
        return RunState.RECEIVER_READY
    if evidence.get("controller_started") or evidence.get("starting"):
        return RunState.STARTING
    return RunState.CONFIGURED


class RunController:
    """Durable receiver-first Run Controller independent of the Web client."""

    def __init__(
        self,
        repository=REPO,
        *,
        popen_factory=subprocess.Popen,
        process_alive=pid_alive,
        configure_function=run_control.configure,
        validate_function=run_control.validate_configuration,
        now=time.time,
        stop_overdue_seconds=60,
    ):
        self.repository = Path(repository).resolve()
        self.result_root = self.repository / "result"
        self.popen_factory = popen_factory
        self.process_alive = process_alive
        self.configure_function = configure_function
        self.validate_function = validate_function
        self.now = now
        self.stop_overdue_seconds = int(stop_overdue_seconds)
        if self.stop_overdue_seconds < 1:
            raise ValueError("stop_overdue_seconds must be positive")
        self._lock = threading.RLock()

    @property
    def capabilities(self):
        return {
            "schema": "telescope-run-control-capabilities-v1",
            "api_version": API_VERSION,
            "receiver_first": True,
            "graceful_stop": True,
            "graceful_stop_requires_sender_eos": True,
            "continuous_streaming": False,
            "batch_rollover": False,
            "hot_geometry_apply": False,
            "automatic_alignment_loop": False,
            "state_transitions": {
                state.value: [item.value for item in targets]
                for state, targets in STATE_TRANSITIONS.items()
            },
        }

    def run_path(self, run_id):
        run_id = safe_run_id(run_id)
        path = (self.result_root / run_id).resolve()
        if path.parent != self.result_root.resolve():
            raise APIError(400, "invalid_run_path", "run pathがresult外へ出ています")
        return path

    def _require_run(self, run_id):
        path = self.run_path(run_id)
        manifest = path / "manifest.json"
        if not manifest.is_file():
            raise APIError(404, "run_not_found", "runが見つかりません")
        return path

    def configure(self, configuration):
        if not isinstance(configuration, dict):
            raise APIError(400, "invalid_configuration", "configurationはJSON objectです")
        try:
            checked = self.validate_function(configuration)
        except (ValueError, KeyError, TypeError) as error:
            raise APIError(400, "invalid_configuration", str(error)) from error
        run_id = safe_run_id(checked.get("run_id"))
        run = self.run_path(run_id)
        if run.exists():
            raise APIError(409, "run_exists", "同じrun_idは再利用できません")
        self.result_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="telescope-run-config-") as temporary:
            config_path = Path(temporary) / "configuration.json"
            config_path.write_text(json.dumps(checked, indent=2, allow_nan=False) + "\n")
            try:
                self.configure_function(run, config_path)
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                raise APIError(400, "configure_failed", str(error)) from error
        operator = run / "operator"
        operator.mkdir()
        atomic_json(
            operator / "configured.json",
            {
                "schema": "telescope-web-run-configured-v1",
                "run_id": run_id,
                "configured_at_epoch": self.now(),
            },
        )
        return self.status(run_id)

    def list_runs(self):
        if not self.result_root.is_dir():
            return []
        result = []
        for path in sorted(self.result_root.iterdir(), reverse=True):
            if not path.is_dir() or not (path / "manifest.json").is_file():
                continue
            try:
                manifest = read_json(path / "manifest.json")
                run_id = safe_run_id(manifest.get("run_id"))
                if self.run_path(run_id) != path.resolve():
                    continue
                result.append(self.status(run_id))
            except (APIError, OSError, ValueError, json.JSONDecodeError):
                continue
        return result

    def _reap(self, process, run):
        code = process.wait()
        exit_path = run / "operator/controller-worker-exit.json"
        if not exit_path.exists():
            try:
                atomic_json(
                    exit_path,
                    {
                        "schema": "telescope-run-controller-worker-exit-v1",
                        "pid": process.pid,
                        "exit_code": code,
                        "finished_at_epoch": self.now(),
                    },
                )
            except (FileExistsError, OSError):
                pass

    def start(self, run_id):
        with self._lock:
            run = self._require_run(run_id)
            current = self.status(run_id)
            if current["state"] != RunState.CONFIGURED.value:
                raise APIError(409, "run_not_startable", "CONFIGURED runだけを開始できます")
            operator = run / "operator"
            operator.mkdir(exist_ok=True)
            request_path = operator / "start-request.json"
            worker_path = operator / "controller-worker.json"
            if request_path.exists() or worker_path.exists():
                raise APIError(409, "start_already_requested", "startは既に要求されています")
            request_id = uuid.uuid4().hex
            atomic_json(
                request_path,
                {
                    "schema": "telescope-run-start-request-v1",
                    "request_id": request_id,
                    "run_id": run_id,
                    "requested_at_epoch": self.now(),
                },
            )
            log_path = operator / "controller-worker.log"
            command = [
                sys.executable,
                "-B",
                "-m",
                "calibration.run_control",
                "start",
                "--run",
                str(run),
            ]
            log = log_path.open("x")
            try:
                process = self.popen_factory(
                    command,
                    cwd=self.repository,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
            except BaseException as error:
                log.close()
                atomic_json(
                    operator / "controller-launch-failure.json",
                    {
                        "schema": "telescope-run-controller-launch-failure-v1",
                        "request_id": request_id,
                        "type": type(error).__name__,
                        "message": str(error),
                        "failed_at_epoch": self.now(),
                    },
                )
                raise APIError(500, "controller_launch_failed", str(error)) from error
            log.close()
            atomic_json(
                worker_path,
                {
                    "schema": WORKER_SCHEMA,
                    "request_id": request_id,
                    "pid": process.pid,
                    "process_group": process.pid,
                    "started_at_epoch": self.now(),
                    "argv": command,
                    "cwd": str(self.repository),
                    "log": str(log_path),
                    "detached_session": True,
                },
            )
            threading.Thread(
                target=self._reap,
                args=(process, run),
                name="telescope-run-reaper-" + run_id,
                daemon=True,
            ).start()
            return self.status(run_id)

    def request_stop(self, run_id, reason, sender_will_send_eos):
        with self._lock:
            run = self._require_run(run_id)
            operator = run / "operator"
            operator.mkdir(exist_ok=True)
            path = operator / "stop-request.json"
            if path.is_file():
                return read_json(path)
            current = self.status(run_id)
            allowed = {
                RunState.STARTING.value,
                RunState.RECEIVER_READY.value,
                RunState.RUNNING.value,
            }
            if current["state"] not in allowed:
                raise APIError(409, "run_not_stoppable", "実行中runだけを停止要求できます")
            if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
                raise APIError(400, "invalid_stop_reason", "500文字以内の停止理由が必要です")
            if sender_will_send_eos is not True:
                raise APIError(
                    409,
                    "sender_coordination_required",
                    "外部Senderが最終EOSを送ることの確認が必要です",
                )
            manifest = read_json(run / "manifest.json", {})
            expected = manifest.get("configuration", {}).get("mille", {}).get(
                "accepted_tracks_per_batch"
            )
            value = {
                "schema": STOP_SCHEMA,
                "request_id": uuid.uuid4().hex,
                "run_id": run_id,
                "requested_at_epoch": self.now(),
                "reason": reason.strip(),
                "directive": "STOP_AT_BATCH_BOUNDARY",
                "protocol": "ack-v3",
                "eos_required": True,
                "eos_ack_required": True,
                "expected_batch_events": expected,
                "overdue_after_seconds": self.stop_overdue_seconds,
                "coordination": [
                    "stop creating DATA beyond the configured exact batch",
                    "finish any DATA request already in flight and wait for its ACK",
                    "send exactly one EOS on the same stream with the next sequence",
                    "wait for the EOS ACK before disconnecting",
                ],
                "process_signal_sent": False,
            }
            try:
                atomic_json(path, value)
                return value
            except FileExistsError:
                # Preserve idempotence even when two API service instances
                # race on the same no-replace publication.
                existing = read_json(path)
                if existing is None:
                    raise
                return existing

    def sender_directive(self, run_id):
        run = self._require_run(run_id)
        stop = read_json(run / "operator/stop-request.json")
        status = self.status(run_id)
        if status["events"]["eos_received"] or status["state"] in {
            RunState.DRAINING.value,
            RunState.VERIFYING.value,
            RunState.COMPLETED.value,
            RunState.FAILED.value,
            RunState.INTERRUPTED.value,
        }:
            return {
                "schema": "telescope-sender-directive-v1",
                "run_id": run_id,
                "action": "RUN_CLOSED",
                "protocol": "ack-v3",
                "processed_events": status["events"]["processed"],
                "eos_required": False,
                "receiver_eos_observed": status["events"]["eos_received"],
            }
        if stop is not None:
            return {
                "schema": "telescope-sender-directive-v1",
                "run_id": run_id,
                "action": "STOP_AT_BATCH_BOUNDARY",
                "request_id": stop["request_id"],
                "protocol": "ack-v3",
                "processed_events": status["events"]["processed"],
                "expected_batch_events": stop.get("expected_batch_events"),
                "eos_required": True,
                "eos_ack_required": True,
                "coordination": stop["coordination"],
                "receiver_ready": status["receiver"]["ready"],
                "receiver_eos_observed": False,
            }
        return {
            "schema": "telescope-sender-directive-v1",
            "run_id": run_id,
            "action": (
                "CONTINUE" if status["receiver"]["ready"] else "WAIT_FOR_RECEIVER"
            ),
            "protocol": "ack-v3",
            "processed_events": status["events"]["processed"],
            "eos_required": True,
            "receiver_ready": status["receiver"]["ready"],
        }

    def _process_health(self, process_path, exit_path):
        record = read_json(process_path)
        exit_record = read_json(exit_path)
        if record is None:
            return {"known": False, "pid": None, "alive": False, "exit_code": None}
        pid = record.get("pid", record.get("process_group"))
        alive = False if exit_record is not None else self.process_alive(pid)
        return {
            "known": True,
            "pid": pid,
            "alive": bool(alive),
            "exit_code": None if exit_record is None else exit_record.get("exit_code"),
            "record": str(process_path),
        }

    def status(self, run_id):
        run = self._require_run(run_id)
        manifest = read_json(run / "manifest.json", {})
        operator = run / "operator"
        control = run / "control"
        output = run / "output"
        jobs = run / "jobs"
        worker = self._process_health(
            operator / "controller-worker.json",
            operator / "controller-worker-exit.json",
        )
        eicrecon = self._process_health(
            jobs / "eicrecon/process.json", jobs / "eicrecon/exit.json"
        )
        collector = self._process_health(
            jobs / "mille-collector/process.json", jobs / "mille-collector/exit.json"
        )
        ready_record = read_json(control / "receiver-ready.json")
        ready_schema_valid = ready_record is None or (
            ready_record.get("schema") == RECEIVER_READY_SCHEMA
            and ready_record.get("run_id") == run_id
            and ready_record.get("protocol") == "ack-v3"
            and ready_record.get("state") == "receiver_ready"
            and ready_record.get("payload_encoding") == run_control.PAYLOAD_ENCODING
            and ready_record.get("timeframe_wire_schema_version")
            == run_control.TIMEFRAME_WIRE_SCHEMA_VERSION
            and type(ready_record.get("event_header_podio_schema_version")) is int
            and ready_record.get("event_header_podio_schema_version") > 0
            and type(ready_record.get("raw_tracker_hit_podio_schema_version")) is int
            and ready_record.get("raw_tracker_hit_podio_schema_version") > 0
        )
        ready = ready_record if ready_schema_valid else None
        progress_record = read_json(control / "source-progress.json")
        progress_schema_valid = progress_record is None or (
            progress_record.get("schema") == PROGRESS_SCHEMA
            and progress_record.get("run_id") == run_id
            and progress_record.get("protocol") == "ack-v3"
        )
        progress = progress_record or {}
        if not progress_schema_valid:
            progress = {}
        eos_record = read_json(control / "source-eos.json")
        eos_count = None if eos_record is None else eos_record.get("data_messages_emitted")
        eos_sequence = None if eos_record is None else eos_record.get("eos_sequence")
        eos_schema_valid = eos_record is None or (
            eos_record.get("schema") == SOURCE_EOS_SCHEMA
            and eos_record.get("run_id") == run_id
            and eos_record.get("protocol") == "ack-v3"
            and eos_record.get("payload_encoding") == run_control.PAYLOAD_ENCODING
            and eos_record.get("timeframe_wire_schema_version")
            == run_control.TIMEFRAME_WIRE_SCHEMA_VERSION
            and type(eos_record.get("event_header_podio_schema_version")) is int
            and eos_record.get("event_header_podio_schema_version") > 0
            and type(eos_record.get("raw_tracker_hit_podio_schema_version")) is int
            and eos_record.get("raw_tracker_hit_podio_schema_version") > 0
            and type(eos_count) is int
            and eos_count >= 0
            and type(eos_sequence) is int
            and eos_sequence == eos_count
        )
        if eos_record is not None and ready is not None and eos_schema_valid:
            eos_schema_valid = all(
                eos_record.get(key) == ready.get(key)
                for key in run_control.PAYLOAD_COMPATIBILITY_FIELDS
            )
        eos = eos_record if eos_schema_valid else None
        stop = read_json(operator / "stop-request.json")
        verifying = read_json(run / "verifying.json")
        verifying_schema_valid = (
            verifying is None
            or (
                verifying.get("schema") == VERIFYING_SCHEMA
                and verifying.get("run_id") == run_id
                and verifying.get("state") == "VERIFYING"
            )
        )
        processed = progress.get(
            "data_messages_emitted",
            progress.get("processed_events", progress.get("events_emitted", 0)),
        )
        if type(processed) is not int or processed < 0:
            processed = 0
        if eos is not None:
            processed = eos.get("data_messages_emitted", processed)
        evidence = {
            "completed": (run / "completed.json").is_file(),
            "interrupted": (run / "interrupted.json").is_file(),
            "failed": (run / "failure.json").is_file()
            or (operator / "controller-launch-failure.json").is_file(),
            "quality_blocked": (run / "quality-blocked.json").is_file(),
            "controller_started": worker["known"],
            "controller_alive": worker["alive"] if worker["known"] else None,
            "verifying": (
                verifying is not None and verifying_schema_valid and eos is not None
            ),
            "eos": eos is not None,
            "stop_requested": stop is not None,
            "processed_events": processed,
            "receiver_ready": ready is not None,
            "starting": (run / "controller.guard").exists()
            or (operator / "start-request.json").is_file()
            or (jobs.is_dir() and any(jobs.iterdir())),
        }
        state = derive_state(evidence)
        root_path = output / "reco.root"
        partial_root = output / "reco.partial.root"
        if root_path.is_file() and (output / "complete.json").is_file():
            root_status = "SEALED"
            selected_root = root_path
        elif root_path.is_file():
            root_status = "CLOSED_UNSEALED"
            selected_root = root_path
        elif partial_root.is_file():
            root_status = "WRITING"
            selected_root = partial_root
        else:
            root_status = "NOT_STARTED"
            selected_root = None
        batch_markers = sorted((output / "mille-batches").glob("batch-*.complete.json"))
        if (output / "mille.dat").is_file() and (output / "complete.json").is_file():
            mille_status = "SEALED"
        elif batch_markers:
            mille_status = "BATCH_COMPLETE"
        elif read_json(control / "mille-collector-ready.json") is not None:
            mille_status = "COLLECTING"
        else:
            mille_status = "NOT_STARTED"
        stop_wait = None
        stop_overdue = False
        if stop is not None and eos is None:
            stop_wait = max(0.0, self.now() - stop["requested_at_epoch"])
            stop_overdue = stop_wait >= stop.get(
                "overdue_after_seconds", self.stop_overdue_seconds
            )
        terminal_kind = next(
            (
                name
                for name in ("completed", "interrupted", "quality-blocked", "failure")
                if (run / (name + ".json")).is_file()
            ),
            None,
        )
        expected_events = manifest.get("configuration", {}).get("mille", {}).get(
            "accepted_tracks_per_batch"
        )
        return {
            "schema": STATUS_SCHEMA,
            "run_id": run_id,
            "state": state.value,
            "terminal_kind": terminal_kind,
            "geometry_activated": False,
            "processes": {
                "run_controller": worker,
                "eicrecon": eicrecon,
                "mille_collector": collector,
            },
            "receiver": {
                "ready": ready is not None,
                "connect_endpoint": None if ready is None else ready.get("connect_endpoint"),
                "bound_endpoint": None if ready is None else ready.get("bound_endpoint"),
                "protocol": None if ready is None else ready.get("protocol"),
                "payload_encoding": None if ready is None else ready.get("payload_encoding"),
                "timeframe_wire_schema_version": None
                if ready is None
                else ready.get("timeframe_wire_schema_version"),
                "event_header_podio_schema_version": None
                if ready is None
                else ready.get("event_header_podio_schema_version"),
                "raw_tracker_hit_podio_schema_version": None
                if ready is None
                else ready.get("raw_tracker_hit_podio_schema_version"),
            },
            "events": {
                "processed": processed,
                "expected": expected_events,
                "eos_received": eos is not None,
                "stream_id": None if eos is None else eos.get("stream_id"),
                "eos_sequence": None if eos is None else eos.get("eos_sequence"),
            },
            "root_output": {
                "status": root_status,
                "path": None if selected_root is None else str(selected_root),
                "bytes": None if selected_root is None else selected_root.stat().st_size,
            },
            "mille": {
                "status": mille_status,
                "collector_ready": (control / "mille-collector-ready.json").is_file(),
                "completed_batches": len(batch_markers),
                "selected_batch": (output / "selected-batch.json").is_file(),
            },
            "stop": {
                "requested": stop is not None,
                "request_id": None if stop is None else stop.get("request_id"),
                "waiting_seconds": stop_wait,
                "overdue": stop_overdue,
                "signal_sent": False,
            },
            "telemetry": {
                "receiver_ready_schema_valid": ready_schema_valid,
                "progress_schema_valid": progress_schema_valid,
                "source_eos_schema_valid": eos_schema_valid,
                "verifying_schema_valid": verifying_schema_valid,
            },
            "allowed_actions": {
                "start": state is RunState.CONFIGURED,
                "stop": state
                in (RunState.STARTING, RunState.RECEIVER_READY, RunState.RUNNING),
                "continuous_streaming": False,
                "interrupt": False,
            },
        }


class RunControlHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, controller, web_root=None):
        self.controller = controller
        self.web_root = Path(web_root or Path(__file__).with_name("web")).resolve()
        super().__init__(address, RunControlRequestHandler)


class RunControlRequestHandler(BaseHTTPRequestHandler):
    server_version = "TelescopeRunControl/1"

    def log_message(self, format, *args):
        sys.stderr.write("Run Control API: " + (format % args) + "\n")

    def _headers(self, content_type, length, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()

    def _json(self, value, status=200):
        payload = (json.dumps(value, indent=2, allow_nan=False) + "\n").encode()
        self._headers("application/json; charset=utf-8", len(payload), status)
        self.wfile.write(payload)

    def _error(self, error):
        self._json(
            {
                "schema": "telescope-run-control-api-error-v1",
                "error": error.code,
                "message": str(error),
            },
            error.status,
        )

    def _body(self, allow_empty=False):
        content_type = self.headers.get("Content-Type", "")
        length_text = self.headers.get("Content-Length")
        if length_text is None:
            if allow_empty:
                return {}
            raise APIError(411, "length_required", "Content-Lengthが必要です")
        try:
            length = int(length_text)
        except ValueError as error:
            raise APIError(400, "invalid_length", "Content-Lengthが不正です") from error
        if length == 0 and allow_empty:
            return {}
        if length < 1 or length > MAX_JSON_BYTES:
            raise APIError(413, "body_too_large", "JSON body sizeが範囲外です")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise APIError(415, "json_required", "application/jsonだけを受理します")
        try:
            value = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as error:
            raise APIError(400, "invalid_json", "JSONが不正です") from error
        if not isinstance(value, dict):
            raise APIError(400, "object_required", "JSON objectが必要です")
        return value

    def _run_id(self, encoded):
        return safe_run_id(unquote(encoded))

    def _static(self, path):
        names = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
        }
        selected = names.get(path)
        if selected is None:
            raise APIError(404, "not_found", "resourceが見つかりません")
        file_path = self.server.web_root / selected[0]
        if not file_path.is_file() or file_path.parent != self.server.web_root:
            raise APIError(404, "not_found", "GUI assetが見つかりません")
        payload = file_path.read_bytes()
        self._headers(selected[1], len(payload))
        self.wfile.write(payload)

    def do_GET(self):
        try:
            path = urlsplit(self.path).path
            if path == "/api/v1/health":
                self._json(
                    {
                        "schema": "telescope-run-control-health-v1",
                        "status": "ok",
                        "pid": os.getpid(),
                    }
                )
                return
            if path == "/api/v1/capabilities":
                self._json(self.server.controller.capabilities)
                return
            if path == "/api/v1/runs":
                self._json({"schema": "telescope-run-list-v1", "runs": self.server.controller.list_runs()})
                return
            match = re.fullmatch(r"/api/v1/runs/([^/]+)", path)
            if match:
                self._json(self.server.controller.status(self._run_id(match.group(1))))
                return
            match = re.fullmatch(r"/api/v1/runs/([^/]+)/sender-directive", path)
            if match:
                self._json(self.server.controller.sender_directive(self._run_id(match.group(1))))
                return
            if path.startswith("/api/"):
                raise APIError(404, "not_found", "API endpointが見つかりません")
            self._static(path)
        except APIError as error:
            self._error(error)
        except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError) as error:
            self._error(APIError(500, "internal_error", str(error)))

    def do_POST(self):
        try:
            path = urlsplit(self.path).path
            if path == "/api/v1/runs":
                body = self._body()
                configuration = body.get("configuration") if set(body) == {"configuration"} else body
                self._json(self.server.controller.configure(configuration), 201)
                return
            match = re.fullmatch(r"/api/v1/runs/([^/]+)/start", path)
            if match:
                body = self._body(allow_empty=True)
                if body:
                    raise APIError(400, "invalid_request", "startにparameterはありません")
                self._json(self.server.controller.start(self._run_id(match.group(1))), 202)
                return
            match = re.fullmatch(r"/api/v1/runs/([^/]+)/stop", path)
            if match:
                body = self._body()
                allowed = {"reason", "sender_will_send_eos"}
                if set(body) - allowed:
                    raise APIError(400, "invalid_request", "未知のstop parameterがあります")
                receipt = self.server.controller.request_stop(
                    self._run_id(match.group(1)),
                    body.get("reason"),
                    body.get("sender_will_send_eos"),
                )
                self._json(receipt, 202)
                return
            raise APIError(404, "not_found", "API endpointが見つかりません")
        except APIError as error:
            self._error(error)
        except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError) as error:
            self._error(APIError(500, "internal_error", str(error)))


def create_server(controller, host="127.0.0.1", port=8080, web_root=None):
    return RunControlHTTPServer((host, port), controller, web_root=web_root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="serve", choices=("serve",))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--stop-overdue-seconds", type=int, default=60)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="private trusted networkでのみnon-loopback bindを明示許可します",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be in 1..65535")
    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if not loopback and not args.allow_remote:
        parser.error("non-loopback bind requires --allow-remote and a trusted private network")
    controller = RunController(stop_overdue_seconds=args.stop_overdue_seconds)
    server = create_server(controller, args.host, args.port)
    print(f"Run Control API: http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # server_close() affects only HTTP clients. Detached DAQ supervisors
        # are deliberately neither signalled nor waited for here.
        server.server_close()


if __name__ == "__main__":
    main()

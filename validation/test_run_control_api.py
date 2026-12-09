"""Mock-only tests for the Web Run Control API and state reducer.

No test in this module starts EICrecon, ZeroMQ, ROOT, Pede, or a real DAQ
process.  Real receiver-first end-to-end coverage is intentionally kept in the
ACTS 47 container integration procedure documented for Run Control.
"""

import json
from pathlib import Path
import gc
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from calibration.run_control_api import (
    APIError,
    RunController,
    RunState,
    STATE_TRANSITIONS,
    create_server,
    derive_state,
)


class StateReducerMockTests(unittest.TestCase):
    def test_all_required_states_are_derived_from_durable_evidence(self):
        cases = (
            ({}, RunState.CONFIGURED),
            ({"starting": True}, RunState.STARTING),
            ({"receiver_ready": True}, RunState.RECEIVER_READY),
            ({"receiver_ready": True, "processed_events": 1}, RunState.RUNNING),
            ({"processed_events": 2, "stop_requested": True}, RunState.STOPPING),
            ({"stop_requested": True, "eos": True}, RunState.DRAINING),
            ({"eos": True, "verifying": True}, RunState.VERIFYING),
            ({"completed": True}, RunState.COMPLETED),
            ({"failed": True}, RunState.FAILED),
            ({"quality_blocked": True}, RunState.FAILED),
            ({"interrupted": True}, RunState.INTERRUPTED),
        )
        for evidence, expected in cases:
            with self.subTest(expected=expected):
                self.assertIs(derive_state(evidence), expected)

    def test_dead_detached_controller_cannot_look_healthy(self):
        evidence = {
            "controller_started": True,
            "controller_alive": False,
            "receiver_ready": True,
            "processed_events": 9,
        }
        self.assertIs(derive_state(evidence), RunState.FAILED)

    def test_state_machine_contains_only_declared_states(self):
        self.assertEqual(set(STATE_TRANSITIONS), set(RunState))
        self.assertEqual(STATE_TRANSITIONS[RunState.COMPLETED], ())
        self.assertIn(RunState.DRAINING, STATE_TRANSITIONS[RunState.STOPPING])
        self.assertIn(RunState.VERIFYING, STATE_TRANSITIONS[RunState.DRAINING])


class FakeProcess:
    def __init__(self, pid=4312):
        self.pid = pid
        self.release = threading.Event()
        self.terminate_calls = 0
        self.kill_calls = 0

    def wait(self):
        self.release.wait(5)
        return 0

    def terminate(self):
        self.terminate_calls += 1

    def kill(self):
        self.kill_calls += 1


class ControllerMockProcessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="run-control-api-")
        self.addCleanup(self.temporary.cleanup)
        self.repository = Path(self.temporary.name)
        (self.repository / "result").mkdir()
        self.run = self.repository / "result/beam-run-1"
        self.run.mkdir()
        (self.run / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": "beam-run-1",
                    "configuration": {
                        "mille": {"accepted_tracks_per_batch": 12},
                    },
                }
            )
        )
        (self.run / "control").mkdir()
        (self.run / "jobs").mkdir()
        self.process = FakeProcess()
        self.popen_calls = []

        def popen(command, **kwargs):
            self.popen_calls.append((command, kwargs))
            return self.process

        self.now_value = 1000.0
        self.controller = RunController(
            self.repository,
            popen_factory=popen,
            process_alive=lambda _pid: True,
            now=lambda: self.now_value,
            stop_overdue_seconds=30,
        )
        self.addCleanup(self._finish_fake_process)

    def _finish_fake_process(self):
        self.process.release.set()
        if not self.popen_calls:
            return
        exit_path = self.run / "operator/controller-worker-exit.json"
        deadline = time.monotonic() + 1
        while not exit_path.exists() and time.monotonic() < deadline:
            time.sleep(0.005)

    def publish_ready(self, **extra):
        value = {
            "schema": "telescope-run-receiver-ready-v1",
            "state": "receiver_ready",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "payload_encoding": "telescope-flatbuffers",
            "timeframe_wire_schema_version": 1,
            "event_header_podio_schema_version": 6,
            "raw_tracker_hit_podio_schema_version": 81100,
            **extra,
        }
        (self.run / "control/receiver-ready.json").write_text(json.dumps(value))

    def publish_eos(self, count=12):
        value = {
            "schema": "telescope-zmq-source-eos-v1",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "payload_encoding": "telescope-flatbuffers",
            "timeframe_wire_schema_version": 1,
            "event_header_podio_schema_version": 6,
            "raw_tracker_hit_podio_schema_version": 81100,
            "stream_id": 19,
            "eos_sequence": count,
            "data_messages_emitted": count,
        }
        (self.run / "control/source-eos.json").write_text(json.dumps(value))

    def test_start_uses_detached_session_and_never_adds_nevents(self):
        result = self.controller.start("beam-run-1")
        self.assertEqual(result["state"], RunState.STARTING.value)
        self.assertEqual(len(self.popen_calls), 1)
        command, options = self.popen_calls[0]
        self.assertTrue(options["start_new_session"])
        self.assertTrue(options["close_fds"])
        self.assertEqual(command[-3:], ["start", "--run", str(self.run.resolve())])
        self.assertFalse(any("jana:nevents" in item for item in command))
        worker = json.loads((self.run / "operator/controller-worker.json").read_text())
        self.assertTrue(worker["detached_session"])
        self.assertEqual(worker["pid"], self.process.pid)

    def test_stop_only_publishes_sender_coordination_and_is_idempotent(self):
        self.publish_ready(connect_endpoint="tcp://daq:5555")
        first = self.controller.request_stop("beam-run-1", "shift end", True)
        second = self.controller.request_stop("beam-run-1", "ignored duplicate", True)
        self.assertEqual(first, second)
        self.assertEqual(first["directive"], "STOP_AT_BATCH_BOUNDARY")
        self.assertTrue(first["eos_required"])
        self.assertFalse(first["process_signal_sent"])
        self.assertEqual(self.process.terminate_calls, 0)
        self.assertEqual(self.process.kill_calls, 0)
        status = self.controller.status("beam-run-1")
        self.assertEqual(status["state"], RunState.STOPPING.value)
        self.assertFalse(status["stop"]["signal_sent"])

    def test_stop_publish_race_reads_the_existing_immutable_receipt(self):
        self.publish_ready()
        def publish_winner(path, value):
            winner = dict(value, request_id="winning-api-instance")
            path.write_text(json.dumps(winner))
            raise FileExistsError(path)

        with patch("calibration.run_control_api.atomic_json", side_effect=publish_winner):
            result = self.controller.request_stop("beam-run-1", "operator", True)
        self.assertEqual(result["request_id"], "winning-api-instance")

    def test_stop_requires_explicit_external_sender_eos_confirmation(self):
        self.publish_ready()
        with self.assertRaisesRegex(APIError, "外部Sender"):
            self.controller.request_stop("beam-run-1", "operator stop", False)
        self.assertFalse((self.run / "operator/stop-request.json").exists())

    def test_stop_becomes_overdue_without_killing_the_run(self):
        self.publish_ready()
        self.controller.request_stop("beam-run-1", "operator stop", True)
        self.now_value = 1031.0
        status = self.controller.status("beam-run-1")
        self.assertTrue(status["stop"]["overdue"])
        self.assertEqual(status["state"], RunState.STOPPING.value)
        self.assertEqual(self.process.terminate_calls, 0)
        self.assertEqual(self.process.kill_calls, 0)

    def test_sender_directive_enforces_receiver_first_stop_and_closed_states(self):
        self.assertEqual(
            self.controller.sender_directive("beam-run-1")["action"],
            "WAIT_FOR_RECEIVER",
        )
        self.publish_ready()
        self.assertEqual(
            self.controller.sender_directive("beam-run-1")["action"], "CONTINUE"
        )
        self.controller.request_stop("beam-run-1", "operator stop", True)
        directive = self.controller.sender_directive("beam-run-1")
        self.assertEqual(directive["action"], "STOP_AT_BATCH_BOUNDARY")
        self.assertTrue(directive["eos_ack_required"])
        self.assertEqual(directive["expected_batch_events"], 12)
        self.publish_eos()
        closed = self.controller.sender_directive("beam-run-1")
        self.assertEqual(closed["action"], "RUN_CLOSED")
        self.assertTrue(closed["receiver_eos_observed"])

    def test_progress_and_verifying_states_require_named_schemas(self):
        self.publish_ready()
        progress = self.run / "control/source-progress.json"
        progress.write_text(json.dumps({"schema": "wrong", "data_messages_emitted": 4}))
        invalid = self.controller.status("beam-run-1")
        self.assertEqual(invalid["state"], RunState.RECEIVER_READY.value)
        self.assertFalse(invalid["telemetry"]["progress_schema_valid"])
        progress.write_text(json.dumps({
            "schema": "telescope-zmq-source-progress-v1",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "data_messages_emitted": 4,
        }))
        running = self.controller.status("beam-run-1")
        self.assertEqual(running["state"], RunState.RUNNING.value)
        self.assertEqual(running["events"]["processed"], 4)
        self.publish_eos(count=4)
        (self.run / "verifying.json").write_text(json.dumps({
            "schema": "telescope-run-verifying-v1",
            "run_id": "beam-run-1",
            "state": "VERIFYING",
        }))
        self.assertEqual(
            self.controller.status("beam-run-1")["state"], RunState.VERIFYING.value
        )

    def test_ready_and_eos_require_schema_run_and_count_consistency(self):
        ready = self.run / "control/receiver-ready.json"
        ready.write_text(json.dumps({
            "schema": "wrong",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "state": "receiver_ready",
        }))
        invalid_ready = self.controller.status("beam-run-1")
        self.assertFalse(invalid_ready["receiver"]["ready"])
        self.assertFalse(invalid_ready["telemetry"]["receiver_ready_schema_valid"])
        ready.write_text(json.dumps({
            "schema": "telescope-run-receiver-ready-v1",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "state": "receiver_ready",
            "payload_encoding": "telescope-flatbuffers",
            "timeframe_wire_schema_version": 1,
            "event_header_podio_schema_version": 6,
            "raw_tracker_hit_podio_schema_version": 81100,
        }))
        valid_ready = self.controller.status("beam-run-1")
        self.assertTrue(valid_ready["receiver"]["ready"])
        self.assertEqual(valid_ready["receiver"]["event_header_podio_schema_version"], 6)
        eos = self.run / "control/source-eos.json"
        eos.write_text(json.dumps({
            "schema": "telescope-zmq-source-eos-v1",
            "run_id": "beam-run-1",
            "protocol": "ack-v3",
            "payload_encoding": "telescope-flatbuffers",
            "timeframe_wire_schema_version": 1,
            "event_header_podio_schema_version": 6,
            "raw_tracker_hit_podio_schema_version": 81100,
            "eos_sequence": 4,
            "data_messages_emitted": 3,
        }))
        invalid_eos = self.controller.status("beam-run-1")
        self.assertFalse(invalid_eos["events"]["eos_received"])
        self.assertFalse(invalid_eos["telemetry"]["source_eos_schema_valid"])

    def test_http_server_close_never_terminates_detached_daq_process(self):
        self.controller.start("beam-run-1")
        # The API/controller object has no ownership operation that terminates
        # its detached child.  Dropping the service-side reference (analogous
        # to closing/restarting the GUI service) therefore sends no signal.
        controller = self.controller
        self.controller = None
        del controller
        gc.collect()
        self.assertEqual(self.process.terminate_calls, 0)
        self.assertEqual(self.process.kill_calls, 0)

    def test_duplicate_start_and_path_traversal_are_rejected(self):
        self.controller.start("beam-run-1")
        with self.assertRaises(APIError) as duplicate:
            self.controller.start("beam-run-1")
        self.assertEqual(duplicate.exception.status, 409)
        with self.assertRaises(APIError) as traversal:
            self.controller.status("../beam-run-1")
        self.assertEqual(traversal.exception.status, 400)


class FakeHTTPController:
    capabilities = {"schema": "capabilities", "continuous_streaming": False}

    def __init__(self):
        self.calls = []

    def list_runs(self):
        return [{"run_id": "run-1", "state": "CONFIGURED"}]

    def status(self, run_id):
        self.calls.append(("status", run_id))
        return {"run_id": run_id, "state": "CONFIGURED"}

    def configure(self, configuration):
        self.calls.append(("configure", configuration))
        return {"run_id": configuration["run_id"], "state": "CONFIGURED"}

    def start(self, run_id):
        self.calls.append(("start", run_id))
        return {"run_id": run_id, "state": "STARTING"}

    def request_stop(self, run_id, reason, sender_will_send_eos):
        self.calls.append(("stop", run_id, reason, sender_will_send_eos))
        return {"run_id": run_id, "directive": "STOP_AT_BATCH_BOUNDARY"}

    def sender_directive(self, run_id):
        self.calls.append(("sender", run_id))
        return {"run_id": run_id, "action": "CONTINUE"}


class HTTPMockTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="run-control-http-")
        self.addCleanup(self.temporary.cleanup)
        web = Path(self.temporary.name)
        (web / "index.html").write_text("<!doctype html><title>DAQ Console</title>")
        (web / "app.js").write_text("document.body.dataset.ready = 'true';")
        (web / "styles.css").write_text("body { color: white; }")
        self.controller = FakeHTTPController()
        try:
            self.server = create_server(self.controller, "127.0.0.1", 0, web)
        except PermissionError:
            self.skipTest("local test sandbox does not permit loopback sockets")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def request_json(self, path, value=None):
        if value is None:
            request = Request(self.base + path)
        else:
            request = Request(
                self.base + path,
                data=json.dumps(value).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        with urlopen(request, timeout=2) as response:
            return response.status, json.load(response), response.headers

    def test_health_capabilities_list_and_static_gui(self):
        status, health, headers = self.request_json("/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        _, capabilities, _ = self.request_json("/api/v1/capabilities")
        self.assertFalse(capabilities["continuous_streaming"])
        _, runs, _ = self.request_json("/api/v1/runs")
        self.assertEqual(runs["runs"][0]["state"], "CONFIGURED")
        with urlopen(self.base + "/", timeout=2) as response:
            self.assertIn(b"DAQ Console", response.read())

    def test_configure_start_stop_and_sender_directive_routes(self):
        configuration = {"run_id": "new-run", "schema": "fixture"}
        status, configured, _ = self.request_json("/api/v1/runs", configuration)
        self.assertEqual(status, 201)
        self.assertEqual(configured["state"], "CONFIGURED")
        status, started, _ = self.request_json("/api/v1/runs/new-run/start", {})
        self.assertEqual(status, 202)
        self.assertEqual(started["state"], "STARTING")
        status, receipt, _ = self.request_json(
            "/api/v1/runs/new-run/stop",
            {"reason": "operator request", "sender_will_send_eos": True},
        )
        self.assertEqual(status, 202)
        self.assertEqual(receipt["directive"], "STOP_AT_BATCH_BOUNDARY")
        _, directive, _ = self.request_json(
            "/api/v1/runs/new-run/sender-directive"
        )
        self.assertEqual(directive["action"], "CONTINUE")

    def test_encoded_path_traversal_is_rejected_before_controller(self):
        with self.assertRaises(HTTPError) as observed:
            self.request_json("/api/v1/runs/%2e%2e")
        self.assertEqual(observed.exception.code, 400)

    def test_non_json_mutation_is_rejected(self):
        request = Request(
            self.base + "/api/v1/runs",
            data=b"run_id=bad",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as observed:
            urlopen(request, timeout=2)
        self.assertEqual(observed.exception.code, 415)


if __name__ == "__main__":
    unittest.main()

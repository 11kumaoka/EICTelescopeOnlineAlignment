"""Structural tests for the receiver-first Phase-1 Run Control.

These tests use no detector simulation and make no physics claim.  The real
EICrecon/ZeroMQ/ROOT integration remains an explicit end-to-end test.
"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from calibration import run_control


class RunControlFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="receiver-run-control-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def configuration(self):
        return {
            "schema": run_control.CONFIG_SCHEMA,
            "run_id": "beam-run-0001",
            "build": "build/streaming_integration",
            "receiver": {
                "protocol": "ack-v3",
                "bind_endpoint": "tcp://0.0.0.0:5555",
                "advertised_endpoint": "tcp://eicrecon:5555",
                "poll_timeout_ms": 250,
                "startup_timeout_ms": 30000,
                "finalization_timeout_ms": 60000,
                "max_payload_bytes": 67108864,
                "high_water_mark": 10,
            },
            "reconstruction": {
                "geometry": "geometry.xml",
                "alignment_config": "alignment.json",
                "threads": 1,
                "chi2_cut": 1000.0,
                "expected_run_number": 7,
            },
            "mille": {
                "accepted_tracks_per_batch": 5,
                "expected_batches": 1,
                "expected_data_id": "a" * 64,
                "data_reuse_policy": run_control.DATA_REUSE_POLICY,
            },
            "post_eos": {
                "action": "verify_only",
                "correction_index": 0,
                "maximum_corrections": 1,
            },
        }

    def manifest(self):
        value = run_control.validate_configuration(self.configuration())
        output = self.root / "output"
        control = self.root / "control"
        output.mkdir(exist_ok=True)
        control.mkdir(exist_ok=True)
        return {
            "run_id": value["run_id"],
            "configuration": value,
            "build_dir": str(self.root / "build"),
            "input": {
                "geometry": {"path": str(self.root / "geometry.xml"), "sha256": "b" * 64},
                "alignment_config": {"path": str(self.root / "alignment.json"), "sha256": "c" * 64},
            },
            "geometry_id": "b" * 64,
            "configuration_id": "c" * 64,
            "expected_data_id": "a" * 64,
            "mille_stream_id": 19,
        }, output, control


class ConfigurationTests(RunControlFixture):
    def test_accepts_minimal_safe_contract_and_populates_defaults(self):
        value = self.configuration()
        for key in ("poll_timeout_ms", "startup_timeout_ms", "finalization_timeout_ms",
                    "max_payload_bytes", "high_water_mark"):
            del value["receiver"][key]
        del value["post_eos"]["action"]
        checked = run_control.validate_configuration(value)
        self.assertEqual(checked["receiver"]["poll_timeout_ms"], 250)
        self.assertEqual(checked["post_eos"]["action"], "verify_only")
        self.assertEqual(checked["reconstruction"]["threads"], 1)

    def test_rejects_unknown_keys_protocol_threads_and_batch_count(self):
        mutations = (
            lambda value: value.update(unknown=True),
            lambda value: value["receiver"].update(protocol="v2"),
            lambda value: value["reconstruction"].update(threads=4),
            lambda value: value["mille"].update(expected_batches=2),
            lambda value: value["mille"].update(expected_data_id="provisional"),
            lambda value: value["post_eos"].update(maximum_corrections=2),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                value = self.configuration()
                mutate(value)
                with self.assertRaises(ValueError):
                    run_control.validate_configuration(value)

    def test_rejects_publicly_ambiguous_or_mismatched_endpoints(self):
        for bind, advertised in (
            ("tcp://*:5555", "tcp://eicrecon:5555"),
            ("tcp://0.0.0.0:*", "tcp://eicrecon:5555"),
            ("tcp://0.0.0.0:5555", "tcp://eicrecon:5556"),
            ("udp://0.0.0.0:5555", "udp://eicrecon:5555"),
        ):
            value = self.configuration()
            value["receiver"].update(bind_endpoint=bind, advertised_endpoint=advertised)
            with self.assertRaises(ValueError):
                run_control.validate_configuration(value)

    def test_configure_snapshots_inputs_and_never_activates_geometry(self):
        repository = self.root / "repository"
        repository.mkdir()
        (repository / "result").mkdir()
        build = repository / "build/streaming_integration"
        build.mkdir(parents=True)
        geometry = repository / "geometry.xml"
        geometry.write_text("<geometry/>\n")
        alignment = repository / "alignment.json"
        alignment.write_text('{"parameters": []}\n')
        config = repository / "run.json"
        value = self.configuration()
        config.write_text(json.dumps(value))
        fake_build = {"files": {}, "ldd": {}, "head": "simulated"}
        with patch.object(run_control, "REPO", repository), \
             patch.object(run_control, "selected_mode", return_value=("l1_y", {})), \
             patch.object(run_control, "_streaming_build_identity", return_value=fake_build), \
             patch.object(run_control, "source_identity", return_value={"source": "hash"}):
            run = run_control.configure(repository / "result/run-1", config)
        manifest = json.loads((run / "manifest.json").read_text())
        self.assertEqual((run / "input/geometry.xml").read_text(), "<geometry/>\n")
        self.assertEqual(manifest["geometry_id"], hashlib.sha256(b"<geometry/>\n").hexdigest())
        self.assertFalse(manifest["geometry_activated"])
        self.assertTrue((run / "input/complete.json").is_file())
        self.assertTrue((run / "manifest.seal.json").is_file())


class CommandContractTests(RunControlFixture):
    def test_payload_compatibility_requires_supported_wire_and_podio_versions(self):
        receipt = {
            "payload_encoding": run_control.PAYLOAD_ENCODING,
            "timeframe_wire_schema_version": run_control.TIMEFRAME_WIRE_SCHEMA_VERSION,
            "event_header_podio_schema_version": 3,
            "raw_tracker_hit_podio_schema_version": 2,
        }
        self.assertEqual(run_control._payload_compatibility(receipt), receipt)
        for key, invalid in (
            ("payload_encoding", "other"),
            ("timeframe_wire_schema_version", 2),
            ("event_header_podio_schema_version", True),
            ("raw_tracker_hit_podio_schema_version", 0),
        ):
            with self.subTest(key=key, invalid=invalid):
                changed = dict(receipt)
                changed[key] = invalid
                with self.assertRaises(RuntimeError):
                    run_control._payload_compatibility(changed)

    def test_eicrecon_command_is_eos_terminated_and_publishes_receipts(self):
        manifest, output, control = self.manifest()
        command = list(map(str, run_control._eicrecon_command(
            manifest, output, control, "d" * 64, "tcp://127.0.0.1:42000")))
        self.assertFalse(any(item.startswith("-Pjana:nevents=") for item in command))
        self.assertIn("TelescopeStreaming", next(item for item in command if item.startswith("-Pplugins=")))
        self.assertIn(f"-Ptelescope_zmq_source:ready_file={control / 'source-ready.json'}", command)
        self.assertIn(f"-Ptelescope_zmq_source:eos_file={control / 'source-eos.json'}", command)
        self.assertIn(
            f"-Ptelescope_zmq_source:progress_file={control / 'source-progress.json'}",
            command,
        )
        self.assertIn("-Ptelescope_zmq_source:progress_interval_events=10", command)
        self.assertEqual(command[-1], "telescope-zmq-ack:tcp://0.0.0.0:5555")
        self.assertEqual(command.count("-Pnthreads=1"), 1)

    def test_verifying_boundary_is_an_immutable_explicit_receipt(self):
        manifest, _, _ = self.manifest()
        source_eos = {"eos_sequence": 5, "data_messages_emitted": 5}
        receipt = run_control._publish_verifying(
            self.root, manifest, "d" * 64, source_eos
        )
        self.assertEqual(receipt["schema"], run_control.VERIFYING_SCHEMA)
        self.assertEqual(receipt["state"], "VERIFYING")
        self.assertEqual(receipt["run_id"], "beam-run-0001")
        self.assertEqual(receipt["eos_sequence"], 5)
        self.assertEqual(
            json.loads((self.root / "verifying.json").read_text()), receipt
        )

    def test_collector_waits_indefinitely_only_under_supervisor(self):
        manifest, output, control = self.manifest()
        command = list(map(str, run_control._collector_command(manifest, output, control, "d" * 64)))
        index = command.index("--maximum-consecutive-timeouts")
        self.assertEqual(command[index + 1], "0")
        self.assertEqual(command[command.index("--expected-batches") + 1], "1")
        self.assertEqual(command[command.index("--data-id") + 1], "a" * 64)


class PersistedDataIdentityTests(RunControlFixture):
    def test_root_readback_uses_run_event_and_exact_raw_hit_fields(self):
        class Header:
            def __init__(self, event): self.event = event
            def getRunNumber(self): return 7
            def getEventNumber(self): return self.event

        class Hit:
            def __init__(self, cell, charge, stamp):
                self.cell, self.charge, self.stamp = cell, charge, stamp
            def getCellID(self): return self.cell
            def getCharge(self): return self.charge
            def getTimeStamp(self): return self.stamp

        class Frame:
            def __init__(self, event, hits): self.event, self.hits = event, hits
            def getAvailableCollections(self): return ("EventHeader", "TelescopeChannels")
            def get(self, name):
                return [Header(self.event)] if name == "EventHeader" else self.hits

        frames = [Frame(10, [Hit(1, 2, 3), Hit(4, -5, 6)]), Frame(11, [])]
        root_module = types.ModuleType("ROOT")
        podio_module = types.ModuleType("podio")
        podio_module.reading = types.SimpleNamespace(
            get_reader=lambda _: types.SimpleNamespace(get=lambda _: frames))
        with patch.dict(sys.modules, {"ROOT": root_module, "podio": podio_module}):
            observed = run_control._read_root_identity(self.root / "reco.root", 7)
        payload = [(10, [(1, 2, 3), (4, -5, 6)]), (11, [])]
        payload_sha = run_control.channel_digest(payload)
        expected = hashlib.sha256(json.dumps({
            "event_identities": [
                {"run_number": 7, "event_number": 10},
                {"run_number": 7, "event_number": 11}],
            "selected_channel_payload_sha256": payload_sha},
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(observed["channel_payload_sha256"], payload_sha)
        self.assertEqual(observed["data_id"], expected)
        self.assertEqual(observed["events"][0]["event_number"], 10)

    def test_root_readback_rejects_wrong_run_number(self):
        header = types.SimpleNamespace(getRunNumber=lambda: 8, getEventNumber=lambda: 1)
        frame = types.SimpleNamespace(
            getAvailableCollections=lambda: ("EventHeader", "TelescopeChannels"),
            get=lambda name: [header] if name == "EventHeader" else [])
        root_module = types.ModuleType("ROOT")
        podio_module = types.ModuleType("podio")
        podio_module.reading = types.SimpleNamespace(
            get_reader=lambda _: types.SimpleNamespace(get=lambda _: [frame]))
        with patch.dict(sys.modules, {"ROOT": root_module, "podio": podio_module}):
            with self.assertRaisesRegex(RuntimeError, "run番号"):
                run_control._read_root_identity(self.root / "reco.root", 7)


class StatusTests(RunControlFixture):
    def test_status_never_interprets_ready_as_completed(self):
        repository = self.root / "repository"
        run = repository / "result/run"
        (run / "control").mkdir(parents=True)
        (run / "jobs").mkdir()
        (run / "manifest.json").write_text(json.dumps({"run_id": "run"}))
        compatibility = {
            "payload_encoding": run_control.PAYLOAD_ENCODING,
            "timeframe_wire_schema_version": run_control.TIMEFRAME_WIRE_SCHEMA_VERSION,
            "event_header_podio_schema_version": 3,
            "raw_tracker_hit_podio_schema_version": 2,
        }
        (run / "control/receiver-ready.json").write_text(json.dumps({
            "protocol": run_control.PROTOCOL,
            "connect_endpoint": "tcp://sender.example:5555",
            "bound_endpoint": "tcp://0.0.0.0:5555",
            **compatibility,
        }))
        with patch.object(run_control, "REPO", repository):
            value = run_control.status(run)
        self.assertEqual(value["state"], "receiver_ready")
        self.assertFalse(value["geometry_activated"])
        for key, expected in compatibility.items():
            self.assertEqual(value["receiver"][key], expected)

    def test_eos_is_draining_not_completed(self):
        repository = self.root / "repository"
        run = repository / "result/run"
        (run / "control").mkdir(parents=True)
        (run / "jobs").mkdir()
        (run / "manifest.json").write_text(json.dumps({"run_id": "run"}))
        (run / "control/source-eos.json").write_text("{}")
        with patch.object(run_control, "REPO", repository):
            value = run_control.status(run)
        self.assertEqual(value["state"], "draining")

    def test_quality_blocked_is_an_explicit_terminal_state(self):
        repository = self.root / "repository"
        run = repository / "result/run"
        (run / "control").mkdir(parents=True)
        (run / "jobs").mkdir()
        (run / "manifest.json").write_text(json.dumps({"run_id": "run"}))
        receipt = {
            "schema": run_control.FINAL_SCHEMA,
            "status": "quality_blocked",
            "run_id": "run",
            "geometry_activated": False,
        }
        (run / "quality-blocked.json").write_text(json.dumps(receipt))
        with patch.object(run_control, "REPO", repository):
            value = run_control.status(run)
        self.assertEqual(value, receipt)


if __name__ == "__main__":
    unittest.main()

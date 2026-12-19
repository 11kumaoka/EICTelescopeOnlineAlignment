"""Start guards, receiver identity, lifecycle failure and receipt tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from calibration import mosaix_run_control as rc


class StartTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        cfg = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
        cfg["output_directory"] = str(self.root)
        source = self.root / "input.json"
        rc._save(source, cfg)
        self.state = rc.configure(source)
        self.run = self.root / self.state["run_id"]
        self.manifest = self.state.pop("manifest")

    def reject(self):
        with self.assertRaises((ValueError, FileExistsError)):
            rc.start(self.root, self.run.name)
        self.assertFalse((self.run / "eicrecon.log").exists())

    def test_geometry_corruption(self):
        (self.run / "geometry.xml").write_bytes(b"broken")
        self.reject()

    def test_existing_output(self):
        output = self.run / "reconstructed.root"
        output.write_bytes(b"keep")
        self.reject()
        self.assertEqual(output.read_bytes(), b"keep")

    def test_inconsistent_resolved_settings(self):
        for key, value in (("mosaix_seed_tracks", 0), ("MosaixMille:versioned", 0),
                           ("MosaixTimeframeSplitter:min_track_hits", 7),
                           ("telescope_zmq_source:run_number", 0)):
            with self.subTest(key=key):
                frozen = json.loads(json.dumps(self.manifest))
                frozen["parameters"][key] = value
                rc._save(self.run / "manifest.json", frozen)
                self.state["manifest_sha256"] = rc._digest(self.run / "manifest.json")
                rc._save(self.run / "state.json", self.state)
                self.reject()

    def test_missing_supervisor(self):
        self.state["state"] = "running"
        rc._save(self.run / "state.json", self.state)
        result = rc.status(self.root, self.run.name)
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["reason"], "supervisor_lost")
        self.reject()

    def test_reused_pid(self):
        self.state.update(state="running", namespace={}, supervisor=dict(pid=1, start_ticks=2),
                          receiver=dict(pid=2, start_ticks=3))
        with patch.object(rc, "_namespace", return_value={}), patch.object(
                rc, "_process", return_value=dict(pid=1, start_ticks=2)), patch.object(Path, "exists", return_value=True):
            rc._observe(self.state)
        self.assertEqual(self.state["state"], "incomplete")
        self.assertFalse(self.state["identity_verified"])

    def test_other_container(self):
        self.state.update(state="running", namespace={"host": "elsewhere"})
        with patch.object(rc, "_namespace", return_value={}), patch.object(rc, "_process") as lookup:
            rc._observe(self.state)
        lookup.assert_not_called()
        self.assertFalse(self.state["identity_verified"])

    def test_missing_executable(self):
        with patch.object(rc, "_process", return_value={}), patch.object(rc, "_namespace", return_value={}), \
                patch.object(rc, "_environment", return_value={"eicrecon": None}), \
                patch("calibration.reconstruction.operations.environment", return_value={}):
            with (self.run / "eicrecon.log").open("xb") as log:
                result = rc._supervise(self.run, self.state, self.manifest, log)
        self.assertEqual(result["state"], "failed")
        self.assertIsNone(result["exit_code"])
        self.assertEqual(rc._read(self.run / "termination.json")["reason"], "launch_failed")

    def test_invalid_receipts(self):
        self.state.update(endpoint="tcp://127.0.0.1:5555", receiver={"pid": 87})
        common = dict(protocol="ack-v3", flatbuffer_identifier="MXTF", payload_encoding="mxtf-flatbuffers",
                      pid=87, run_id=self.run.name, bound_endpoint=self.state["endpoint"])
        for name, fields in (("ready", dict(run_number=99)),
                             ("eos", dict(eos_sequence=3, data_messages_emitted=2))):
            rc._save(self.run / (name + ".json"),
                     dict(common, **fields, schema=f"telescope-zmq-source-{name}-v1"))
            with self.assertRaises(ValueError):
                rc._receipt(self.run, self.state, name)

    def test_exit_zero_without_eos(self):
        from unittest.mock import MagicMock
        child = MagicMock(pid=77)
        child.poll.return_value = child.wait.return_value = 0
        child.__enter__.return_value = child
        self.state.update(endpoint=self.manifest["config"]["endpoint"])
        rc._save(self.run / "ready.json", dict(
            schema="telescope-zmq-source-ready-v1", pid=77, run_id=self.run.name,
            run_number=self.state["run_number"], bound_endpoint=self.state["endpoint"],
            protocol="ack-v3", flatbuffer_identifier="MXTF", payload_encoding="mxtf-flatbuffers"))
        with patch.object(rc, "_process", return_value={"pid": 77}), patch.object(rc, "_namespace", return_value={}), \
                patch.object(rc, "_environment", return_value={"eicrecon": "/test/eicrecon"}), \
                patch("calibration.reconstruction.operations.environment", return_value={}), \
                patch.object(rc.subprocess, "Popen", return_value=child):
            rc._save(self.run / "environment.json", {"eicrecon": "/test/eicrecon"})
            with (self.run / "eicrecon.log").open("xb") as log:
                result = rc._supervise(self.run, self.state, self.manifest, log)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["reason"], "missing_or_invalid_eos")
        self.assertFalse((self.run / "eos.json").exists())

    def test_completed_requires_evidence(self):
        self.state.update(state="completed", exit_code=0)
        rc._save(self.run / "state.json", self.state)
        with self.assertRaises(ValueError):
            rc.status(self.root, self.run.name)

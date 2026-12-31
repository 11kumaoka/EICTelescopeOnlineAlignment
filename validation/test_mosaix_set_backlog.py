"""Exercise the acquisition/Coordinator boundary without a DAQ or EIC installation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from calibration import mosaix_run as launcher, mosaix_run_control as rc
from calibration.alignment import set_runner as runner
from calibration.alignment.set_intervals import intervals, read
from calibration.alignment.set_outputs import verify
from research_common import REPO
from validation import test_mosaix_set_runner as fixtures
from validation.test_mosaix_wire_segments import SegmentedWire


class InputTests(unittest.TestCase):
    def prepare(self, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        opts = launcher.arguments(["--config", str(REPO/"configs/run93.json"), *args])
        config, workflow, docker = launcher.prepare(opts, root)
        saved = rc.configure(root/"run.json")
        run = root/"runs"/saved["run_id"]
        rc._validate_frozen(run, saved)
        return run, saved["manifest"]["parameters"], docker, launcher.commands(root, run, config, workflow)

    def test_external_ack_v3_needs_only_local_receiver(self):
        run, params, ports, cmd = self.prepare("--direct-mxtf")
        self.assertFalse((run/"builder").exists())
        self.assertEqual(ports, ["--mxtf-port", "5556"])
        self.assertIsNone(cmd["builder_args"])
        self.assertIsNone(cmd["replay_args"])
        self.assertIn("--release-wire", cmd["worker_args"])
        self.assertNotIn("MosaixMonitoring:acquisitionLog", params)
        self.assertNotIn("MosaixMille:acquisitionLog", params)
        self.assertEqual(params["telescope_zmq_source:replay_directory"], str(run/"received"))
        self.assertEqual(params["telescope_zmq_source:wire_segment_tfs"], 1024)
        self.assertEqual(params["telescope_zmq_source:advertised_endpoint"], "tcp://127.0.0.1:5556")
        self.assertNotIn("telescope_zmq_source:replay_directory",
                         self.prepare("--direct-mxtf", "--no-sets")[1])

    def test_legacy_sender_is_not_the_buffer_owner(self):
        run, params, _, cmd = self.prepare("--live", "--wire-segment-tfs", "37", "--set-seconds", "1")
        self.assertEqual(params["telescope_zmq_source:wire_segment_tfs"], 37)
        self.assertEqual(params["MosaixMonitoring:acquisitionLog"], str(run/"builder/acquisition.jsonl"))
        self.assertNotIn("--profile-stream", cmd["builder_args"])
        self.assertIn("--release-wire", cmd["worker_args"])
        for args in (("--debug",), ("--wire-segment-tfs", "0")):
            _, params, _, cmd = self.prepare("--direct-mxtf", *args)
            self.assertEqual(params["telescope_zmq_source:wire_segment_tfs"], 0)
            self.assertNotIn("--release-wire", cmd["worker_args"])
        for args in (("--live",), ("--input", "unused"), ("--set-seconds", "2"), ("--wire-segment-tfs", "-1")):
            with self.assertRaises(ValueError):
                self.prepare("--direct-mxtf", *args)


class BacklogTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.SetTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.run = run = fixture.source
        fixture.rows([2, 3, 0, 2, 1, 0])
        path = run/"manifest.json"
        manifest = read(path)
        manifest["config"].update(input_mode="direct-mxtf", wire_segment_tfs=2)
        path.write_text(json.dumps(manifest))
        self.lines = (run/"builder/wire.jsonl").read_text().splitlines(True)[:6]
        shutil.rmtree(run/"builder")  # private fixture, no sender-side logs remain
        folder = run/"received"
        folder.mkdir()
        with SegmentedWire(folder, 2) as writer:
            for line in self.lines:
                writer.write(line)
        self.root = run/"set_alignment"
        self.parts = folder/"wire"
        self.fixture = fixture
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(runner.set_replay, "replay", fixture.replay))
        stack.enter_context(patch.object(runner.set_fit, "fit_set", return_value=fixture.fit()))

    def test_read_ahead_gap_and_end_drain(self):
        coord = runner.Coordinator(self.run, self.run, tracks=2, jobs=2)
        initial, gap, released, allow_first, allow_second, tail = [threading.Event() for _ in range(6)]
        write = coord.write_backlog
        def publish(s):
            write(s)
            if s["queued_sets"] == 2 and s["active_sets"] == 2:
                initial.set()
            if s["completed_sets"] == 1 and s["contiguous_tf"] == 0:
                gap.set()
            if s["released_bytes"] and s["active_sets"] > 0:
                released.set()
        coord.write_backlog = publish
        def replay(*args, **kw):
            gate = (allow_first, allow_second, tail, tail)[kw["set_id"]]
            self.assertTrue(gate.wait(10))
            return self.fixture.replay(*args, **kw)
        with patch.object(runner.set_replay, "replay", replay), ThreadPoolExecutor(1) as exe:
            future = exe.submit(coord.process, release_wire=True)
            try:
                self.assertTrue(initial.wait(6))
                first = read(self.root/"backlog.json")
                self.assertEqual((first["pending_tf"], first["acquired_tf"]), (6, 6))
                self.assertGreater(first["oldest_wait_s"], 0)
                allow_second.set()
                self.assertTrue(gap.wait(6))
                self.assertEqual(read(self.root/"backlog.json")["finalized_tf"], 1)
                self.assertEqual(len(list(self.parts.glob("*.jsonl"))), 3)
                allow_first.set()
                self.assertTrue(released.wait(6))
                self.assertEqual(len(list(self.parts.glob("*.jsonl"))), 2)
            finally:
                for e in (allow_first, allow_second, tail):
                    e.set()
            final = future.result()
        self.assertEqual([r["selected"] for r in final["sets"]], [2, 3, 2, 1])
        self.assertTrue(all(r["first_window"] is r["last_window"] is None for r in final["sets"]))
        self.assertEqual(final["sets"][-1]["status"], "INCOMPLETE")
        self.assertEqual(verify(self.run, self.run)["timeframes"], 6)
        q = read(self.root/"backlog.json")
        self.assertEqual((q["peak_queued_sets"], q["completed_sets"], q["contiguous_tf"]), (2, 4, 6))
        self.assertEqual((q["pending_tf"], q["buffered_bytes"], q["active_sets"], q["queued_sets"]), (0,)*4)
        self.assertEqual(q["released_bytes"], len("".join(self.lines)))
        self.assertFalse(list(self.parts.glob("*.jsonl")))

    def test_corrupt_published_root_prevents_release(self):
        coord = runner.Coordinator(self.run, self.run, tracks=2, jobs=1)
        worker = coord.worker
        def corrupt(row):
            worker(row)
            (self.root/"set-000000/reconstructed.root").write_bytes(b"tampered")
        coord.worker = corrupt
        with self.assertRaisesRegex(ValueError, "Unverified set output"):
            coord.process(release_wire=True)
        self.assertEqual(read(self.root/"backlog.json")["state"], "FAILED")
        self.assertEqual(len(list(self.parts.glob("*.jsonl"))), 3)

    def test_no_guessed_time_or_cleanup_of_archive(self):
        with self.assertRaisesRegex(ValueError, "acquisition offsets"):
            list(intervals(self.run, seconds=.1))
        other = runner.Coordinator(self.run, self.fixture.output, tracks=2)
        with self.assertRaisesRegex(ValueError, "in-place"):
            other.process(release_wire=True)
        other.process()
        self.assertEqual(len(list(self.parts.glob("*.jsonl"))), 3)

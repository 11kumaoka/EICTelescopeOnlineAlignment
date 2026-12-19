from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from calibration import mosaix_run_control as rc


class StopTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.run = self.root / ("run-42-" + "a"*32)
        self.run.mkdir()
        (self.run / "admission.lock").touch()
        self.state = dict(state="running", identity_verified=True, receiver=dict(pid=21))
        self.boundary = dict(run_id=self.run.name, pid=21, reason="operator_stop", accepted=2,
                             stream_id=7, external_eos_received=False)
        rc._save(self.run / "input_end.json", dict(pid=21, emitted=2))
        rc._save(self.run / "drained.json", dict(pid=21, finished=2, monotonic_ns=100))

    def submit(self, seconds=60):
        return rc.stop(self.root, self.run.name, drain_timeout=seconds)

    def close(self):
        rc._save(self.run / "boundary.json", self.boundary)
        return rc._boundary(self.run, self.state)

    def test_concurrent_requests_publish_once(self):
        with patch.object(rc, "status", return_value=self.state), ThreadPoolExecutor(4) as pool:
            replies = list(pool.map(self.submit, range(1, 5)))
        self.assertEqual(sum(not r["duplicate"] for r in replies), 1)
        self.assertEqual(len({r["deadline_ns"] for r in replies}), 1)
        self.assertFalse((self.run / "eos.json").exists())

    def test_unverified_process_rejected(self):
        self.state["identity_verified"] = False
        with patch.object(rc, "status", return_value=self.state), self.assertRaises(ValueError):
            self.submit()
        self.assertFalse((self.run / "stop.json").exists())

    def test_external_eos_wins(self):
        self.boundary.update(reason="external_eos", external_eos_received=True)
        rc._save(self.run / "boundary.json", self.boundary)
        with patch.object(rc, "status", return_value=self.state):
            self.assertFalse(self.submit()["accepted"])
        self.assertFalse((self.run / "stop.json").exists())

    def test_invalid_deadline(self):
        for timeout in [0, -1, float("nan"), float("inf"), True]:
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.submit(timeout)

    def test_acknowledged_run_no_eos(self):
        with patch.object(rc, "status", return_value=self.state):
            self.submit()
        self.assertEqual(self.close()["accepted"], 2)

    def test_missing_stop_denied(self):
        with self.assertRaises(ValueError):
            self.close()

    def test_inconsistent_counts(self):
        with patch.object(rc, "status", return_value=self.state):
            self.submit()
        rc._save(self.run / "drained.json", dict(pid=21, finished=1))
        with self.assertRaisesRegex(ValueError, "drained"):
            self.close()

    def test_timeout_does_not_kill(self):
        rc._save(self.run / "stop.json", dict(requested_at="test", deadline_ns=99))
        child = Mock()
        child.poll.side_effect = [None, 0]
        rc._watch_drain(self.run, self.state, child)
        self.assertTrue(self.state["drain_timed_out"])
        self.assertEqual(self.state["phase"], "drain_timeout")
        child.kill.assert_not_called()
        child.terminate.assert_not_called()

    def test_late_verification_is_not_late_drain(self):
        rc._save(self.run / "stop.json", dict(requested_at="test", deadline_ns=100))
        rc._watch_drain(self.run, self.state, Mock())
        self.assertEqual(self.state["phase"], "finalizing")
        self.assertFalse(self.state.get("drain_timed_out"))

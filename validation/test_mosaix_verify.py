"""Safety and identity checks independent of ROOT and EICrecon."""
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from calibration import mosaix_run_control as rc
from calibration.mosaix_tf_audit import Audit


class VerifyControlTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run = self.root / ("run-42-" + "a" * 32)
        self.run.mkdir()
        self.state("completed")

    def state(self, value):
        rc._save(self.run / "state.json", dict(state=value))

    def verify(self):
        return rc.verify(self.root, self.run.name)

    def test_reject_nonterminal(self):
        for state in ("configured", "starting", "running", "verifying", "incomplete"):
            self.state(state)
            with self.subTest(state=state), self.assertRaises(ValueError):
                self.verify()
        self.assertFalse((self.root / "rechecks").exists())

    def test_supervisor_owns_run(self):
        with rc._lock(self.run, True), self.assertRaises(BlockingIOError):
            self.verify()

    def test_no_path_escape(self):
        with self.assertRaises(ValueError):
            rc.verify(self.root, "../" + self.run.name)

    def test_history_cannot_redirect_into_run(self):
        (self.root / "rechecks").symlink_to(self.run)
        with patch.object(rc, "_run_verifier", return_value={}), self.assertRaises(ValueError):
            self.verify()

    def test_missing_evidence_never_passes(self):
        report = self.verify()
        self.assertFalse(report["passed"])
        self.assertIn("termination.json", report["error"])
        self.assertFalse((self.run / "verification.json").exists())

    def test_native_failure_preserves_original(self):
        original = self.run / "verification.json"
        original.write_text("original")
        with patch.object(rc.subprocess, "run") as proc:
            proc.return_value.returncode = -11
            report = self.verify()
        self.assertFalse(report["passed"])
        self.assertEqual(original.read_text(), "original")
        self.assertEqual(rc._read(Path(report["report_path"])), report)

    def test_failed_run_history(self):
        self.state("failed")
        with patch.object(rc, "_run_verifier", side_effect=lambda run: dict(passed=False)):
            paths = [Path(self.verify()["report_path"]) for _ in range(2)]
        self.assertNotEqual(*paths)
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(rc._read(self.run / "state.json"), dict(state="failed"))


class VerifyIdentityTests(unittest.TestCase):
    def setUp(self):
        self.audit = Audit(dict(accepted=1, stream_id=73), 42)
        self.addCleanup(self.audit.close)
        self.audit.events = 1
        for stage in self.audit.stages:
            self.audit.parent(stage, 0, 0, 1 if stage == "unfolded" else None)
        self.audit.child("children", 0, 0, 0)
        self.audit.child("tracking", 0, 0, 0, tracks=2, selected=1)

    def test_selection_order_is_not_podio_order(self):
        from calibration.mosaix_run_verify import journal_records
        self.audit.db.execute("INSERT INTO physics VALUES (0,0,0,0,0)")
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "mille"
            folder.mkdir()
            (folder.parent / "tracks.jsonl").write_text(json.dumps(
                {"alignmentDecisions": ["measurementCount", "accepted"]}))
            track = dict(track=0, record=0, batch_record=0, batch_sequence=0,
                         committed_unix_ns=123, podio_track_index=1)
            row = dict(run=42, sequence=0, tf=0, event=0, version=0, resolved_tracks=2, tracks=[track])
            path = folder / "events.jsonl"
            path.write_text(json.dumps(row))
            record, = journal_records(folder, self.audit, 5)
            self.assertEqual((record["track_index"], record["podio_track_index"]), (0, 1))
            track["podio_track_index"] = 0
            path.write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "PODIO track identity"):
                list(journal_records(folder, self.audit, 5))

    def test_receipt_coverage_distinct_from_processing(self):
        self.assertEqual(self.audit.finish(outputs=False)["completed"], 1)
        with self.assertRaises(ValueError):
            self.audit.check_output("mille")
        with self.assertRaises(ValueError):
            self.audit.finish()

    def test_duplicate_record_with_correct_count(self):
        for _ in range(2):
            self.audit.child("mille", 0, 0, 0, selected=1)
        with self.assertRaises(ValueError):
            self.audit.check_output("mille")

    def test_selected_is_not_resolved(self):
        self.assertEqual(self.audit.totals(), (2, 1))
        self.audit.child("podio", 0, 0, 0, tracks=1)
        with self.assertRaises(ValueError):
            self.audit.check_output("podio")

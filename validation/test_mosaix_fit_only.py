"""Run Control, serial Pede worker and dashboard share a verified v0 batch."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from calibration import mosaix_run_control as rc
from calibration.alignment import versioned_pede as worker
from calibration.alignment.mosaix import settings
from visualization.mosaix.fit_monitor import run_data


class FitOnlyTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
        self.config["output_directory"] = str(self.root / "runs")
        self.config["alignment"].update(min_layers=5, require_endpoints=True, fit_only=True,
                                        accepted_tracks_per_batch=2)
        self.run = self.root / "run-42"
        self.folder = self.run / "mille"
        self.folder.mkdir(parents=True)
        self.manifest = dict(config=self.config)
        self.report = dict(run_id=self.run.name, passed=True, alignment_verified=True,
                           geometry_version=0, complete_batches=1)

    def test_frozen_policy(self):
        path = self.root / "config.json"
        for i, options in enumerate(({}, dict(min_layers=5, require_endpoints=True), dict(min_layers=5))):
            with self.subTest(options=options):
                config = dict(self.config, run_number=50+i,
                              alignment=dict(diagnostics=False, accepted_tracks_per_batch=100,
                                             fit_only=True, **options))
                path.write_text(json.dumps(config))
                saved = rc.configure(path)
                run = Path(config["output_directory"]) / saved["run_id"]
                rc._validate_frozen(run, saved)
                params = saved["manifest"]["parameters"]
                self.assertFalse(any("mailbox" in k.lower() for k in params))
                self.assertEqual(params["MosaixMille:acceptedTracksPerBatch"], 100)
                self.assertEqual((run / "alignment.json").exists(), bool(options))
                if options:
                    identity = settings(run / "alignment.json")
                    self.assertEqual(identity.get("require_endpoints", False),
                                     options.get("require_endpoints", False))
                    self.assertEqual(identity["fixed_layers"], [0, 5])

    def test_invalid_policy(self):
        for opts in (dict(require_endpoints=1), dict(fit_only=1), dict(min_layers=6),
                     dict(auto_apply=True)):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                rc._validate(dict(self.config, alignment=dict(self.config["alignment"], **opts)))

    def test_not_verified_or_no_sealed_batch(self):
        with patch.object(rc.subprocess, "run") as launch:
            for change in (dict(passed=False), dict(alignment_verified=False), dict(geometry_version=1),
                           dict(run_id="other")):
                with self.assertRaises(ValueError):
                    rc._fit_verified_batches(self.run, self.manifest, dict(self.report, **change), None)
            status = rc._fit_verified_batches(self.run, self.manifest,
                                              dict(self.report, complete_batches=0), None)
            self.assertEqual(status, dict(status="no_complete_batches", batches=0, applied=False))
            launch.assert_not_called()
        self.assertFalse((self.run / "jobs").exists())

    def seal(self):
        binary = self.folder / "v0-batch-0.mille.dat"
        binary.write_bytes(b"fixture")
        meta = dict(schema="mosaix-versioned-mille-batch-v1", status="pending", run_id=self.run.name,
                    version=0, parent_version=0, run_number=42, batch_sequence=0, batch_size=2,
                    accepted_tracks=2, applied=False, fit_id="fit", snapshot_sha256="geo",
                    identity=dict(min_layers=5, require_endpoints=True), binary_sha256=rc._digest(binary),
                    mille=str(binary), pede_eligible=True,
                    events=[dict(version=0, run_number=42, tf_id=3, input_sequence=3,
                                 event_number=1, track_index=i, record=i) for i in range(2)])
        (self.folder / "v0-batch-0.complete.json").write_text(json.dumps(meta))
        (self.folder / "surfaces.json").write_text(json.dumps(
            [dict(layer=i, labels=[]) for i in (0, 5)]))
        (self.run / "tracks.jsonl").write_text(json.dumps(
            dict(tfID=3, eventID=1, alignmentTracks=[dict(chi2=3), dict(chi2=7)])) + "\n")

    def test_fit_and_dashboard(self):
        self.seal()
        local = [(0., 1., {i: 1.}, {}) for i in range(1, 5)]
        block = local[:2] + [(0., 1., {}, {k: 1.}) for k in worker.LABELS] + local[2:]

        def fit(binary, before, job, labels, *args):
            (job / "millepede.log").write_text("No rank defect of the symmetric matrix")
            (job / "millepede.res").write_text("".join(f"{k} 0 1 0 0.707107 10\n" for k in labels))
            return dict.fromkeys(labels, 0.), ["1", "warning"], .1

        def launch(cmd, **kwargs):
            self.assertEqual(cmd[3], "calibration.alignment.versioned_pede")
            self.assertNotIn("--mailbox", cmd)
            self.assertIn("--once", cmd)
            with patch.object(sys, "argv", cmd[3:]), patch.object(worker, "records", return_value=[block]*2), \
                    patch.object(worker, "run_pede", side_effect=fit):
                worker.main()
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(rc.subprocess, "run", side_effect=launch):
            result = rc._fit_verified_batches(self.run, self.manifest, self.report, None)
        self.assertEqual(result, dict(status="fitted_with_warnings", batches=1, warnings=1,
                                      failed=0, applied=False))
        self.assertFalse((self.run / "mailbox").exists())
        row, = run_data(self.run)["versions"][0]["rows"]
        self.assertEqual((row["status"], row["chi2_sum"], len(row["estimates"]), row["output"]),
                         ("fitted_with_warnings", 10, 8, None))
        with self.assertRaises(FileExistsError):
            rc._fit_verified_batches(self.run, self.manifest, self.report, None)

    def test_real_worker_rejects_invalid_binary(self):
        self.seal()
        state = dict(state="verifying")
        rc._post_run_fit(self.run, state, self.manifest, self.report, None)
        self.assertEqual(state["alignment_fit"]["status"], "failed")
        self.assertIn("v0-batch-0", state["alignment_fit"]["error"])
        self.assertTrue(self.report["passed"])
        self.assertFalse((self.run / "mailbox").exists())

    def test_no_job_reuse(self):
        (self.run / "jobs").mkdir()
        with patch.object(rc.subprocess, "run") as launch, self.assertRaises(FileExistsError):
            rc._fit_verified_batches(self.run, self.manifest, self.report, None)
        launch.assert_not_called()

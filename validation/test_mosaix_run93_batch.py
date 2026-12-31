"""Run 93 replay cadence and old-run isolation, without a detector or Docker."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from calibration import mosaix_run_control as rc
from calibration.alignment import mosaix_cold_start as cold
from calibration.alignment.measured_online import Worker
from validation import replay_mosaix_run93 as replay, run93_sets


class Run93BatchTest(TestCase):
    def test_new_cadence_reaches_mille_and_worker(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            previous = root / "runs/run-93-source"
            previous.mkdir(parents=True)
            base = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
            base.update(run_number=93, endpoint="tcp://127.0.0.1:5556")
            base["geometry"]["pose"] = "corrected"
            base["monitoring"]["builder_acquisition"] = True
            base["alignment"]["accepted_tracks_per_batch"] = 50
            rc._save(previous / "manifest.json", dict(config=base))
            geometry = rc._read(rc.REPO / base["geometry"]["config"])
            geometry["updates"] = [{"1": dict(translation_mm=[0., 0.05, 0.], rotation_vector_rad=[0.]*3)}]
            rc._save(previous / "geometry.json", geometry)
            rc._save(previous / "pixel_mask.json", [])
            rc._save(root / "planes.json", {})
            for freeze in (False, True):
                directory = root / ("frozen" if freeze else "online")
                directory.mkdir()
                with patch.object(replay, "source", return_value=previous):
                    replay.prepare(directory, profile="navigation", freeze=freeze)
                saved = rc.configure(directory / "run.json")
                run = directory / "runs" / saved["run_id"]
                manifest = saved["manifest"]
                replay.validate_geometry(directory, run, previous, "navigation")
                self.assertEqual(replay.read(directory / "workflow.json")["tracks"], 100)
                self.assertEqual(manifest["parameters"]["MosaixMille:acceptedTracksPerBatch"], 100)
                if not freeze:
                    self.assertEqual(Worker(run, manifest, None).size, 100)
                workflow = replay.read(directory / "workflow.json")
                rc._save(directory / "workflow.json", dict(workflow, tracks=50))
                with self.assertRaisesRegex(RuntimeError, "batch size mismatch"):
                    replay.validate_geometry(directory, run, previous, "navigation")
            self.assertEqual(replay.read(previous / "manifest.json"), dict(config=base))


class Run93DirectTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.previous = self.root / "runs/run-93-source"
        self.previous.mkdir(parents=True)
        config = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
        config.update(run_number=93, workers=4, endpoint="tcp://127.0.0.1:5556")
        config["geometry"]["pose"] = "corrected"
        config["monitoring"]["builder_acquisition"] = True
        rc._save(self.previous / "manifest.json", dict(config=config))
        rc._save(self.previous / "pixel_mask.json", [])
        rc._save(self.root / "planes.json", {})

    def prepare_direct(self, **options):
        folder = Path(mkdtemp(prefix="direct-", dir=self.root))
        # No calibrated geometry, children journal or state exists in this fixture.
        with patch.object(replay, "source", return_value=self.previous), \
             patch.object(cold, "prepare", side_effect=AssertionError("Unexpected coarse fit")), \
             redirect_stdout(io.StringIO()):
            replay.prepare(folder, profile="direct", **options)
        return folder

    def configure_direct(self, tracks, **options):
        folder = self.prepare_direct(tracks=tracks, **options)
        saved = rc.configure(folder / "run.json")
        run = folder / "runs" / saved["run_id"]
        rc._validate_frozen(run, saved)
        replay.validate_geometry(folder, run, self.previous, "direct")
        return folder, run, saved

    def test_direct_track_limits_reach_worker(self):
        for tracks in (1, 75, 230):
            with self.subTest(tracks=tracks):
                folder, run, saved = self.configure_direct(tracks)
                manifest = saved["manifest"]
                params = manifest["parameters"]
                workflow = replay.read(folder / "workflow.json")
                self.assertEqual(workflow["tracks"], tracks)
                self.assertNotIn("max_set_seconds", workflow)
                self.assertEqual(workflow["profile"], "direct")
                self.assertEqual(replay.sha(run / "geometry.json"), replay.sha(cold.NOMINAL))
                self.assertFalse((folder / "bootstrap.json").exists())
                self.assertEqual(params["MosaixTimeframeSplitter:preferred_seed_residual_mm"], 3.)
                self.assertEqual(params["MosaixTimeframeSplitter:max_residual"], 5.)
                self.assertEqual(params["MosaixMille:acceptedTracksPerBatch"], tracks)
                self.assertEqual(params["nthreads"], 4)
                self.assertNotIn("MosaixMille:maxSetWindows", params)
                self.assertNotIn("MosaixMille:acquisitionLog", params)
                self.assertNotIn("telescope_zmq_source:replay_directory", params)
                worker = Worker(run, manifest, None)
                self.assertEqual(worker.size, tracks)
                self.assertEqual(worker.policy["thresholds"]["min_common"], 15)

    def test_iterative_capture_uses_receiver_and_keeps_data_for_comparison(self):
        for debug, compare in ((False, False), (False, True), (True, False)):
            with self.subTest(debug=debug, compare=compare):
                sets = run93_sets.configure(SimpleNamespace(
                    freeze=False, compare_with=None, coarse_from=None, profile="direct",
                    first_set=False, from_run=None, jobs=2, iterations=12, tracks=100,
                    debug=debug, compare_tracking=compare, search_cut=10_000))
                folder, run, saved = self.configure_direct(100, freeze=True, sets=sets)
                params = saved["manifest"]["parameters"]
                self.assertEqual(params["telescope_zmq_source:wire_segment_tfs"], 1024)
                self.assertEqual(params["telescope_zmq_source:replay_directory"], str(run/"received"))
                workflow = replay.read(folder / "workflow.json")
                args = replay.commands(folder, run, saved["manifest"]["config"], workflow)
                self.assertNotIn("--profile-stream", args["builder_args"])
                self.assertNotIn("--seconds", args["worker_args"])
                self.assertEqual("--release-wire" in args["worker_args"], not (debug or compare))

    def test_direct_bad_inputs(self):
        with self.assertRaisesRegex(RuntimeError, "coarse-from"):
            self.prepare_direct(coarse_from=self.previous)
        for tracks in (0, -1, 1.5, True, 2**31):
            with self.subTest(tracks=tracks), self.assertRaises(ValueError):
                self.prepare_direct(tracks=tracks)

    def test_scope_cannot_change_after_configuration(self):
        folder, run, saved = self.configure_direct(75)
        manifest = saved["manifest"]
        workflow = rc._read(folder / "workflow.json")
        replay.validate_geometry(folder, Path(os.path.relpath(run)), self.previous, "direct")
        for key, value in (("tracks", 230), ("seed_search_mm", replay.seed_radii("cold"))):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                rc._save(folder / "workflow.json", {**workflow, key: value})
                replay.validate_geometry(folder, run, self.previous, "direct")
        rc._save(folder / "workflow.json", workflow)
        for key, value in (("telescope_zmq_source:wire_segment_tfs", 1), ("MosaixMille:maxSetWindows", 5001),
                           ("MosaixTimeframeSplitter:max_residual", 3.)):
            with self.subTest(key=key):
                altered = deepcopy(saved)
                altered["manifest"]["parameters"][key] = value
                with self.assertRaises(ValueError):
                    rc._validate_frozen(run, altered)
                rc._save(run / "manifest.json", altered["manifest"])
                with self.assertRaises(RuntimeError):
                    replay.validate_geometry(folder, run, self.previous, "direct")
        rc._save(run / "manifest.json", manifest)
        policy = run / "measured_policy.json"
        rc._save(policy, dict(rc._read(policy), track_limit=230))
        with self.assertRaisesRegex(ValueError, "policy mismatch"):
            Worker(run, manifest, None)

    def test_host_direct_forwards_only_requested_options(self):
        # Capture the shell launcher's argv without touching Docker or real data.
        stub = self.root / "python"
        stub.write_text('#!/bin/sh\nif [ "$1" = -B ]; then exit 0; fi\nprintf "%s\\n" "$@"\n')
        stub.chmod(0o700)
        cmd = ["bash", str(rc.REPO / "validation/start_run93_recovery.sh")]
        env = dict(os.environ, RUN93_PYTHON=str(stub))
        for tracks in ("1", "75", "230"):
            with self.subTest(tracks=tracks):
                flags = ["--tracks", tracks, "--check"]
                result = subprocess.run([*cmd, "--direct", *flags], env=env,
                                        capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.splitlines(), [
                    "-Bu", "-m", "validation.replay_mosaix_run93", "--profile", "direct",
                    "--repo", str(rc.REPO.resolve()), *flags])
        for flags in (["--direct", "--compare"], ["--tracks"], ["--set-seconds", "1"]):
            with self.subTest(flags=flags):
                self.assertEqual(subprocess.run([*cmd, *flags], env=env, capture_output=True).returncode, 2)

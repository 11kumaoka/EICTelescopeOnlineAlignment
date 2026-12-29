"""Run 93 replay cadence and old-run isolation, without a detector or Docker."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from calibration import mosaix_run_control as rc
from calibration.alignment.measured_online import Worker
from validation import replay_mosaix_run93 as replay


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

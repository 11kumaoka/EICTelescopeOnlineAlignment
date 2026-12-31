"""Fast closed-loop checks before starting an EICrecon run."""
import json
import tempfile
from pathlib import Path
import unittest
import numpy as np

from calibration.alignment import mosaix_bootstrap as bootstrap
from geometry.mosaix import Geometry, load_config
from validation.replay_mosaix_run93 import PROFILES


class BootstrapTest(unittest.TestCase):
    def data(self, shift=True, gap=.042):
        cfg = load_config()
        cfg["flip_layers_x"] = [3]
        # Deliberate millimetre errors, including both ends. Coordinates
        # below are generated from the same misplacements, before CKF.
        delta = np.array([[1,0],[0,-1],[-1,1],[1,1],[0,-1],[-1,0]],float)*int(shift)
        cfg["updates"] = [{str(i):dict(translation_mm=[0.,*row.tolist()],rotation_vector_rad=[0.,0.,0.])
                           for i,row in enumerate(delta)}]
        geo = Geometry(cfg,pose="corrected")
        rng = np.random.default_rng(932)
        data = []
        for tf in range(800):
            start = rng.uniform(-6.,6.,size=2)
            end = rng.uniform(-6.,6.,size=2)
            layers = []
            for k in range(6):
                pos = start+(end-start)*(k/5)
                side = 1 if pos[0]>0 else -1
                tile = (3 if k==3 else 2) if side>0 else (2 if k==3 else 3)
                y,z = pos + delta[k] + rng.normal(0,.004,2)
                layers.append([(y-side*gap,z,50000.,tile)])
            data.append((tf,layers))
        return geo,data

    def test_1mm_errors_no_fixed_layer_and_gap(self):
        geo,data = self.data()
        before = geo.config
        updated,r = bootstrap.fit(geo,data,400)
        self.assertTrue(r["layer_applied"] and r["central_applied"])
        self.assertGreater(r["holdout_before"]["median_um"],500)
        self.assertLess(r["holdout_final"]["median_um"],15)
        self.assertAlmostEqual(r["trial_outward_um"],42,delta=6)
        groups = r["shape_holdout_by_bank"]
        self.assertEqual(sum(v["after"]["candidates"] for v in groups.values()),400)
        self.assertLess(groups["crossing"]["after"]["median_um"],groups["crossing"]["before"]["median_um"])
        np.testing.assert_allclose(np.sum(r["layer_deltas_mm"],axis=0),0,atol=1.e-8)
        self.assertEqual(geo.config,before)
        self.assertEqual(before["flip_layers_x"],updated["flip_layers_x"])
        self.assertNotEqual(before["tile_poses"],updated["tile_poses"])
        Geometry(updated,pose="corrected").compact(acts_metadata=True)

    def test_already_aligned_does_not_drift(self):
        geo,data = self.data(False,0.)
        cfg,report = bootstrap.fit(geo,data,400)
        self.assertFalse(report["layer_applied"] or report["central_applied"])
        self.assertEqual(geo.config,cfg)

    def test_layers_only_and_recovery_mode(self):
        geo,events = self.data()
        cfg,report = bootstrap.fit(geo,events,400,use_shape=False)
        self.assertTrue(report["layer_applied"])
        self.assertFalse(report["central_applied"])
        self.assertEqual(cfg["tile_poses"],geo.config["tile_poses"])
        from calibration import mosaix_run_control as rc
        c = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
        c["run_number"] = 93
        for mode in PROFILES.values():
            c["tracking"]["recovery"] = mode
            rc._validate(c)
        for mode in ("yes",True,None,2):
            c["tracking"]["recovery"] = mode
            with self.assertRaises(ValueError):
                rc._validate(c)
        c["tracking"]["recovery"] = "1"
        c["run_number"] = 94
        rc._validate(c)
        c["active_layers"] = list(range(5))
        rc._validate(c)
        c["active_layers"] = list(range(3))
        with self.assertRaisesRegex(ValueError, "active layers"):
            rc._validate(c)

    def test_no_holdout_or_no_signal(self):
        geo,data = self.data()
        for rows in (data[:400],data[:20]+data[-20:]):
            with self.assertRaises(ValueError):
                bootstrap.fit(geo,rows,400)
        with self.assertRaises(ValueError):
            bootstrap._shape_fit(np.zeros((100,6,2)),np.zeros((100,6,2)),np.eye(6))

    def test_reject_wrong_source_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/"geometry.json").write_text(json.dumps(load_config()))
            with self.assertRaises(ValueError):
                bootstrap.preset(folder,folder)
            self.assertFalse((folder/"bootstrap.json").exists())

    def test_controlled_scattering_variation(self):
        geo,data = self.data(False,0.)
        p = np.array([[h[0][:2] for h in layers] for _,layers in data])
        result = bootstrap.scattering(p,np.asarray(geo.config["layer_x_mm"]),[.0228,.0208],.05)
        self.assertEqual(result[0]["theta_mrad"],0)
        self.assertAlmostEqual(result[1]["theta_mrad"],.2242,places=4)
        self.assertLess(result[1]["median_chi2_ndf"],result[0]["median_chi2_ndf"])
        errors = bootstrap.measurement_scan(p,np.asarray(geo.config["layer_x_mm"]),[.0228,.0208],.05)
        self.assertAlmostEqual(errors[0]["median_chi2_ndf"]*.8**2,result[0]["median_chi2_ndf"])
        self.assertAlmostEqual(errors[2]["median_chi2_ndf"]*1.2**2,result[0]["median_chi2_ndf"])
        self.assertEqual(PROFILES["standard"],"0")
        self.assertEqual(PROFILES["recovery"],"1")

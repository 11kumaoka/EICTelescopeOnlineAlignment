"""Fixture-only demo: python3 -B -m validation.test_mosaix_set_monitor --demo OUTPUT.html"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from visualization.mosaix import server
from visualization.mosaix.set_monitor import export_set_report, set_monitor


def sample():
    # Synthetic values make the matrix units and association with each set easy to check.
    step = dict(iteration=1, stage=0, tracks=98, resolved=112, chi2_ndf=4.3,
                cut=150, decisions=dict(outlier=11, nonFiniteDerivative=3),
                delta=[[0, .012, -.025, 0, 0, 0]] * 6, errors=[[None, .001, .002, None, None, None]] * 6,
                status="update", reason="Held-out TFs favor a local trial")
    stable = dict(step, iteration=2, stage=3, cut=150, chi2_ndf=1.2, status="stable",
                  reason="Bounded shifts and validated residuals", delta=[[0] * 6] * 6,
                  errors=[[.002, .001, .001, .0001, .0002, .0001]] * 6)
    first = dict(set_id=0, first_tf=10, last_tf=200, initial_id="nominal",
                 calibration_id="example-0", selected=100, close_reason="tracks", tracks=98,
                 status="STABLE", history=[step, stable],
                 positions=[[250 + 40*i, 0.01*i, 0, .0001*i, 0, 0] for i in range(6)])
    second = dict(set_id=1, first_tf=201, last_tf=399, initial_id="nominal", tracks=100,
                  status="NOT_CONVERGED", reason="Correction or residuals not validated",
                  history=[dict(step, status="rejected", reason="Insufficient validation gain")])
    third = dict(first, set_id=2, first_tf=400, last_tf=600, initial_id="example-0",
                 calibration_id="example-2", history=[dict(stable, iteration=1)])
    return dict(schema="mosaix-set-alignment-v1", run_id="Synthetic example", run_number=93,
                state="COMPLETED", scratch_bytes=0, peak_scratch_bytes=3145728, track_limit=100,
                sets=[first, second, third])


def write(root, doc):
    path = root / "set_alignment" / "progress.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(doc))
    return path


class SetMonitorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)

    def test_proposals_and_track_statistics(self):
        from visualization.mosaix.set_monitor import _step
        old = dict(sample()["sets"][0]["history"][0], metrics={"damping": .5})
        self.assertEqual(_step(old)["proposal"][0], [None, .024, -.05, None, None, None])
        self.assertNotIn("proposal", _step(dict(old, status="rejected")))
        layer = [1., 2., None, 1., 1., 3.]
        step = _step(dict(old, status="stable", mean_chi2=8., layer_chi2=layer,
                          proposal=old["delta"], metrics=dict(common_tfs=20, geometry_converged=True)))
        self.assertEqual(step["proposal"], old["delta"])
        self.assertEqual((step["mean_chi2"], step["chi2_ndf"], step["layer_chi2"]), (8., 4.3, layer))
        self.assertTrue(step["quality"]["geometry_converged"])
        with self.assertRaises(ValueError):
            _step(dict(old, layer_chi2=layer[:5]))

    def test_common_origin_uses_applied_steps_and_the_actual_stable_parent(self):
        from geometry.transforms import axis_rotation, multiply, rotation_log
        doc = sample()
        a, b, c = doc["sets"]
        first, last = a["history"]
        a["initial_id"] = b["initial_id"] = "v0-start"
        first.update(iteration=0, proposal=[[1., -2., 0., .1, None, None]] * 6,
                     delta=[[.5, -1., 0., .05, 0., 0.]] * 6, stage=2)
        last.update(iteration=1, proposal=[[.02, 0., 0., 0., None, None]] * 6, stage=2)
        b["history"][0].update(iteration=0, proposal=[[2., 0., 0., 0., None, None]] * 6)
        c["history"][0].update(iteration=0, proposal=[[-.3, .5, 0., 0., .1, 0.]] * 6)
        write(self.run, doc)
        a, b, c = set_monitor([self.run])["runs"][0]["sets"]
        self.assertEqual(a["history"][0]["run_proposal"][0][:2], [1., -2.])
        self.assertEqual(a["history"][1]["run_proposal"][0][:2], [.52, -1.])
        self.assertEqual(a["history"][1]["run_proposal"][0][4:], [None, None])
        self.assertEqual(b["history"][0]["run_proposal"][0][0], 2.)
        target = c["history"][0]["run_proposal"][0]
        self.assertEqual(target[:2], [.2, -.5])
        expected = rotation_log(multiply(axis_rotation('y', .1), axis_rotation('x', .05)))
        for value, reference in zip(target[3:], expected):
            self.assertAlmostEqual(value, reference)
        self.assertEqual(c["history"][0]["proposal"][0][0], -.3)
        doc["sets"][0]["history"][0]["iteration"] = 2
        write(self.run, doc)
        self.assertNotIn("run_proposal", set_monitor([self.run])["runs"][0]["sets"][2]["history"][0])

    def test_geometry_policy_and_ndf_totals(self):
        doc = dict(sample(), chi2_diagnostic_only=True)
        row = doc["sets"][0]
        row.update(status="GEOMETRY_CONVERGED", candidate_iteration=2)
        metrics = dict(common_tfs=98, mille_ndf_sum=784, geometry_converged=True,
                       cv_rms_gain_um=-.3, cv_rms_se_um=.1, sigma_scale=8.2)
        row["history"][-1].update(acts_ndf_sum=1176, metrics=metrics, status="geometry_converged")
        write(self.run, doc)
        run = set_monitor([self.run])["runs"][0]
        self.assertIs(run["chi2_diagnostic_only"], True)
        self.assertEqual(run["sets"][0]["candidate_iteration"], 2)
        step = run["sets"][0]["history"][-1]
        self.assertEqual(step["acts_ndf_sum"], 1176)
        self.assertEqual(step["quality"], metrics)
        for bad in ("false", 1):
            with self.assertRaises(ValueError):
                write(self.run, dict(doc, chi2_diagnostic_only=bad))
                set_monitor([self.run])
        metrics["mille_ndf_sum"] = -1
        with self.assertRaises(ValueError):
            write(self.run, doc)
            set_monitor([self.run])

    def test_only_final_stable_histograms_are_exposed(self):
        h = dict(count=2, sum=0., sum_squares=2., bins=[0]*402)
        h["bins"][199] = h["bins"][203] = 1
        residuals = dict(x=[h]*6, y=[h]*6)
        doc = dict(sample(), chi2_diagnostic_only=True)
        first = doc["sets"][0]
        first["stable_residuals"] = residuals
        first["history"][0]["residual_um"] = 14.2
        first["history"][1]["residual_um"] = 6.3
        def recorded(**overrides):
            write(self.run, dict(doc, sets=[dict(first, **overrides)]))
            row = set_monitor([self.run])["runs"][0]["sets"][0]
            self.assertTrue(all("residual_um" not in s for s in row["history"]))
            return row.get("stable_residuals")
        self.assertEqual(recorded(), residuals)
        del doc["chi2_diagnostic_only"]
        self.assertEqual(recorded(), residuals)
        for status in ["GEOMETRY_CONVERGED", "ITERATING", "INCOMPLETE", "NOT_CONVERGED", "FAILED"]:
            self.assertIsNone(recorded(status=status))
        self.assertIsNone(recorded(calibration_id=""))
        self.assertIsNone(recorded(stable_residuals=dict(residuals, y=[h]*5)))
        self.assertIsNone(recorded(stable_residuals=dict(residuals, x=[dict(h, count=3)]*6)))
        self.assertIsNone(recorded(stable_residuals=dict(residuals, x=[dict(h, bins=[2])]*6)))

    def test_integration(self):
        route = "/set_alignment.json"
        self.assertIn(route, server.FEEDS)
        self.assertEqual(server.feed(route, self.run / "snapshots", [], None), {"enabled": False, "runs": []})
        sidecar = self.run / "separate-output"
        sidecar.mkdir()
        doc = sample()
        private = json.loads(json.dumps(doc))
        private["sets"][0]["history"][0].update(metrics=dict(chi2_ndf=999), accepted_digest="hidden",
                                                residual_um=14.2)
        write(sidecar, dict(private, private_log="hidden", sets=list(reversed(private["sets"]))))
        feed = server.feed(route, self.run / "snapshots", [sidecar, sidecar], None)
        self.assertEqual(feed, {"enabled": True, "runs": [doc]})
        from visualization.mosaix.set_monitor import _step
        shown = _step(dict(chi2_ndf=1.4, metrics=dict(chi2_ndf=2.7, common_tfs=2, parent_tfs=100,
                           sigma_scale=1., pede_status="1", ignored="private")))
        self.assertEqual(shown["quality"]["chi2_ndf"], 2.7)
        self.assertEqual(shown["quality"]["common_tfs"], 2)
        self.assertEqual(shown["quality"]["parent_tfs"], 100)
        self.assertEqual(shown["chi2_ndf"], 1.4)
        self.assertNotIn("ignored", shown["quality"])

    def test_early_and_failed(self):
        doc = sample()
        for state in ("RUNNING", "FAILED"):
            write(self.run, dict(doc, state=state, sets=[dict(set_id=0, status="QUEUED")]))
            run = set_monitor([self.run])["runs"][0]
            self.assertEqual(run["sets"][0]["history"], [])
            self.assertEqual(run["state"], state)

    def test_invalid_sidecar(self):
        item = sample()["sets"][0]
        for rows in ([item, item], [dict(item, positions=[[0]])],
                     [dict(item, history=[dict(chi2_ndf=float("nan"))])]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                write(self.run, dict(sample(), sets=rows))
                set_monitor([self.run])
        path = write(self.run, sample())
        path.rename(self.run / "elsewhere")
        path.symlink_to(self.run / "elsewhere")
        with self.assertRaises(ValueError):
            set_monitor([self.run])

    def test_offline(self):
        dest = self.run / "report.html"
        with self.assertRaises(ValueError):
            export_set_report(self.run, dest)
        doc = sample()
        injection = "</script><script>alert(1)</script>"
        doc["sets"][0]["history"][0]["reason"] = injection
        write(self.run, doc)
        export_set_report(self.run, dest)
        html = dest.read_text(encoding="utf-8")
        self.assertNotIn(injection, html)
        self.assertNotIn("<script src=", html)
        self.assertNotIn("<link", html)
        encoded = html.split('id="set-summary">')[1].split("</script>")[0]
        self.assertEqual(json.loads(encoded)["runs"], [doc])
        with self.assertRaises(FileExistsError):
            export_set_report(self.run, dest)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--demo":
        with tempfile.TemporaryDirectory() as directory:
            write(Path(directory), sample())
            export_set_report(directory, sys.argv[2])
    else:
        unittest.main()

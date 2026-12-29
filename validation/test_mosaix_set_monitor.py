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
    step = dict(iteration=1, stage=0, tracks=98, resolved=112, chi2_ndf=4.3, residual_um=14.2,
                cut=150, decisions=dict(outlier=11, nonFiniteDerivative=3),
                delta=[[0, .012, -.025, 0, 0, 0]] * 6, errors=[[None, .001, .002, None, None, None]] * 6,
                status="update", reason="Held-out TFs favor a local trial")
    stable = dict(step, iteration=2, stage=3, cut=150, chi2_ndf=1.2, residual_um=6.3, status="stable",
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

    def test_integration(self):
        route = "/set_alignment.json"
        self.assertIn(route, server.FEEDS)
        self.assertEqual(server.feed(route, self.run / "snapshots", [], None), {"enabled": False, "runs": []})
        sidecar = self.run / "separate-output"
        sidecar.mkdir()
        doc = sample()
        private = json.loads(json.dumps(doc))
        private["sets"][0]["history"][0].update(metrics=dict(chi2_ndf=999), accepted_digest="hidden")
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

"""Test the opt-in five-point fit and trace rejected clusters through its journal."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from calibration import mosaix_run_control as rc
from calibration.alignment import measured_quality, mosaix, versioned_pede
from calibration.alignment.mille import records
from calibration.mosaix_run_verify import journal_records, selected_layers
from calibration.mosaix_tf_audit import Audit
from validation import run93_five_point as probe, test_measured_quality as fixture


class RecoveryTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = rc._read(rc.REPO / "calibration/config/mosaix_run_example.json")
        self.config["output_directory"] = str(self.root / "runs")
        self.config["alignment"].update(accepted_tracks_per_batch=50, min_layers=5,
                                        require_endpoints=True, max_outliers=1,
                                        mode="xyzrxyz", fixed_layers=[], online=True)
        self.child = dict(hits=[dict(layer=i) for i in range(6)])
        self.track = dict(hitIndices=[5, 4, 2, 1, 0], measurements=5, outlierIndices=[3], outliers=1)
        self.policy = dict(used_layers=[0, 1, 2, 4, 5], excluded_layers=[3])

    def test_config_and_identity(self):
        for limit in (0, 1):
            self.config["alignment"]["max_outliers"] = limit
            self.config["run_number"] += 1
            path = self.root/"config.json"
            path.write_text(json.dumps(self.config))
            frozen = rc.configure(path)
            run = Path(self.config["output_directory"])/frozen["run_id"]
            rc._validate_frozen(run, frozen)
            identity = mosaix.settings(run/"alignment.json")
            self.assertEqual(identity.get("max_outliers", 0), limit)
            self.assertEqual("max_outliers" in identity, bool(limit))
            self.assertEqual(identity["fixed_layers"], [])
            self.assertEqual(mosaix.fit_rank(identity), 27)

    def test_reject_unsafe_settings(self):
        for bad in (dict(require_endpoints=False), dict(min_layers=6), dict(fixed_layers=[1, 4]),
                    *(dict(max_outliers=v) for v in (True, None, 1.0, -1, 2))):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    rc._validate(dict(self.config, alignment=dict(self.config["alignment"], **bad)))
                identity = dict(mode="xyzrxyz", fixed_layers=[], min_layers=5,
                                require_endpoints=True, max_outliers=1)
                with self.assertRaises(ValueError):
                    mosaix.model(dict(identity, **bad))

    def test_layers(self):
        self.assertEqual(selected_layers(self.child, self.track), self.policy)
        for bad in (dict(outlierIndices=[4]), dict(outlierIndices=[-1]), dict(outlierIndices=[6]),
                    dict(outliers=2, outlierIndices=[3, 3]), dict(hitIndices=[1, 2, 3, 4, 5], outlierIndices=[0]),
                    dict(hitIndices=[0, 1, 2, 3, 4], outlierIndices=[5]),
                    dict(hitIndices=[0, 1, 2, 2, 5])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                selected_layers(self.child, dict(self.track, **bad))

        self.child["hits"][0]["layer"] = False
        with self.assertRaisesRegex(ValueError, "layer indices"):
            selected_layers(self.child, self.track)

    def test_native_probe_verifier(self):
        config = json.loads((rc.REPO/"calibration/alignment/config/mosaix_all_rigid.json").read_text())
        config["max_outliers"] = 1
        (self.root/"alignment.json").write_text(json.dumps(config))
        folder = self.root/"mille"
        folder.mkdir()
        entry = dict(used_layers=probe.USED, excluded_layers=[2])
        doc = dict(batch_size=50, pede_eligible=False, events=[entry],
                   identity=mosaix.settings(self.root/"alignment.json"))
        (folder/"v0-batch-0.incomplete.json").write_text(json.dumps(doc))
        track = dict(hitIndices=probe.USED, measurements=5, outlierIndices=[2],
                     outliers=1, outlierChi2=[20.], states=[dict(measurement=i) for i in probe.USED])
        row = dict(measurements=6, alignmentDecisions=["accepted"], alignmentTracks=[track],
                   resolvedTracks=[track])
        (self.root/"tracks.jsonl").write_text(json.dumps(row))
        rows, equations = [], []
        for layer in probe.USED:
            x = 250. + 40.*layer
            for axis in (2, 3):
                rows.append((0., [1., x], {800000 + 100*layer + axis: 1.}))
            equations.append(dict(layer=layer, source=layer,
                                  measurement=[[1. + .02*(x-250.)], [-2.]],
                                  transform=[[0, 0, 1, x], [1, 0, 0, 0],
                                             [0, 1, 0, 0], [0, 0, 0, 1]]))
        (folder/"v0-batch-0.incomplete.mille.dat").write_bytes(fixture.encode(rows))
        report = dict(**entry, equations=equations,
                      reference=[[1.], [-2.], [np.arctan(.02)], [np.pi/2]])
        journal = folder/"events.jsonl"
        journal.write_text(json.dumps(dict(tracks=[report])))
        self.assertEqual(probe.verify(self.root)["mille_rows"], 10)
        report["reference"][0][0] += .001
        journal.write_text(json.dumps(dict(tracks=[report])))
        with self.assertRaisesRegex(ValueError, "five-point fit"):
            probe.verify(self.root)
        report["equations"][1]["layer"] = 2
        journal.write_text(json.dumps(dict(tracks=[report])))
        with self.assertRaisesRegex(ValueError, "excluding L2"):
            probe.verify(self.root)

    def test_journal_binds_excluded_layer_to_child(self):
        audit = Audit(dict(accepted=1, stream_id=1), 42)
        self.addCleanup(audit.close)
        audit.db.execute("INSERT INTO physics VALUES (0,0,0,0,0)")
        audit.child("tracking", 0, 0, 0, tracks=2, selected=1)
        folder = self.root/"mille"
        folder.mkdir()
        (self.root/"children.jsonl").write_text(json.dumps(self.child))
        (self.root/"tracks.jsonl").write_text(json.dumps(dict(
            alignmentDecisions=["outlier", "accepted"], resolvedTracks=[{}, self.track])))
        t = dict(track=0, record=0, batch_record=0, batch_sequence=0, committed_unix_ns=4,
                 podio_track_index=1, **self.policy)
        row = dict(run=42, sequence=0, tf=0, event=0, version=0, resolved_tracks=2, tracks=[t])
        (folder/"events.jsonl").write_text(json.dumps(row))
        entry, = journal_records(folder, audit, 50, recover=True)
        self.assertEqual(entry["podio_track_index"], 1)
        self.assertEqual(entry["used_layers"], self.policy["used_layers"])
        self.assertEqual(entry["excluded_layers"], [3])
        t["excluded_layers"] = [2]
        (folder/"events.jsonl").write_text(json.dumps(row))
        with self.assertRaisesRegex(ValueError, "layer identity"):
            list(journal_records(folder, audit, 50, recover=True))

    def test_binary_and_independent_holdout(self):
        sample = fixture.MeasuredQualityTest()
        sample.setUp()
        self.addCleanup(sample.doCleanups)
        sample.identity.update(mode="xyzrxyz", fixed_layers=[], max_outliers=1)
        receipt = sample.batch(0, 0, {}, full=16)
        doc = json.loads(receipt.read_text())
        mapping = mosaix.model(doc["identity"])
        binary = Path(doc["mille"])
        for i, event in enumerate(doc["events"]):
            event.update(self.policy if i >= 16 else dict(used_layers=list(range(6)), excluded_layers=[]))
        for block, event in zip(records(binary), doc["events"], strict=True):
            mosaix.check_measurement_layers(event, block, mapping)
        metrics, _ = measured_quality._paired(doc, binary, mapping, np.zeros(len(mapping)))
        self.assertEqual(metrics["common_tracks"], 16)  # No five-point track in the holdout.
        self.assertEqual(len(block), 10)
        value, sigma, local, columns = block[0]
        for row in [(np.nan, sigma, local, columns), (value, np.inf, local, columns),
                    (value, sigma, {5: 1.}, columns), (value, sigma, local, {800002: np.nan})]:
            with self.assertRaisesRegex(ValueError, "recovery equation"):
                mosaix.check_measurement_layers(event, [row, *block[1:]], mapping)
        for bad in (dict(excluded_layers=[2]), dict(used_layers=list(range(6)), excluded_layers=[]),
                    dict(used_layers=[0, 1, 3, 4, 5], excluded_layers=[2])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                mosaix.check_measurement_layers(dict(event, **bad), block, mapping)
        doc["events"][-1]["excluded_layers"] = [2]
        receipt.write_text(json.dumps(doc))
        with patch.object(versioned_pede, "run_pede") as solver, self.assertRaisesRegex(ValueError, "outlier layers"):
            versioned_pede.solve_batch(receipt, self.root/"job", list(mapping), 20, self.root, 20, mosaix=True)
        solver.assert_not_called()

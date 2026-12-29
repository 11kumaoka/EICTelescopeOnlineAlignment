"""Cold-start tests with no fitted tracks, seeds, or calibrated hit positions."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np

from calibration.alignment import mosaix_cold_start as cold
from calibration.alignment.mosaix_coarse import rotation
from geometry.mosaix import Geometry, encode


def nominal():
    return Geometry(json.loads(cold.NOMINAL.read_text()), pose="corrected")


def sample(parallel=False, corrupt=False):
    rng = np.random.default_rng(93)
    x = np.array([250., 280.5, 316.4, 375.3, 413.6, 450.])
    shifts = np.array([[0., 0.], [.5, -.3], [.4, -.3], [1., .1], [-.7, -.1], [0., 0.]])
    roll = np.array([0., -.004, -.003, .034, -.002, -.006])
    events = []
    for tf in range(500):
        a, b = rng.uniform(-6., 6., (2, 2))
        if parallel:
            b = a
        layers = []
        for k, depth in enumerate(x):
            p = a + (b-a)*(depth-x[0])/(x[-1]-x[0])
            y, z = (p-shifts[k]) @ rotation(roll[k]) + rng.normal(0., .004, 2)
            if corrupt and tf>=250 and k in (1, 3):
                z += .32
            tile = (3 if (y>0) != (k==3) else 2) + (6 if z>0 else 0)
            layers.append([(y, z, 0., tile)])
        events.append((tf, layers))
    return events, x, shifts, roll


class ColdStartTest(TestCase):
    def test_survey_and_relative_recovery(self):
        geom = nominal()
        self.assertEqual([geom.layer_pose(i).translation for i in range(6)],
                         [(x, 0., 0.) for x in (250, 300, 350, 375, 400, 450)])
        events, x, shifts, rolls = sample()
        config, report = cold.fit(geom, events, split=250)
        self.assertEqual(geom.config["updates"], [{}])
        self.assertEqual(config["flip_layers_x"], [3])
        self.assertEqual(report["holdout_final"]["candidates"], 250)
        self.assertLess(report["holdout_final"]["median_um"], 10)
        self.assertGreater(report["holdout_before"]["median_um"], 500)
        np.testing.assert_allclose(config["layer_x_mm"], x, atol=.1)
        np.testing.assert_allclose(report["roll_rad"], rolls-rolls.mean(), atol=.0004)
        expected = cold._projection(x) @ (shifts @ rotation(-rolls.mean()).T)
        np.testing.assert_allclose(report["layer_deltas_mm"], expected, atol=.002)
        Geometry(config, pose="corrected").compact(acts_metadata=True)

    def test_no_depth_information(self):
        with self.assertRaisesRegex(ValueError, "beam depth|angular"):
            cold.fit(nominal(), sample(parallel=True)[0], split=250)

    def test_no_common_illumination(self):
        with self.assertRaisesRegex(ValueError, "training and validation"):
            cold.fit(nominal(), [], split=250)

    def test_failed_validation(self):
        with self.assertRaisesRegex(ValueError, "validation rejected"):
            cold.fit(nominal(), sample(corrupt=True)[0], split=250)

    def test_raw_membership_only(self):
        geom = nominal()
        row = dict(run=93, tfID=123, eventID=0, nLayers=6, eventIdentification="time",
                   alignmentVersion=0, hits=[], rawHits=[], recHits=[{"positionMM":"invalid"}])
        for k in range(6):
            row["hits"].append(dict(layer=k, firstChildRawHitIndex=3*k,
                                    nominalWindow=dict(relativeWindow=1),
                                    parentRawHitIndices=[3*k, 3*k+1, 3*k+2]))
            row["rawHits"].extend([[encode(k, 7, c, 2)] for c in (3, 3, 4)])
        with TemporaryDirectory() as tmp:
            journal = Path(tmp)/"children.jsonl"
            journal.write_text(json.dumps(row)+"\n")
            events, n, digest = cold.raw_sample(journal, geom, 93)
            self.assertEqual(digest, hashlib.sha256(journal.read_bytes()).hexdigest())
            self.assertEqual(n, 1)
            for k, group in enumerate(events[0][1]):
                expected = np.mean([geom.pixel_global(k, 7, c, 2)[1:] for c in (3, 4)], axis=0)
                np.testing.assert_allclose(group[0], [*expected, 50000., 7])
            row["alignmentVersion"] = 1
            journal.write_text(json.dumps(row)+"\n")
            with self.assertRaisesRegex(ValueError, "time-selected"):
                cold.raw_sample(journal, geom, 93)

    def test_quantized_journal_to_new_v0(self):
        """No source position or trajectory is available, even for validation."""
        geom = nominal()
        cfg = geom.config
        poses = [[geom.tile_pose(i, j) for j in range(12)] for i in range(6)]
        centers = np.array([[p.translation[1:] for p in row] for row in poses])
        events, true_x, _, _ = sample()
        rows = []
        for tf, layers in events:
            raw, hits = [], []
            for k, group in enumerate(layers):
                yz = group[0][:2]
                j = int(np.argmin(np.linalg.norm(centers[k]-yz, axis=1)))
                uv = (yz-centers[k, j]) @ np.array(poses[k][j].rotation)[1:, :2]
                col, row = np.rint(uv / cfg["pixel_pitch_mm"]+[77.5, 221.5]).astype(int)
                if not (0 <= col < 156 and 0 <= row < 444):
                    break
                raw.append([encode(k, j, int(col), int(row))])
                hits.append(dict(layer=k, firstChildRawHitIndex=k,
                                 nominalWindow=dict(relativeWindow=0), parentRawHitIndices=[k]))
            if len(hits)==6:
                rows.append(dict(run=120, tfID=tf, eventID=0, nLayers=6, alignmentVersion=0,
                                 eventIdentification="time", hits=hits, rawHits=raw))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "run-120-test"
            output = root / "result"
            source.mkdir()
            output.mkdir()
            (source/"children.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
            (source/"geometry.json").write_bytes(cold.NOMINAL.read_bytes())
            manifest = dict(daq_planes=cfg["daq_planes"], sha256={"geometry.json": cold._digest(cold.NOMINAL)},
                            config=dict(run_number=120, clustering=True, active_layers=list(range(6)),
                                        unfolder=dict(event_identification="time", search_time_ns=50000)))
            (source/"manifest.json").write_text(json.dumps(manifest))
            (source/"state.json").write_text(json.dumps(dict(
                state="completed", manifest_sha256=cold._digest(source/"manifest.json"))))
            (source/"verification.json").write_text(json.dumps(dict(
                passed=True, geometry_version=0, run_id=source.name, events=len(rows))))
            result = cold.prepare(source, output, split=250)
            self.assertEqual(result["run"], 120)
            self.assertEqual(result["nominal_sha256"], cold._digest(output/"survey.json"))
            self.assertEqual(result["v0_sha256"], cold._digest(output/"geometry.json"))
            self.assertLess(result["holdout_final"]["median_um"], 15.)
            np.testing.assert_allclose(result["layer_x_mm"], true_x, atol=.15)
            (source/"manifest.json").write_text(json.dumps(manifest, indent=2))
            with self.assertRaisesRegex(ValueError, "verified"):
                cold.prepare(source, output, split=250)

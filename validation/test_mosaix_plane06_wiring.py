"""Plane 06 tracking configuration follows the beam order in geometry.json."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration import mosaix_run_control as rc
from geometry.mosaix.planes import inserted, PLANE06
from mosaixReplayer.mxcr_export import header
from mosaixReplayer.mxcr_filesink import load_sources
from mosaixReplayer.plane06_config import prepare


class Plane06Wiring(unittest.TestCase):
    def test_permuted_beam_order(self):
        for order in ([1, 0, 2, 6, 3, 4], [1, 0, 6, 2, 3, 4]):
            for mode in (None, False, True, "endpoints"):
                with self.subTest(order=order, mode=mode), TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    geometry = dict(inserted(375), daq_planes=order)
                    (folder / "geometry.json").write_text(json.dumps(geometry))
                    rows = []
                    for plane in sorted(PLANE06):
                        path = folder / f"{plane}.mxcr"
                        chip = f"chip-{plane}"
                        path.write_bytes(header(dict(source=dict(chip_name=chip),
                            acquisition=dict(clock_hz=40000000, sync_interval_cycles=2000))))
                        rows.append(dict(plane=plane, chip=chip, file=path.name,
                                         gta_to_logical_tile=list(range(12))))
                    (folder / "wiring.json").write_text(json.dumps(rows))
                    if mode == "endpoints":
                        prepare(folder, 93, 0, require_endpoints=True, tracks_per_batch=100)
                    else:
                        prepare(folder, 93, 0, track_plane06=mode)
                    sources = load_sources(folder / "planes.json")
                    self.assertEqual([row["plane"] for row in sources], order)
                    self.assertEqual([row["chip"] for row in sources], [f"chip-{p}" for p in order])
                    run = json.loads((folder / "run.json").read_text())
                    rc._validate(run)
                    self.assertEqual(run["active_layers"], list(range(6)))
                    self.assertEqual(run["monitoring"]["reference_layer"], 1)
                    self.assertTrue(run["monitoring"]["builder_acquisition"])
                    self.assertEqual(run["alignment"].get("min_layers"), 5 if mode in (None, "endpoints") else None)
                    self.assertEqual(run["alignment"].get("require_endpoints", False), mode == "endpoints")
                    self.assertNotIn("fit_only", run["alignment"])
                    self.assertNotIn("online", run["alignment"])
                    self.assertEqual(run["alignment"]["accepted_tracks_per_batch"],
                                     100 if mode == "endpoints" else 1000)
                    params = rc._parameters(run, folder)
                    expected = 63 ^ (1 << order.index(6)) if mode is False else 63
                    self.assertEqual(params.get("MosaixTimeframeSplitter:tracking_layer_mask", 63),
                                     expected)
                    self.assertEqual(params.get("MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask", 63),
                                     expected)

    def test_other_plane_set_rejected(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            geometry = dict(inserted(375), daq_planes=[1, 0, 2, 7, 3, 4])
            (folder / "geometry.json").write_text(json.dumps(geometry))
            with self.assertRaisesRegex(ValueError, "Expected Plane 06 geometry"):
                prepare(folder, 93, 0)

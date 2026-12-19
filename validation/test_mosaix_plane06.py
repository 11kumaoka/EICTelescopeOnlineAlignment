"""Separate the six sensitive layers from the seven installed plane identities."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geometry.mosaix import Geometry, encode
from geometry.mosaix.planes import inserted, PLANE06
from mosaixReplayer.mxcr_filesink import load_sources
from mosaixReplayer.plane_map import logical_rows
from visualization.mosaix.server import run_planes


class Plane06(unittest.TestCase):
    def test_optional_transverse_flip(self):
        base = Geometry(inserted(375))
        flipped = Geometry(inserted(375, flip_plane06_x=True))
        flipped.compact(acts_metadata=True)
        for layer in range(6):
            for tile in range(12):
                for col, row in ((0, 0), (155, 443), (39, 237)):
                    x, y, z = base.pixel_global(layer, tile, col, row)
                    expected = (x, -y if layer == 3 else y, z)
                    actual = flipped.pixel_global(layer, tile, col, row)
                    for a, b in zip(actual, expected):
                        self.assertAlmostEqual(a, b, places=10)
        with self.assertRaises(ValueError):
            Geometry(dict(Geometry().config, flip_plane06_x=True))

    def test_replay_wiring(self):
        from mosaixReplayer.mxcr_export import header
        from mosaixReplayer.plane06_config import prepare
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'geometry.json').write_text(json.dumps(inserted(375)))
            rows = []
            for p in sorted(PLANE06):
                chip = f'fixture-{p}'
                path = root/f'{p}.mxcr'
                path.write_bytes(header(dict(source=dict(chip_name=chip),
                                             acquisition=dict(clock_hz=40000000, sync_interval_cycles=2000))))
                rows.append(dict(plane=p, file=path.name, chip=chip, gta_to_logical_tile=list(range(11,-1,-1))))
            for override in [dict(chip='wrong'), dict(gta_to_logical_tile=[]), dict(plane=5),
                             dict(active_gta=[0]), dict(file=rows[0]['file'])]:
                (root/'wiring.json').write_text(json.dumps(rows[:-1]+[dict(rows[-1], **override)]))
                with self.assertRaises(ValueError):
                    prepare(root, 42, 6)
                self.assertFalse((root/'planes.json').exists())
            (root/'wiring.json').write_text(json.dumps(rows))
            prepare(root, 42, 6)
            self.assertEqual(load_sources(root/'planes.json')[3]['chip'], 'fixture-6')
            run = json.loads((root/'run.json').read_text())
            self.assertEqual(run['monitoring']['reference_layer'], 3)
            self.assertEqual(run['active_layers'], list(range(6)))
            self.assertNotIn('layers', run['tracking'])
            self.assertEqual(run['alignment']['min_layers'], 5)
            with self.assertRaises(FileExistsError):
                prepare(root, 42, 0)
            for include in (False, True):
                (root/'planes.json').unlink()
                (root/'run.json').unlink()
                prepare(root, 43, 0, track_plane06=include)
                run = json.loads((root/'run.json').read_text())
                self.assertNotIn('min_layers', run['alignment'])
                self.assertEqual(run['tracking'].get('layers', list(range(6))),
                                 list(range(6)) if include else [0,1,2,4,5])

    def test_layout(self):
        for x in (370., 375., 380.):
            geo = Geometry(inserted(x))
            self.assertEqual([geo.layer_pose(i).translation[0] for i in range(6)],
                             [250, 300, 350, x, 400, 450])
            for acts in (True, False):
                tree = geo.compact(acts_metadata=acts)
                self.assertEqual(len(tree.findall(".//module_component[@sensitive='true']")), 72)
                self.assertEqual(len(tree.findall(".//module_component[@sensitive='false']")), 12)
                last = tree.find(".//layer[@id='6']")
                self.assertEqual(last.find("rphi_layout").get('rc'), '500*mm')
            self.assertEqual(geo.encode(3, 1, 20, 70), encode(3, 1, 20, 70))
        self.assertEqual(len(Geometry().compact().findall('.//layer')), 6)
        for invalid in (None, 350, 400, 351, float('nan')):
            with self.assertRaises(ValueError):
                inserted(invalid)

    def test_unordered_sources(self):
        rows = [dict(plane=p, chip=f'chip{p}', method='connect', file=f'{p}.mxcr',
                     endpoint=f'tcp://127.0.0.1:{5600+p}', active_gta=[p]) for p in sorted(PLANE06)]
        plan = dict(daq_planes=list(PLANE06), sources=rows, layers=rows[::-1])
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'config.json'
            path.write_text(json.dumps(plan))
            for i,(src, row) in enumerate(zip(load_sources(path), logical_rows(plan,'layers'))):
                self.assertEqual(src['layer'], i)
                self.assertEqual(src['plane'], PLANE06[i])
                self.assertEqual(src['file'].name, f'{PLANE06[i]}.mxcr')
                self.assertEqual(src['endpoint'], row['endpoint'])
                self.assertEqual(row['active_gta'], [PLANE06[i]])
                self.assertEqual(row['layer'], i)
        crossed = [dict(row) for row in rows]
        crossed[3]['endpoint'], crossed[5]['endpoint'] = crossed[5]['endpoint'], crossed[3]['endpoint']
        for key in ('layers', 'sources'):
            with self.assertRaisesRegex(ValueError, 'endpoints'):
                logical_rows(dict(plan, layers=crossed), key)
        for bad in (rows[:-1], rows+[rows[0]], rows[:-1]+[dict(plane=5)],
                    rows[:-1]+[dict(plane=6, layer=3)]):
            with self.assertRaises(ValueError):
                logical_rows(dict(plan,layers=bad),'layers')
        with self.assertRaises(ValueError):
            logical_rows(dict(layers=rows),'layers')

    def test_passive_is_not_a_timing_source(self):
        from simulation.timeframe_response import load_mosaix_adapter
        response = json.loads(Path("simulation/config/mosaix_timeframe_response.json").read_text())
        sensors = [f"layer{i}" for i in range(6)]
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"test.xml"
            tree = Geometry(inserted(375)).compact()
            tree.write(path)
            load_mosaix_adapter(path, response, sensors)
            tree.find(".//module_component[@sensitive='false']").set("sensitive", "true")
            tree.write(path)
            with self.assertRaises(ValueError):
                load_mosaix_adapter(path, response, sensors)

    def test_mapping_mismatch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'geometry.json').write_text(json.dumps(inserted(375)))
            self.assertEqual(run_planes(root), PLANE06)
            (root/'builder').mkdir()
            (root/'builder/daq_planes.json').write_text(json.dumps(dict(daq_planes=list(range(6)))))
            with self.assertRaises(ValueError):
                run_planes(root)

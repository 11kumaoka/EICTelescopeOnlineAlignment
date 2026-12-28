"""Selection, extrapolation, rollback state, stage separation and gauges."""
from itertools import combinations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from calibration.alignment.mosaix import layer_sets, settings, model, layer_moves, geometry
from calibration.alignment.mosaix_coarse import reference_pairs, reference_quality
from calibration.alignment.mosaix_holdout import restore
from geometry.mosaix import encode, load_config
from validation.mosaix_reference_stages import stages
from validation.mosaix_references import closure, CONFIGS


class References(unittest.TestCase):
    def test_all_pairs(self):
        hits = [dict(layer=i, cell=encode(i,0,0,0), start=[1,10], duration=[1,20000],
                     xyz=[250+50*i,i,-2*i]) for i in range(6)]
        for a,b in combinations(range(6),2):
            cfg = dict(fixed_layers=[b,a],mode='yzrx')
            labels = model(cfg)
            refs, pairs = reference_pairs([dict(hits=hits)],cfg)
            self.assertEqual(tuple(refs[0]),(0,hits[a]['cell'],hits[b]['cell']))
            self.assertEqual(set(pairs),set(range(6))-{a,b})
            self.assertEqual(len(labels),12)
            for i,p in pairs.items():
                np.testing.assert_allclose(p.predicted,p.measured,atol=1e-12)
                self.assertEqual(labels[800004+100*i],(i,'Rx'))
            bad = [dict(hits=hits+[hits[a]])]
            self.assertEqual(len(reference_pairs(bad,cfg)[0]),0)

    def test_subset(self):
        cfg = settings(CONFIGS[2])
        self.assertEqual(list(model(cfg)),[800002,800003,800004,800502,800503,800504])
        self.assertEqual(len(model({})),8)
        self.assertEqual(set(layer_moves([dict(layer=5,axis='Y',value=.02)])),{'5'})

    def test_five_plane(self):
        cfg = settings(Path("calibration/alignment/config/mosaix_five_yz.json"))
        self.assertEqual(cfg["active_layers"], list(range(5)))
        self.assertEqual(layer_sets(cfg), ((0, 4), (1, 2, 3)))
        self.assertEqual(len(model(cfg)), 6)
        for invalid in (dict(cfg, fixed_layers=[0, 5]), dict(cfg, target_layers=[1, 5])):
            with self.assertRaises(ValueError):
                layer_sets(invalid)

    def test_endpoint_selection_settings(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'alignment.json'
            def parse(**options):
                config = dict(schema='mosaix-layer-rigid-v1', mode='yz', fixed_layers=[0, 5])
                path.write_text(json.dumps({**config, **options}))
                return settings(path)
            self.assertEqual(parse(), {})
            self.assertEqual(parse(require_endpoints=False), {})
            any_five = parse(min_layers=5)
            self.assertEqual(any_five, dict(min_layers=5))
            self.assertEqual(parse(min_layers=5, require_endpoints=False), any_five)
            both = parse(min_layers=5, fixed_layers=[5, 0], require_endpoints=True)
            self.assertEqual(both, dict(min_layers=5, require_endpoints=True))
            self.assertEqual(model(both), model(any_five))
            for bad in (dict(), dict(min_layers=6), dict(min_layers=5, fixed_layers=[1, 4]),
                        dict(min_layers=5, active_layers=[0, 1, 2, 3, 5])):
                with self.assertRaises(ValueError):
                    parse(require_endpoints=True, **bad)
            for invalid in (0, 1, 'true', None):
                with self.assertRaises(ValueError):
                    parse(min_layers=5, require_endpoints=invalid)

    def test_invalid(self):
        for bad in ([0,0],[1],[],[0,1,2],[0,6],[True,2],[0,1.5],[-1,0]):
            with self.assertRaises(ValueError):
                layer_sets(dict(fixed_layers=bad))
        for bad in ([0],[5],[],[1,1],[3,7]):
            with self.assertRaises(ValueError):
                layer_sets(dict(target_layers=bad))

    def test_rollback(self):
        config = load_config()
        restore(config,dict(cumulative_mm={'0':[0,.001,0],'5':[0,0,.003]},
                            rotation_history_rad=[{'5':[.0001,0,0]}]))
        actual = geometry(config)
        self.assertAlmostEqual(actual.layer_pose(0).translation[1],.001)
        self.assertAlmostEqual(actual.layer_pose(5).translation[2],.003)
        self.assertNotEqual(actual.tile_pose(5,0).rotation,geometry(load_config()).tile_pose(5,0).rotation)

    def test_unsafe(self):
        refs = np.tile([0,1,2],(1000,1))
        checks = reference_quality(refs,(2,3),{})
        self.assertFalse(checks['lever_arm'])
        self.assertFalse(checks['occupancy'])
        self.assertFalse(checks['matches'])

    def test_disjoint_stages(self):
        with TemporaryDirectory() as tmp:
            cfg = Path(tmp)/'plan.json'
            stage = dict(alignment=str(CONFIGS[1]),training=43,holdout=44)
            cfg.write_text(json.dumps(dict(schema='mosaix-offline-stages-v1',stages=[stage,stage])))
            with self.assertRaises(ValueError):
                list(stages(cfg))

    def test_gauge(self):
        state = np.array([[.2+.1*i,.3-.2*i,.001] for i in range(6)])
        result = closure(state)
        self.assertGreater(max(result['edge_um']),100.)
        self.assertLess(max(result['relative_edge_um']),1.e-9)

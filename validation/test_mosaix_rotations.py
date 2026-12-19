import unittest
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import estimates, geometry, layer_moves, model
from calibration.alignment.mosaix_holdout import restore
from calibration.alignment.mosaix_quality import fit_checks, policy
from geometry.mosaix import load_config


class RotationTest(unittest.TestCase):
    def test_modes(self):
        rules = policy(Path('calibration/alignment/config/mosaix_quality.json'))
        for mode, n in [('yz', 8), ('Rx', 4), ('Ry', 4), ('Rz', 4), ('yzrx', 12), ('full', 20)]:
            identity = dict(mode=mode)
            labels = model(identity)
            self.assertEqual(len(labels), n)
            params = estimates(labels, dict.fromkeys(labels, .001), dict.fromkeys(labels, .00001))
            fit = dict(identity=identity, estimates=params, exit_code=0, rank=n, accepted_tracks=1000,
                       pede_status='0', status='fitted')
            self.assertEqual(all(fit_checks(fit, rules).values()), mode in ('yz', 'yzrx'))
            for e in params:
                self.assertIn(e['layer'], range(1, 5))
                self.assertNotEqual(e['axis'], 'X')
                self.assertEqual(e['unit'], 'rad' if e['label'] % 100 >= 4 else 'mm')
            if mode == 'yzrx':
                params[2]['value'] = .007
                self.assertFalse(fit_checks(fit, rules)['increment_limit'])

    def test_noncommuting_snapshot(self):
        config = load_config()
        replay = load_config()
        history = []
        cumulative = {str(i): [0., 0., 0.] for i in range(1, 5)}
        for axis in ('Rx', 'Rz', 'Ry'):
            moves = layer_moves([dict(layer=2, axis=axis, value=.005), dict(layer=2, axis='Y', value=.002)])
            config['updates'].append(moves)
            history.append({k: v['rotation_vector_rad'] for k, v in moves.items()})
            cumulative['2'][1] += .002
        restore(replay, dict(rotation_history_rad=history, cumulative_mm=cumulative))
        actual, expected = geometry(replay), geometry(config)
        for layer in range(6):
            for tile in range(12):
                a, b = actual.tile_pose(layer, tile), expected.tile_pose(layer, tile)
                np.testing.assert_allclose(a.translation, b.translation, atol=1e-12, rtol=0)
                np.testing.assert_allclose(a.rotation, b.rotation, atol=1e-12, rtol=0)

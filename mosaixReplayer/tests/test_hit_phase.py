import random
import unittest
from dataclasses import replace

from mosaixReplayer.hit_time import CalibrationConfig, correlate, estimate


class PhaseTests(unittest.TestCase):
    cfg = CalibrationConfig(layers=(0, 1, 2, 4), radius=16, phase_tolerance=.25)

    def test_half_bin_tie_and_separated_competitor(self):
        left = set(range(0, 4000, 40))
        right = {w+5+(w//40)%2 for w in left}
        q = correlate(left, right, (0, 4000), 16, self.cfg)
        self.assertEqual((q['phase'], q['signal_bins'], q['reasons']), (5.5, [5, 6], []))
        for shift in (2, 10):
            score = correlate(left, right | {w-shift for w in right}, (0, 4000), 16, self.cfg)
            self.assertIn('competing_peak', score['reasons'])

    def test_single_peak_competes_with_remote_split(self):
        left = set(range(0, 4000, 40))
        right = {w-3 for w in left} | {w+5+(w//40)%2 for w in left}
        q = correlate(left, right, (0, 4000), 16, self.cfg)
        self.assertIn('competing_peak', q['reasons'])

    def test_validation_can_reject_phase_change_with_same_integer(self):
        data = {i: {} for i in self.cfg.layers}
        for phase, (lo, hi) in enumerate(self.cfg.intervals(0)):
            for j, w in enumerate(range(lo, hi, 20)):
                for i in data:
                    shift = int(i == 4 and phase and j%5 < 2)
                    data[i][w+shift] = {(i, j, 1)}
        # Avoid aliases of the artificial train inside the pair search.
        cfg = replace(self.cfg, radius=8)
        result = estimate(data, cfg)
        self.assertIsNone(result['offsets'])
        self.assertIn('inconsistent_lag', result['phases']['validation']['pairs']['0-4']['reasons'])

    def test_noise_only_and_invalid_tolerance(self):
        for seed in range(20):
            rng = random.Random(seed)
            rows = {i: {w: {(i, w%100, 0)} for w in rng.sample(range(4200), 500)}
                    for i in self.cfg.layers}
            self.assertIsNone(estimate(rows, self.cfg)['offsets'])
        for value in (0, -.1, .5):
            with self.assertRaises(ValueError):
                replace(self.cfg, phase_tolerance=value)

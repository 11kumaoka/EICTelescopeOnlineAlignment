"""The diagnostic must not need truth labels, candidates, or a live mailbox."""
import unittest

import numpy as np

from calibration.alignment.mosaix_coarse import Pairs, estimate, peak, rotation, synchronized
from geometry.mosaix import encode


class CoarseTest(unittest.TestCase):
    def hit(self, layer, start=(1, 100), duration=(1, 20000)):
        return dict(layer=layer, cell=encode(layer, 0, 0, 0), xyz=[250+layer*50, 0., 0.],
                    start=start, duration=duration)

    def test_window_identity(self):
        hits = [self.hit(0), self.hit(5, start=(2, 200)), self.hit(1, start=(2, 100)),
                self.hit(2, duration=(1, 40000)), self.hit(3)]
        group, = synchronized(dict(hits=hits))
        self.assertEqual(list(map(len,group)), [1,0,0,1,0,1])
        hits.append(self.hit(0))
        self.assertFalse(list(synchronized(dict(hits=hits))))

    def test_competing_peaks_and_missing_signal(self):
        for values in (np.repeat([[1., 1.], [-1., 1.]], 100, axis=0),
                       np.repeat([[16., 0.]], 100, axis=0), np.zeros((29,2))):
            with self.assertRaises(ValueError):
                peak(values)

    def test_off_center_rotation_and_clutter(self):
        rng = np.random.default_rng(103)
        reference = rng.normal([1.,5.], [5.,2.], (1000,2))
        for sign in (-1.,1.):
            pivot = np.array([10.,-10.])*sign
            measured = reference @ rotation(.005*sign).T+pivot
            # A second hit far from the peak, plus two nearly tied associations.
            rows = np.vstack([measured, measured[:100]+[1.,-2.], measured[:2]+.001])
            indices = np.r_[0:1000,0:100,0:2]
            fit, use = estimate(Pairs(indices, rows, reference[indices], indices), pivot)
            np.testing.assert_allclose(fit['translation_mm'][1:], -pivot, atol=1e-9)
            self.assertAlmostEqual(fit['rotation_vector_rad'][0], -.005*sign)
            self.assertEqual(fit['matched'], 998)
            self.assertFalse(use[1000:].any())

    def test_no_rx_leverage(self):
        x = np.ones((100,2))
        with self.assertRaisesRegex(ValueError, 'leverage'):
            estimate(Pairs(np.arange(100), x, x, np.arange(100)), np.zeros(2))

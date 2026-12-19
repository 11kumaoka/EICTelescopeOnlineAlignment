import unittest

import numpy as np

from calibration.alignment.mosaix import geometry
from calibration.alignment.versioned_pede import normalized_spectrum
from geometry.mosaix import Geometry, decode
from validation.check_mosaix_displacements import layout
from validation.check_mosaix_rotations import startup
from validation.mosaix_navigation import probes


class SensitivityTest(unittest.TestCase):
    def test_column_units(self):
        h = np.array([[4., 3.], [3., 9.]])
        for scale in [[1., 1.], [1000., .001]]:
            result = normalized_spectrum(h*np.outer(scale, scale))
            np.testing.assert_allclose(result['eigenvalues'], [.5, 1.5])
            self.assertAlmostEqual(result['condition_number'], 3.)
        with self.assertRaises(ValueError):
            normalized_spectrum(np.diag([0., 1.]))

    def test_single_layer(self):
        nominal = Geometry()
        for angle in [0., .001]:
            geo = geometry(startup('yzrx', angle, 2))
            for layer in range(6):
                a, b = geo.layer_pose(layer), nominal.layer_pose(layer)
                self.assertEqual(a.translation, b.translation)
                self.assertEqual(a.rotation != b.rotation, layer == 2 and angle != 0.)

    def test_envelopes_and_rays(self):
        nominal = Geometry()
        for axis in 'YZ':
            for um in [0, 3, 100, 1000, 5000, 10000]:
                config, rejected = layout(axis, um)
                self.assertEqual(bool(rejected), um >= 5000)
                geo = geometry(config)
                for i in range(6):
                    for j in range(12):
                        delta = np.subtract(geo.tile_pose(i, j).translation, nominal.tile_pose(i, j).translation)
                        expected = np.zeros(3)
                        if i == 2:
                            expected['XYZ'.index(axis)] = um/1000
                        np.testing.assert_allclose(delta, expected, atol=1e-10)
                rays = list(probes(config))
                self.assertTrue(rays)
                for ray in rays:
                    yz = np.array([geo.pixel_global(*decode(cell))[1:] for cell in ray])
                    self.assertLess(np.ptp(yz, axis=0).max(), .023)

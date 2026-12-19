"""The Air coordinate change must never perturb any requested sensitive pose."""
import unittest

import numpy as np

from calibration.alignment.mosaix import geometry
from geometry.mosaix.model import layer_frame, module_placement, nominal_tiles
from geometry.transforms import axis_rotation
from validation.check_mosaix_coarse import injected, shifts


class MicroRotationTest(unittest.TestCase):
    def test_all_sensitive_frames(self):
        for angle in (0., 1.e-9, -2.524e-7, 9.e-7, -1.e-6, 1.e-5, .005):
            config = injected(shifts(10000, -10000, angle*1000, True))
            geo = geometry(config)
            tree = geo.compact()
            for i, radius in enumerate(config['layer_x_mm']):
                tilting = 0 < abs(angle) <= 2.e-6 and i in (1,2,3,4)
                nominal = layer_frame(radius, i)
                tilt, components = module_placement(radius, i, geo.layer_pose(i), nominal_tiles(i,config))
                self.assertEqual(bool(tilt), tilting)
                layout = tree.findall('.//rphi_layout')[i]
                self.assertEqual(float(layout.get('phi_tilt')), tilt)
                module = nominal.updated(axis_rotation('z',tilt),pivot=nominal.translation)
                for t, component in enumerate(components):
                    sensor = module @ component
                    expected = geo.tile_pose(i,t)
                    np.testing.assert_allclose(sensor.rotation,expected.rotation,atol=1e-14,rtol=0)
                    np.testing.assert_allclose(sensor.translation,expected.translation,atol=1e-12,rtol=0)

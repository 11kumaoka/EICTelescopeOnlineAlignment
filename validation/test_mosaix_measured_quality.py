"""Clock and spatial controls for the measured Offline diagnostics."""
import unittest

import numpy as np

from geometry.mosaix import Geometry,encode
from validation.mosaix_measured_quality import address, periodic, STRIDE
from validation.mosaix_measured_pairs import correlate
from validation.mosaix_measured_diagnostics import uniform
from validation.mosaix_measured_holdout import score_holdout
from calibration.alignment.mosaix_coarse import Pairs


class MeasuredQuality(unittest.TestCase):
    def test_half_open_trigger_coverage(self):
        keep,keys = periodic(np.array([9,10,22,23,33,34]),np.array([10,23,34]))
        self.assertEqual(keep.tolist(),[False,True,True,True,True,False])
        self.assertEqual(keys.tolist(),[0,12,STRIDE,STRIDE+10])

    def test_address(self):
        for tile in range(12):
            self.assertEqual(address(((tile*156+155)*444+443)),(tile,155,443))

    def test_uniform_is_local(self):
        geo = Geometry()
        xyz = np.array(geo.pixel_global(0,1,12,37))
        h = dict(cell=encode(0,1,12,37),xyz=xyz)
        data = [(None,[h,h])]
        uniform(data)
        np.testing.assert_allclose((h['xyz']+xyz)/2,geo.tile_pose(0,1).translation)
        uniform(data)
        np.testing.assert_allclose(h['xyz'],xyz)

    def test_exact_coincidence_and_sideband(self):
        data = []
        for i in range(6):
            h = dict(layer=i,cell=encode(i,1,2,3),start=[0,1],duration=[1,20000],xyz=[250+i*50,0,0])
            data.append((np.array([0,16,32,32]),np.array([h]*4,dtype=object)))
        row,refs,_ = correlate(data,(0,5),0,20)
        self.assertEqual(row['coincident'],3)
        self.assertEqual(len(refs),2)
        self.assertFalse(row['quality']['complete'])

    def test_validation_counts_once(self):
        p = Pairs(np.array([0,0,1]),np.ones((3,2)),np.zeros((3,2)),np.arange(3))
        m = score_holdout(p,dict(translation_mm=[0,-1,-1],rotation_vector_rad=[0,0,0]))
        self.assertEqual(m['before']['references'],0)
        self.assertEqual(m['after']['references'],2)

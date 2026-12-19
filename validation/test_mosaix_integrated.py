"""Offline Coarse validation and strict Fine application guards."""
import unittest
from unittest.mock import patch

import numpy as np

from calibration.alignment.mosaix_coarse import Pairs
from validation import check_mosaix_integrated as study


class IntegratedTest(unittest.TestCase):
    def test_coarse_gate(self):
        limits = study.read(study.CONFIG/'mosaix_lifecycle.json')
        before = dict(run=43, input_sha256='abc', clean=1600, efficiency=0.)
        after = dict(before, ckf6=1400, efficiency=.875,
                     selected=dict(n=1420, mean_rms_um=.3, chi2_ndf=1.05))
        self.assertTrue(study.coarse_gate(before, after, limits))
        self.assertFalse(study.coarse_gate(dict(before, efficiency=.87), after, limits))
        self.assertFalse(study.coarse_gate(before, dict(after, selected=None), limits))
        self.assertFalse(study.coarse_gate(before, dict(after, ckf6=12), limits))
        with self.assertRaises(ValueError):
            study.coarse_gate(before, dict(after, input_sha256='changed'), limits)

    def test_first_thousand_and_pivot(self):
        points = np.random.default_rng(22).normal(size=(2000, 2))*2
        hits = points.copy()
        hits[1000:] += 1
        pairs = {i:Pairs(np.arange(len(hits)), hits, points, np.arange(len(hits))) for i in range(1, 5)}
        offsets = study.shifts(10000, -10000, 5, True)
        candidate, fit, _ = study.propose(offsets, pairs)
        for i, v in candidate.items():
            self.assertEqual(fit[str(i)]['matched'], 1000)
            np.testing.assert_allclose(v, 0., atol=1.e-6)

    def test_warning_or_failed_confirmation_blocks_application(self):
        with patch.object(study, 'sufficient', return_value=True), patch.object(
                study, 'physics_checks', side_effect=lambda m, r:m):
            good = dict(bias_gain=True, chi2_gain=True)
            self.assertFalse(study.eligible(dict(warning=False), good, good, {}))
            self.assertFalse(study.eligible(dict(warning=True), good, dict(chi2_gain=False), {}))
            self.assertTrue(study.eligible(dict(warning=True), good, good, {}))

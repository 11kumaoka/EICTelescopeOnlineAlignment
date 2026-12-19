"""Simulation controls for occupancy, truth isolation and small rotations."""
import unittest

import numpy as np

from calibration.alignment.mosaix_coarse import reference_pairs, require_layers
from geometry.mosaix import encode
from validation.mosaix_positive import diagnostic_pose
from validation.mosaix_robustness import correct, overlay


def particle(index):
    return dict(tf=index, hits=[
        dict(cell=encode(layer, 0, index, 1), layer=layer, xyz=[250+50*layer, 0., 0.],
             start=[index, 20000], duration=[1, 20000]) for layer in range(6)])


class PositiveTest(unittest.TestCase):
    def test_ambiguous_endpoints_do_not_seed(self):
        events = [particle(0), particle(1)]
        data, groups = overlay(events, 1., 0., 0., 12)
        self.assertEqual(len(groups), 1)
        refs, rows = reference_pairs(data)
        self.assertEqual(len(refs), 0)
        with self.assertRaises(ValueError):
            require_layers(rows)

    def test_loss_and_noise(self):
        events = [particle(i) for i in range(12)]
        data, _ = overlay(events, 0., 0., 1., 33)
        self.assertFalse(any(e['hits'] for e in data))
        data, _ = overlay(events, 0., 1., 1., 33)
        self.assertTrue(any(e['hits'] for e in data))
        self.assertTrue(all(len(e['hits']) == 6 for e in events))

    def test_truth_requires_same_primary(self):
        truth = [{1, 2, 3}, {4, 5, 6}]
        groups = [range(2)]
        self.assertTrue(correct(truth, groups, [0, 1, 2], 3))
        self.assertFalse(correct(truth, groups, [0, 1, 2], 6))
        self.assertFalse(correct(truth, groups, [0, 1, 4]))

    def test_diagnostic_cannot_modify_proposal(self):
        original = {1: np.array([.001, -.001, 2.524e-7]), 2: np.array([0., 0., -2.e-6])}
        diagnostic = diagnostic_pose(original)
        self.assertEqual(original[1][2], 2.524e-7)
        self.assertEqual(diagnostic[1][2], 0.)
        np.testing.assert_array_equal(original[2], diagnostic[2])

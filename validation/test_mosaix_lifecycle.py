import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_lifecycle import (Worker, Exhausted, convergence, degradation,
                                                   validate_policy, verify_pool)
from calibration.alignment.mosaix_quality import policy
from research_common import digest


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        directory = Path('calibration/alignment/config')
        self.rules = policy(directory/'mosaix_quality.json')
        self.rules['lifecycle'] = read(directory/'mosaix_lifecycle.json')
        validate_policy(self.rules)
        stats = dict(n=1200, mean_rms_um=.28, chi2_ndf=1.08, residual_rms_um=6.5)
        before = dict(all=stats, common=stats.copy())
        paired = dict(bias_gain_um=.06, bias_se_um=.055, chi_gain=.001, chi_se=.001,
                      acceptance_change=0., acceptance_se=.003, outliers_per_resolved_change=0.,
                      outliers_per_resolved_se=.005, projection=.6)
        self.metrics = dict(before=before, after=copy.deepcopy(before), paired=paired)
        self.estimates = [dict(value=.0005, error=.00027) for _ in range(8)]

    def classify(self):
        return convergence(self.metrics, self.estimates, self.rules)

    def test_precise_plateau(self):
        self.assertEqual(self.classify(), 'precise_plateau')
        self.metrics['before']['common']['n'] = 990
        self.assertEqual(self.classify(), 'insufficient_statistics')

    def test_no_gain_is_not_enough(self):
        self.metrics['before']['all']['mean_rms_um'] = .9
        self.assertEqual(self.classify(), 'no_significant_improvement')
        self.metrics['before']['all']['mean_rms_um'] = .25
        self.metrics['before']['common']['chi2_ndf'] = 1.4
        self.assertEqual(self.classify(), 'no_significant_improvement')

    def test_confidence_bounds(self):
        self.estimates[0]['value'] = .0023
        self.assertEqual(self.classify(), 'no_significant_improvement')
        self.estimates[0]['value'] = .0001
        self.metrics['paired'].update(bias_gain_um=.19, bias_se_um=.115)
        self.assertEqual(self.classify(), 'no_significant_improvement')
        self.metrics['paired']['bias_se_um'] = .13
        self.assertEqual(self.classify(), 'insufficient_statistics')

    def test_no_rollback_without_pairs(self):
        self.metrics['paired'].update(bias_gain_um=-1., chi_gain=-.03, acceptance_change=-.08)
        self.metrics['after']['all'].update(mean_rms_um=1.4, chi2_ndf=1.15)
        self.assertEqual(degradation(self.metrics, self.rules), ['bias', 'chi2', 'acceptance'])
        self.metrics['before']['common']['n'] = 400
        self.assertEqual(degradation(self.metrics, self.rules), [])

    def test_inclusive_shift_alone(self):
        self.metrics['after']['all'].update(mean_rms_um=1.4, chi2_ndf=1.15)
        self.assertEqual(degradation(self.metrics, self.rules), [])
        self.metrics['paired']['outliers_per_resolved_change'] = .09
        self.assertEqual(degradation(self.metrics, self.rules), ['outliers'])

    def test_invalid_limits(self):
        for key, value in [('consecutive', 0), ('min_pairs', True), ('max_chi_se', float('inf'))]:
            rules = copy.deepcopy(self.rules)
            rules['lifecycle'][key] = value
            with self.assertRaises(ValueError):
                validate_policy(rules)

    def test_one_use(self):
        with TemporaryDirectory() as tmp:
            gate = Worker.__new__(Worker)
            gate.box = Path(tmp)
            path = gate.box/'a'
            path.write_text('sample')
            gate.pool = [dict(role='post', path=str(path), sha256=digest(path))]
            with self.assertRaises(Exhausted):
                gate.reserve('quality', path)
            gate.reserve('post', path)
            with self.assertRaises(Exhausted):
                gate.reserve('post', path)

    def test_cross_role_duplicate(self):
        with TemporaryDirectory() as tmp:
            def sample(run, x):
                path = Path(tmp)/str(run)
                layers = {f'layer{i}': dict(windows=[dict(hits=[dict(tile=0, pixel_x=x, pixel_z=i)])])
                          for i in range(6)}
                path.write_text(json.dumps(dict(run=run, frame=dict(index=0, layers=layers)))+'\nEOS 1\n')
                return dict(run=run, path=path, sha256=digest(path))
            training = sample(42, 0)['path']
            verify_pool(training, [sample(50, 1), sample(51, 2)])
            with self.assertRaisesRegex(ValueError, 'Shared'):
                verify_pool(training, [sample(50, 1), sample(51, 1)])

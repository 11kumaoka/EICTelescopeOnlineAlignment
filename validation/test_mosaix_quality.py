import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from calibration.alignment.mosaix import LABELS
from calibration.alignment.mosaix_approval import publish, read
from calibration.alignment.mosaix_holdout import disjoint
from calibration.alignment.mosaix_quality import WARNING, assess, fit_checks, physics_checks, policy
from research_common import digest


class QualityTest(unittest.TestCase):
    def test_mixed_mille_records(self):
        from calibration.alignment.versioned_pede import independent_solution

        labels = [800102, 800103, 800202, 800203]
        def block(rows, keys):
            return [(0., 1., {i + 1: 1.}, {}) for i in range(4)] + [
                (0., 1., {}, {k: 1.}) for k in keys] + [(0., 1., {}, {})] * (rows - 4 - len(keys))

        full = block(12, labels)
        with patch('calibration.alignment.versioned_pede.records') as records:
            records.return_value = [full, block(10, labels), block(10, labels[2:])]
            independent_solution(None, labels, 3, True, 6, 5)
            with self.assertRaises(ValueError):
                independent_solution(None, labels, 3, True)
            for invalid in (block(8, labels), block(10, labels[1:]), block(10, []),
                            block(10, labels + [800902]), block(12, labels[2:])):
                records.return_value = [full, invalid]
                with self.assertRaises(ValueError):
                    independent_solution(None, labels, 2, True, 6, 5)

    def test_endpoint_mille_records(self):
        from calibration.alignment.versioned_pede import independent_solution

        # Two local intercepts and two slopes. The fixed endpoints carry no global labels.
        def block(missing=None):
            rows = []
            for layer in range(6):
                if layer == missing:
                    continue
                for axis in range(2):
                    label = 800002 + 100 * layer + axis
                    rows.append((0., 1., {axis+1: 1., axis+3: float(layer)},
                                 {label: 1.} if label in LABELS else {}))
            return rows

        labels = list(LABELS)
        with patch('calibration.alignment.versioned_pede.records') as records:
            records.return_value = [block()] + [block(i) for i in range(1, 5)]
            independent_solution(None, labels, 5, True, 6, 5, require_endpoints=True)
            for missing in (0, 5):
                records.return_value = [block(), block(missing)]
                independent_solution(None, labels, 2, True, 6, 5)
                with self.assertRaisesRegex(ValueError, 'endpoint'):
                    independent_solution(None, labels, 2, True, 6, 5, require_endpoints=True)

    def test_five_plane_holdout(self):
        def sample(path, run, column, mask=31, count=5):
            data = dict(timeframe_id=0, run=run, active_layer_mask=mask,
                        hits=[[layer, 0, column, 7, 0] for layer in range(count)])
            path.write_text(json.dumps(data) + "\nEOS 1\n")

        with TemporaryDirectory() as tmp:
            training, holdout = Path(tmp)/"training", Path(tmp)/"holdout"
            sample(training, 42, 20)
            sample(holdout, 50, 21)
            self.assertEqual(disjoint(training, holdout)[0], {0})
            for column, mask, count in [(20, 31, 5), (21, 63, 6), (21, 31, 6)]:
                sample(holdout, 50, column, mask, count)
                with self.assertRaises(ValueError):
                    disjoint(training, holdout)

    def setUp(self):
        self.rules = policy(Path('calibration/alignment/config/mosaix_quality.json'))
        self.fit = dict(exit_code=0, pede_status='0', status='fitted', rank=8, accepted_tracks=1000,
                        estimates=[dict(label=k, value=.003, error=.0003) for k in LABELS])

    def test_status(self):
        self.assertTrue(all(fit_checks(self.fit, self.rules).values()))
        self.fit.update(pede_status='1', warning=WARNING, status='fitted_with_warnings')
        self.assertFalse(fit_checks(self.fit, self.rules)['warning'])
        self.rules['allowed_warning'] = WARNING
        self.assertTrue(all(fit_checks(self.fit, self.rules).values()))
        for change in [dict(exit_code=1), dict(warning='other'), dict(pede_status='2'),
                       dict(rank=7), dict(accepted_tracks=999), dict(status='failed')]:
            self.assertFalse(all(fit_checks(dict(self.fit, **change), self.rules).values()))

    def test_estimates(self):
        first, *others = self.fit['estimates']
        for change in [dict(value=.011), dict(value=-.011), dict(error=0), dict(label=1),
                       dict(value=float('nan')), dict(error=float('inf'))]:
            self.fit['estimates'] = [dict(first, **change), *others]
            self.assertFalse(all(fit_checks(self.fit, self.rules).values()))
        self.fit['estimates'] = others
        self.assertFalse(fit_checks(self.fit, self.rules)['labels'])

    def test_inconsistent_solution_cannot_reach_holdout(self):
        with TemporaryDirectory() as tmp:
            box = Path(tmp)
            job = box/'v0-batch-0'
            job.mkdir()
            args = SimpleNamespace(mailbox=box, batches=box, policy=box/'policy.json')
            publish(args.policy, self.rules)
            publish(box/'active.json', dict(version=0, snapshot_sha256='base',
                                             quality_policy_sha256=digest(args.policy)))
            publish(job/'result.json', dict(self.fit, parent_version=0, batch_sequence=0,
                                             snapshot_sha256='base'))
            candidate = dict(estimates=self.fit['estimates'], result_sha256=digest(job/'result.json'))
            independent = np.zeros(8), np.eye(8)/.0003**2
            module = 'calibration.alignment.mosaix_quality'
            with patch(module+'.build_candidate', return_value=candidate), \
                    patch(module+'.independent_solution', return_value=independent):
                assess(args, job)
            decision = read(job/'quality/decision.json')
            self.assertEqual(decision['status'], 'rejected')
            self.assertFalse(decision['checks']['independent_solution'])
            self.assertNotIn('holdout_started_unix_ns', decision)
            self.assertFalse((box/'parent-0.json').exists())

    def test_paired_checks(self):
        paired = dict(bias_gain_um=1., bias_se_um=.1, chi_gain=.1, chi_se=.01,
                      acceptance_change=0., acceptance_se=.004, outliers_per_resolved_change=0.,
                      outliers_per_resolved_se=.005, projection=0.)
        metrics = dict(before=dict(common=dict(n=900), all=dict(mean_rms_um=2., chi2_ndf=1.2, residual_rms_um=7.)),
                       after=dict(all=dict(mean_rms_um=1., chi2_ndf=1.1, residual_rms_um=6.)), paired=paired)
        self.assertTrue(all(physics_checks(metrics, self.rules).values()))
        for key, change in [('bias_gain', dict(bias_se_um=.4)), ('chi2_gain', dict(chi_gain=0.)),
                            ('reversal', dict(projection=-.3)), ('acceptance', dict(acceptance_change=-.01)),
                            ('outliers', dict(outliers_per_resolved_change=.015))]:
            trial = dict(metrics, paired=dict(paired, **change))
            self.assertFalse(physics_checks(trial, self.rules)[key])

    def test_renumbered_duplicate(self):
        with TemporaryDirectory() as tmp:
            def sample(run, x):
                path = Path(tmp)/str(run)
                hit = dict(tile=0, pixel_x=x, pixel_z=7)
                layers = {f'layer{i}': dict(windows=[dict(hits=[hit])]) for i in range(6)}
                path.write_text(json.dumps(dict(run=run, frame=dict(index=0, layers=layers)))+'\nEOS 1\n')
                return path
            train = sample(42, 1)
            with self.assertRaisesRegex(ValueError, 'Shared'):
                disjoint(train, sample(43, 1))
            self.assertEqual(disjoint(train, sample(43, 2))[0], {0})

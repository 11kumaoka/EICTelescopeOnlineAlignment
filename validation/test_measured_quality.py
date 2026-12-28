"""Measured-run feedback tests on independent, on-disk Mille records."""
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from calibration.alignment import mosaix
from calibration.alignment.measured_quality import assess, validate_policy
from calibration.alignment.mille import profile, records
from research_common import digest


def encode(rows):
    pairs = [(0., 0)]
    for residual, local, global_ in rows:
        pairs.append((residual, 0))
        pairs.extend((d, i) for i, d in enumerate(local, 1) if d)
        # Idealized high-precision fixture for a fully observable rigid test.
        pairs.append((.0002, 0))
        pairs.extend((d, i) for i, d in global_.items() if d)
    n = len(pairs)
    return struct.pack(f'<i{n}d{n}i', -2*n, *(d for d, _ in pairs), *(k for _, k in pairs))


class MeasuredQualityTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.x = [250., 280., 315., 375., 410., 450.]
        self.identity = dict(active_layers=list(range(6)), min_layers=5, require_endpoints=True)

    def batch(self, version, number, step, *, full=20, grouped=False, parallel=False):
        rng = np.random.default_rng(10*version + number)
        stem = f'v{version}-batch-{number}'
        events = []
        dat = self.root/(stem + '.mille.dat')
        mapping = mosaix.model(self.identity)
        with dat.open('wb') as stream:
            for i in range(20):
                tf = 1000*version + 100*number + (i//2 if grouped else i)
                events.append(dict(version=version, run_number=93, record=i, track_index=i,
                                   tf_id=tf, input_sequence=tf, event_number=0))
                rows = []
                y0, z0 = rng.normal(0., 2., 2)
                sy, sz = (0., 0.) if parallel else rng.normal(0., .02, 2)
                for layer, x in enumerate(self.x):
                    if i >= full and layer == 3:
                        continue
                    y, z = y0 + (x-350.)*sy, z0 + (x-350.)*sz
                    # First-order motion of a plane normal to X at (x,0,0).
                    for k, slope in enumerate((sy, sz)):
                        deriv = dict(X=-slope, Y=float(k == 0), Z=float(k == 1),
                                     Rx=y if k else -z, Ry=-z*slope, Rz=y*slope)
                        cols = {label: deriv[axis] for label, (l, axis) in mapping.items() if l == layer}
                        local = (0., 1., 0., x-350.) if k else (1., 0., x-350., 0.)
                        value = sum(step.get(j, 0.) * d for j, d in cols.items())
                        # The common offset is absorbed by each local track refit.
                        rows.append((value + .001*y0, local, cols))
                stream.write(encode(rows))
        doc = dict(schema='mosaix-versioned-mille-batch-v1', run_id='test', run_number=93,
                   status='pending', pede_eligible=True, applied=False, parent_version=version,
                   version=version, identity=self.identity, accepted_tracks=20, batch_size=20,
                   snapshot_sha256='snapshot'+str(version), batch_sequence=number, events=events,
                   fit_id=stem, mille=str(dat), binary_sha256=digest(dat))
        if self.identity.get('fixed_layers') == []:
            doc['layer_x_mm'] = self.x
        path = self.root/(stem + '.complete.json')
        path.write_text(json.dumps(doc))
        return path

    def sample(self, step=None):
        if step is None:
            step = {800202: .005}
        mapping = mosaix.model(self.identity)
        labels = list(mapping)
        q = np.eye(len(labels))
        gauge = {}
        if self.identity.get('fixed_layers') == []:
            from calibration.alignment.mosaix_gauge import basis
            q = basis(self.identity, self.x)
            d = q @ (q.T @ [step.get(k, 0.) for k in labels])
            step = dict(zip(labels, d.tolist()))
            gauge = dict(layer_x_mm=self.x, constraints=len(labels)-q.shape[1], free_parameters=q.shape[1])
        first = self.batch(0, 0, step)
        f = json.loads(first.read_text())
        normal = sum(profile(block, labels, False)[0] for block in records(Path(f['mille'])))
        reduced = q.T @ normal @ q
        errors = np.sqrt(np.diag(q @ np.linalg.inv(reduced) @ q.T)).tolist()
        scale = np.sqrt(reduced.diagonal())
        values = {k: step.get(k, 0.) for k in labels}
        f.update(receipt_sha256=digest(first), rank=q.shape[1], gauge=gauge,
                 estimates=mosaix.estimates(mapping, values, dict(zip(labels, errors))),
                 normalized_normal=dict(condition_number=float(np.linalg.cond(reduced/np.outer(scale, scale)))),
                 data_only_errors=errors, exit_code=0, pede_status='0', status='fitted',
                 holdout_validated=False, warning=None)
        return first, f, step

    def test_approve_and_post_check(self):
        a, fit, step = self.sample()
        b = self.batch(0, 1, step)
        res = assess(a, b, fit)
        self.assertEqual(res['status'], 'quality_approved', res)
        self.assertTrue(all(res['checks'].values()))
        self.assertTrue(res['holdout_validated'])
        json.dumps(res, allow_nan=False)
        post = self.batch(1, 0, {})
        self.assertEqual(assess(a, post, fit, post=True)['status'], 'retained')
        bad = self.batch(1, 1, {k: -v for k, v in step.items()})
        self.assertEqual(assess(a, bad, fit, post=True)['status'], 'rollback')
        self.assertEqual(assess(a, b, fit, post=True)['status'], 'rejected')
        self.assertEqual(assess(a, bad, fit)['status'], 'rejected')

    def test_convergence_needs_two_precise_plateaus(self):
        a, fit, step = self.sample({})
        b = self.batch(0, 1, step)
        res = assess(a, b, fit)
        self.assertEqual(res['status'], 'plateau', res)
        c = self.batch(0, 2, step)
        d = self.batch(0, 3, step)
        next_fit = dict(fit, batch_sequence=2, fit_id='v0-batch-2',
                        receipt_sha256=digest(c), binary_sha256=json.loads(c.read_text())['binary_sha256'])
        self.assertEqual(assess(c, d, next_fit, consecutive=res['consecutive'])['status'], 'converged')
        res = assess(a, b, fit, policy={'max_plateau_bound': {'Y': .00001}})
        self.assertEqual(res['status'], 'rejected')

    def test_only_independent_full_layer_tfs_count(self):
        a, fit, step = self.sample()
        for options in [dict(full=14), dict(grouped=True)]:
            b = self.batch(0, 1, step, **options)
            res = assess(a, b, fit)
            self.assertEqual(res['status'], 'insufficient_statistics', res)
            self.assertLess(res['metrics']['common_tfs'], 15)
        doc = json.loads(b.read_text())
        doc['events'][0]['tf_id'] = 3
        b.write_text(json.dumps(doc))
        self.assertFalse(assess(a, b, fit)['checks']['disjoint'])
        self.assertEqual(assess(a, a, fit)['status'], 'rejected')

    def test_warning_rank_and_weak_modes_rejected(self):
        a, fit, step = self.sample()
        b = self.batch(0, 1, step)
        for options in [dict(warning='bad measurements'), dict(pede_status='1'), dict(exit_code=1),
                        dict(rank=7), dict(normalized_normal=dict(condition_number=1e10)),
                        dict(data_only_errors=[.01]*8), dict(run_id='different')]:
            res = assess(a, b, {**fit, **options})
            self.assertEqual(res['status'], 'rejected', options)
            self.assertFalse(res['holdout_validated'])
        self.assertFalse(assess(a, b, fit, policy={'max_increment': {'Y': .001}})['checks']['increment'])

    def test_tampering_and_adverse_data(self):
        a, fit, step = self.sample()
        b = self.batch(0, 1, {k: -v for k, v in step.items()})
        res = assess(a, b, fit)
        self.assertLess(res['metrics']['gain'], 0.)
        self.assertEqual(res['status'], 'rejected')
        damaged = Path(json.loads(b.read_text())['mille'])
        damaged.write_bytes(damaged.read_bytes()[:-2])
        self.assertEqual(assess(a, b, fit)['status'], 'rejected')

    def test_independent_training_fit_and_data_only_errors(self):
        a, fit, step = self.sample()
        b = self.batch(0, 1, step)
        fit['estimates'][0]['value'] += .0001
        res = assess(a, b, fit)
        self.assertFalse(res['checks']['independent_solution'])
        self.assertEqual(res['status'], 'rejected')
        fit['estimates'][0]['value'] -= .0001
        fit['data_only_errors'][0] *= .01
        self.assertFalse(assess(a, b, fit)['checks']['independent_solution'])

    def test_invalid_policy(self):
        for p in [dict(min_common=True), dict(min_common=1), dict(allowed_warning='any'),
                  dict(max_error={'X': float('inf')}), dict(max_increment={'R': .1})]:
            with self.assertRaises(ValueError):
                validate_policy(p)

    def test_no_fixed_layer_six_dof(self):
        self.identity.update(mode='xyzrxyz', fixed_layers=[], target_layers=list(range(6)))
        a, fit, step = self.sample({800301: .02, 800202: .005, 800103: -.003,
                                    800204: .0005, 800305: -.001, 800406: .002})
        self.assertEqual((len(fit['estimates']), fit['rank']), (36, 27))
        self.assertTrue(all(abs(d) > 0 for d in step.values()))
        b = self.batch(0, 1, step)
        res = assess(a, b, fit)
        self.assertEqual(res['status'], 'quality_approved', res)
        flat = self.batch(0, 2, step, parallel=True)
        self.assertEqual(assess(a, flat, fit)['status'], 'insufficient_statistics')
        fit['gauge']['layer_x_mm'][3] += .5
        self.assertEqual(assess(a, b, fit)['status'], 'rejected')

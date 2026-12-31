"""Closure for one immutable interval, with an independent Pede-format KKT double."""
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from calibration.alignment import mille, mosaix, set_fit, versioned_pede
from research_common import digest, prefix
from validation.test_mosaix_gauge import ALL, X, equalities


class SetFitTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/'mille').mkdir()
        self.binary = self.root/'mille/v0.bin'
        (self.root/'alignment.json').write_text(json.dumps(
            dict(ALL, schema='mosaix-layer-rigid-v1', max_outliers=1)))
        self.status = ['0']
        self.error_scale = 1.

    def sample(self, *, shift=0., spread=.08, n=60, children=1, partial=0,
               centers=X, dx=None, noise=0., yzrx=None, vary_missing=False, bad_first=False,
               balanced=False, drift=False, active=None, fixed=()):
        rng = np.random.default_rng(567)
        layers = len(centers)
        if active is None:
            active = list(range(layers))
        scatter = np.random.default_rng(9).normal(size=(n, layers, 2))*noise
        x = np.asarray(centers) - np.mean(centers)
        if dx is None:
            dx = np.zeros(layers)
        dy = np.zeros(layers)
        dy[2] = shift
        if not fixed:
            u = x[active] - np.mean(x[active])
            dy[active] -= dy[active].mean() + u*(u@dy[active])/(u@u)
        events, tracks = [], []
        with self.binary.open("wb") as stream:
            for i in range(n):
                tf, event = divmod(i, children)
                missing = [active[1 + i % (len(active)-2)] if vary_missing else 3] if i < partial else []
                used = [j for j in active if j not in missing]
                entry = dict(track=0, record=i, used_layers=used, excluded_layers=missing,
                             cholesky_mm=[[.006, 0., .006] for _ in used])
                events.append(dict(run=93, tf=tf, event=event, version=0, tracks=[entry]))
                sy, sz = rng.normal(size=2)*spread
                y0, z0 = rng.normal(size=2)*6.
                if balanced:
                    # Opposite sensor residuals at identical track parameters in each TF.
                    if i % 2 == 0:
                        pair = sy, sz, y0, z0
                    else:
                        sy, sz, y0, z0 = pair
                        scatter[i] = -scatter[i-1]
                residuals = np.column_stack((sy*dx - dy, sz*dx)) + scatter[i]
                if drift:
                    residuals[2, 0] += .02 * (5 * i // n - 2)
                if bad_first and i == 0:
                    residuals[2, 0] += .5
                if yzrx is not None:
                    residuals[:, 0] -= -yzrx[:, 0] + yzrx[:, 2]*(z0+sz*x)
                    residuals[:, 1] -= -yzrx[:, 1] - yzrx[:, 2]*(y0+sy*x)
                tracks.append(dict(tfID=tf, eventID=event, alignmentTracks=[
                    dict(states=[dict(residualMM=residuals[j].tolist()) for j in used])]))
                pairs = [(0., 0)]
                for j in used:
                    u = x[j]
                    y, z = y0+sy*u, z0+sz*u
                    for r, local, cols in [
                            (residuals[j, 0], [1., 0., u, 0.], [sy, -1., 0., z, sy*z, -sy*y]),
                            (residuals[j, 1], [0., 1., 0., u], [sz, 0., -1., -y, sz*z, -sz*y])]:
                        pairs.append((r/.006, 0))
                        pairs.extend((v/.006, k) for k, v in enumerate(local, 1) if v)
                        pairs.append((1., 0))
                        if j not in fixed:
                            pairs.extend((v/.006, k) for k, v in enumerate(cols, 800001+100*j) if v)
                values, labels = zip(*pairs)
                m = len(pairs)
                stream.write(struct.pack(f"<i{m}d{m}i", -2*m, *values, *labels))
        for file, rows in [('mille/events.jsonl', events), ('tracks.jsonl', tracks)]:
            (self.root/file).write_text(''.join(json.dumps(row)+'\n' for row in rows))
        return dy

    def kkt(self, binary, sha, job, labels, *args, constraints, presigma):
        self.assertFalse(job.resolve().is_relative_to(self.root.resolve()))
        self.assertEqual(sha, digest(binary))
        self.assertEqual(presigma, 0.)
        n = len(labels)
        c = equalities(constraints, labels).reshape(-1, n)
        k = len(c)
        normal, rhs = np.zeros((n, n)), np.zeros(n)
        for block in mille.records(binary):
            self.assertTrue(all(row[3].keys() <= set(labels) for row in block))
            a, b, _ = mille.profile(block, labels, require_global_rank=False)
            normal += a
            rhs += b
        cov = np.linalg.inv(np.block([[normal, c.T], [c, np.zeros((k, k))]]))[:n, :n]
        fitted = cov @ rhs
        errors = np.sqrt(cov.diagonal()) * self.error_scale
        (job/'millepede.log').write_text(
            'No rank defect of the symmetric matrix\nConstraints handled by Lagrange multipliers\n'
            f'nVarGlob = {n} = n\nnFitPar = {n+k} = n\nnConstra = {k} = n\n')
        (job/'millepede.res').write_text(''.join(
            f'{key} {v:.8g} 0 0 {e:.8g}\n' for key, v, e in zip(labels, fitted, errors)))
        return versioned_pede.read_pede(job/'millepede.res'), self.status, .01

    def fit(self, centers=X, **kwargs):
        with patch.object(versioned_pede, 'run_pede', side_effect=self.kkt):
            result = set_fit.fit_set(self.root, centers, self.root, **kwargs)
        self.assertFalse(list(self.root.glob('pede-*')))
        json.dumps(result, allow_nan=False)
        return result

    def cold_closure(self, partial=0):
        """Same rays and noise per iteration. Absolute X scale needs a survey."""
        x = np.array([250., 300., 350., 375., 400., 450.])
        target = np.array([250., 280.35, 316.23, 375.22, 413.67, 450.])
        yzrx, stage = np.zeros((6, 3)), set_fit.FOUR_AXIS
        for i in range(12):
            self.sample(shift=.025, spread=.025, centers=x, dx=target-x, n=100, noise=.006,
                        yzrx=yzrx, partial=partial, vary_missing=True)
            out = set_fit.fit_set(self.root, x, self.root, stage=stage)
            if i == 0:
                self.assertGreater(out['metrics']['sigma_scale'], 1.)
                self.assertEqual(out['stage'], 2)
                self.assertAlmostEqual(out['delta'][2][0], -7.5)
            if out['status'] != 'update':
                break
            change = np.asarray(out['delta'])
            self.assertLessEqual(max(abs(change[:, 0])), 7.500001)
            x += change[:, 0]
            yzrx += change[:, 1:4]
            stage = out['next_stage']
        self.assertEqual(out['status'], 'stable')
        self.assertEqual(out['metrics']['pede_status'], '0')
        self.assertEqual(out['metrics']['sigma_scale'], 1.)
        self.assertEqual(out['metrics']['mille_ndf_sum'], 800 - 2*partial)
        u = x-x.mean()
        d = target-x
        np.testing.assert_allclose(d-d.mean()-u*(u@d)/(u@u), 0., atol=.05)

    def test_centimetre_beam_error(self):
        with patch.object(versioned_pede, 'run_pede', side_effect=self.kkt):
            self.cold_closure()
            self.cold_closure(partial=98)

    def test_damped_update_with_partial_tracks(self):
        dy = self.sample(shift=1.2, partial=10)
        out = self.fit()
        self.assertEqual(out['status'], 'update')
        self.assertEqual(out['metrics']['parent_tfs'], 60)
        self.assertEqual(out['metrics']['common_tfs'], 50)
        self.assertEqual(out['metrics']['rank'], 17)
        delta = np.asarray(out['delta'])
        np.testing.assert_allclose([a[1] for a in out['proposal']], dy, atol=1e-7)
        self.assertIsNone(out['proposal'][0][4])
        np.testing.assert_allclose(delta[:, 1], dy * .5/max(abs(dy)), atol=1e-7)
        np.testing.assert_allclose(delta[:, [0, 2, 3, 4, 5]], 0., atol=1e-9)
        self.assertLess(abs(np.sum(delta)), 1e-7)
        self.assertGreater(out['metrics']['cv_rms_gain_um'], 0.)

    def test_native_correlated_measurement_is_scored_in_mm(self):
        rng = np.random.default_rng(1024)
        model = rng.normal(size=(12, 7))
        model[:, 4] *= .008
        lower = np.array([[.006, 0.], [.002, .009]])
        white = np.vstack([np.linalg.solve(lower, pair) for pair in np.split(model, 6)])
        block = [(row[4], 1., dict(enumerate(row[:4], 1)), dict(enumerate(row[5:], 10)))
                 for row in white]
        result, rms, resolution = set_fit._spatial_model(block, [10, 11], [[.006, .002, .009]]*6)
        local, design = model[:, :4], model[:, 4:]
        expected = design - local @ np.linalg.lstsq(local, design, rcond=None)[0]
        np.testing.assert_allclose(result, expected, atol=1e-12)
        self.assertAlmostEqual(rms, np.sqrt(np.mean(expected[:, 0]**2)))
        self.assertAlmostEqual(resolution, np.linalg.norm(lower)/np.sqrt(2))
        with self.assertRaisesRegex(ValueError, "measurement factors"):
            set_fit._spatial_model(block, [10, 11], None)

    def test_five_layer_only_can_fit_and_validate(self):
        dy = self.sample(shift=.025, n=100, partial=100, vary_missing=True)
        out = self.fit()
        self.assertEqual(out["status"], "update")
        self.assertEqual(out["metrics"]["parent_tfs"], 100)
        self.assertEqual(out["metrics"]["common_tfs"], 0)
        self.assertEqual(out["metrics"]["mille_ndf_sum"], 600)
        self.assertGreater(out["metrics"]["cv_rms_gain_um"], 0.)
        np.testing.assert_allclose(np.array(out["delta"])[:, 1], dy, atol=2e-8)
        self.sample(n=100, partial=100, vary_missing=True)
        self.assertEqual(self.fit()["status"], "stable")

    def test_missing_layer_and_duplicate_parents_still_block_fit(self):
        self.sample(n=100, partial=100)
        with patch.object(versioned_pede, "run_pede") as run:
            out = set_fit.fit_set(self.root, X, self.root)
            self.assertEqual(out["status"], "unobservable")
            self.assertIn("Fewer than five", out["reason"])
            self.sample(n=100, partial=100, vary_missing=True, children=10)
            out = set_fit.fit_set(self.root, X, self.root)
            self.assertEqual(out["metrics"]["parent_tfs"], 10)
            self.assertEqual(out["status"], "unobservable")
            run.assert_not_called()

    def test_four_to_seven_planes_free_and_fixed_references(self):
        for count in (4, 5, 6, 7):
            x = [250. + i*40 for i in range(count)]
            for fixed in ([], [0, count-1]):
                with self.subTest(count=count, fixed=fixed):
                    active = list(range(count))
                    config = dict(schema='mosaix-layer-rigid-v1', mode='xyzrxyz', active_layers=active,
                                  fixed_layers=fixed, target_layers=[i for i in active if i not in fixed])
                    if count > 4:
                        config.update(min_layers=count-1, require_endpoints=True, max_outliers=1)
                    (self.root/'alignment.json').write_text(json.dumps(config))
                    dy = self.sample(centers=x, shift=.04, fixed=fixed, n=80, vary_missing=True,
                                     partial=40 if count > 4 else 0)
                    out = self.fit(centers=x)
                    self.assertEqual(out['status'], 'update', out['reason'])
                    self.assertEqual(out['metrics']['rank'], 4*(count-2) if fixed else 4*count-7)
                    self.assertEqual(out['metrics']['common_tfs'], 40 if count > 4 else 80)
                    np.testing.assert_allclose(np.array(out['delta'])[:, 1], dy, atol=1e-7)
                    for i in fixed:
                        self.assertEqual(out['delta'][i], [0.]*6)
                        self.assertEqual(out['errors'][i], [None]*6)
                        self.assertEqual(out['proposal'][i], [None]*6)
                    self.sample(centers=x, fixed=fixed, n=80)
                    self.assertEqual(self.fit(centers=x)['status'], 'stable')

    def test_sparse_tracking_layers_keep_geometry_indices_and_holes(self):
        active = [1, 2, 4, 5, 6]
        config = dict(schema='mosaix-layer-rigid-v1', mode='xyzrxyz', active_layers=active,
                      fixed_layers=[], min_layers=4, require_endpoints=True, max_outliers=1)
        (self.root/'alignment.json').write_text(json.dumps(config))
        x = [200. + i*40 for i in range(7)]
        dy = self.sample(centers=x, shift=.025, active=active, n=100, partial=80, vary_missing=True)
        out = self.fit(centers=x)
        self.assertEqual(out['status'], 'update', out['reason'])
        self.assertEqual(out['metrics']['common_tfs'], 20)
        np.testing.assert_allclose(np.array(out['delta'])[:, 1], dy, atol=1e-7)
        for i in (0, 3):
            self.assertEqual(out['errors'][i], [None]*6)
            self.assertEqual(out['proposal'][i], [None]*6)
        with self.assertRaises(ValueError):
            self.fit(centers=x[:-1])

    def test_single_large_track_does_not_drive_geometry(self):
        self.sample(n=100, bad_first=True)
        out = self.fit()
        self.assertEqual(out['tracks'], 100)
        self.assertEqual(out['metrics']['downweighted_tracks'], 1)
        self.assertEqual(out['status'], 'stable')
        self.assertEqual(out['metrics']['cv_rms_gain_um'], 0.)
        self.assertGreater(out['metrics']['chi2_ndf'], 1.25)
        self.assertLess(abs(out['proposal'][2][1]), .001)
        self.assertFalse(np.any(out['delta']))

    def test_drift_across_folds_blocks_stable_even_if_mean_is_bounded(self):
        self.sample(n=100, drift=True)
        out = self.fit()
        self.assertEqual(out["status"], "geometry_converged")
        self.assertIn("spatial RMS worsened", out["reason"])
        self.assertTrue(out["metrics"]["geometry_converged"])
        self.assertFalse(np.any(out["delta"]))

    def test_stages_and_covariance(self):
        self.sample()
        out = self.fit()
        self.assertEqual(out['status'], 'stable')
        self.assertEqual(out['metrics']['downweighted_tracks'], 0)
        self.assertTrue(out['metrics']['geometry_converged'])
        self.assertEqual([t['rank'] for t in out['trials']], [17, 27])
        self.assertEqual(out['axes'], list(mosaix.AXES))
        self.assertEqual(out['next_stage'], 3)
        np.testing.assert_allclose(np.diag(out['covariance']), np.ravel(out['errors'])**2)
        self.assertEqual(np.linalg.matrix_rank(out['covariance']), 27)
        self.assertFalse(np.any(out['delta']))

    def test_tilts_held_until_resolvable_and_never_silently_dropped(self):
        self.sample(n=100, spread=.025)
        out = self.fit()
        self.assertEqual(out["axes"], ["X", "Y", "Z", "Rx"])
        self.assertEqual(out["status"], "stable")
        self.assertIn("Ry/Rz held", out["reason"])
        self.assertIsNone(out["proposal"][0][4])
        self.assertEqual(self.fit(stage=set_fit.SIX_AXIS)["status"], "unobservable")
        self.sample(spread=0.)
        self.assertEqual(self.fit()["status"], "unobservable")

    def test_large_chi2_and_sigma_scale_do_not_veto_valid_geometry(self):
        self.sample(n=100, noise=.12, children=2, balanced=True)
        self.status = "1 Ended with warnings (bad measurements)".split()
        out = self.fit()
        self.assertEqual(out["status"], "stable")
        self.assertGreater(out["metrics"]["chi2_ndf"], 100.)
        self.assertEqual(out["metrics"]["mille_ndf_sum"], 800)
        self.assertGreater(out["metrics"]["sigma_scale"], 1.)
        self.assertAlmostEqual(out["metrics"]["cv_rms_gain_um"], 0.)
        self.assertFalse(np.any(out["delta"]))

    def test_independent_parent_count_and_empty(self):
        self.sample(children=6)
        out = self.fit()
        self.assertEqual(out['status'], 'unobservable')
        self.assertEqual(out['metrics']['common_tfs'], 10)
        self.sample(n=0)
        self.assertEqual(self.fit()['status'], 'unobservable')
        self.binary.unlink()
        self.assertEqual(self.fit()['status'], 'unobservable')

    def test_diagnostic_never_supplies_a_step(self):
        self.sample(shift=.015)
        with patch.object(versioned_pede, 'run_pede') as run:
            out = set_fit.diagnose_set(self.root, X)
            run.assert_not_called()
        self.assertEqual(out['status'], 'diagnostic')
        self.assertEqual(out['linear_status'], 'update')
        self.assertFalse(np.any(out['delta']))

    def test_only_verified_known_warning_is_advisory_and_wrong_error_fails(self):
        self.sample()
        self.status = '1 Ended with warnings (bad measurements)'.split()
        self.assertEqual(self.fit()['status'], 'stable')
        self.sample(shift=.025)
        self.assertEqual(self.fit()['status'], 'update')
        self.status = ['1', 'unrecognized']
        self.assertEqual(self.fit()['status'], 'rejected')
        self.status = ['0']
        self.error_scale = 1.01
        with self.assertRaisesRegex(ValueError, 'independent set verification'):
            self.fit()
        self.assertFalse(list(self.root.glob('pede-*')))

    def test_policy_and_journal(self):
        for change in [dict(min_common=False), dict(max_error=dict(Y=float('nan'))),
                       dict(folds=16), dict(max_increment=dict(Q=.1)), dict(diagnostic=True)]:
            with self.assertRaises(ValueError):
                set_fit.validate_policy(change)
        self.sample()
        journal = self.root/'mille/events.jsonl'
        journal.write_text(journal.read_text().replace('"record": 0', '"record": 1'))
        with self.assertRaisesRegex(ValueError, 'record order'):
            self.fit()

    def test_external_pede(self):
        if not sys.platform.startswith('linux'):
            self.skipTest('requires Linux Pede')
        try:
            prefix()
        except FileNotFoundError:
            self.skipTest('requires Pede')
        for partial in (0, 98, 100):
            dy = self.sample(shift=.015, n=100, partial=partial, vary_missing=True)
            out = set_fit.fit_set(self.root, X, self.root)
            self.assertEqual(out['status'], 'update')
            np.testing.assert_allclose(np.array(out['delta'])[:, 1], dy, rtol=1e-4, atol=2e-8)
        self.cold_closure()

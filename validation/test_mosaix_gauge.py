"""MOSAIX beam-axis translation, rotations and independent all-plane closure."""
import json
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from calibration.alignment import mosaix as mx, mosaix_gauge as gauge, versioned_pede as worker
from research_common import digest, prefix


X = [250., 280.47, 316.44, 375.28, 413.67, 450.]
ALL = mx.settings(Path('calibration/alignment/config/mosaix_all_rigid.json'))


def fixture(path, *, spread=.012, drop_endpoint=False):
    """Write straight rays in six parallel planes, with local and global offsets."""
    labels = list(mx.model(ALL))
    rng = np.random.default_rng(413)
    offsets = rng.normal(size=(6, 6))*[.03, .003, .003, .001, .001, .001]
    offsets -= offsets.mean(axis=0)
    x = np.array(X) - np.mean(X)
    offsets[:, :3] -= np.outer(x, x@offsets[:, :3]) / (x@x)
    truth = offsets.ravel()
    normals = np.zeros((36, 36))
    with path.open('wb') as stream:
        for t in range(50):
            sy, sz = rng.normal(size=2)*spread
            y0, z0 = rng.normal(size=2)*2.
            skipped = 0 if drop_endpoint else (t % 4 + 1 if t % 3 else None)
            local, glob = [], []
            for i, dx in enumerate(x):
                if i == skipped:
                    continue
                y, z = y0 + sy*dx, z0 + sz*dx
                local.extend([[1., 0., dx, 0.], [0., 1., 0., dx]])
                # Linearized intersection of a ray and an independently moved plane.
                m = np.zeros((2, 36))
                m[:, 6*i:6*i+6] = [[sy, -1., 0., z, sy*z, -sy*y],
                                   [sz, 0., -1., -y, sz*z, -sz*y]]
                glob.extend(m)
            a, b = np.array(local) / .006, np.array(glob) / .006
            projected = b - a @ np.linalg.lstsq(a, b, rcond=None)[0]
            normals += projected.T@projected
            residual = a@(rng.normal(size=4)*1e-5) + b@truth
            data = [(0., 0)]
            for r, l, g in zip(residual, a, b):
                data.append((r, 0))
                data.extend((v, i) for i, v in enumerate(l, 1) if v)
                data.append((1., 0))
                data.extend((v, k) for k, v in zip(labels, g) if v)
            v, k = zip(*data)
            stream.write(struct.pack(f'<i{len(v)}d{len(k)}i', -2*len(v), *v, *k))
    return truth, normals


def equalities(text, labels):
    """Decode the actual steering text separately from the worker's QR."""
    rows = []
    for line in text.splitlines():
        if line == "Constraint 0.0":
            rows.append(np.zeros(len(labels)))
        else:
            label, value = line.split()
            rows[-1][labels.index(int(label))] = float(value)
    return np.array(rows)


class GaugeTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.binary = self.root/'v3-batch-0.mille.dat'
        self.job = self.root/'job'
        self.job.mkdir()
        self.labels = list(mx.model(ALL))
        self.q = gauge.basis(ALL, X)

    def test_modes_and_constraints(self):
        self.assertEqual(mx.model(ALL)[800001], (0, 'X'))
        self.assertEqual(mx.model(ALL)[800506], (5, 'Rz'))
        self.assertEqual(mx.fit_rank(dict(mode="full")), 20)
        for mode, expected in [('yz', 8), ('yzrx', 13), ('xyzrxyz', 27)]:
            identity = dict(ALL, mode=mode)
            labels = list(mx.model(identity))
            self.assertEqual(mx.fit_rank(identity), expected)
            q = gauge.basis(identity, X)
            c = equalities(gauge.steering(identity, X), labels)
            self.assertEqual(np.linalg.matrix_rank(c), len(labels)-expected)
            np.testing.assert_allclose(c@q, 0., atol=1e-14)
            np.testing.assert_allclose(q.T@q, np.eye(expected), atol=1e-14)
            self.assertTrue(np.all(np.linalg.norm(q, axis=1) > 0.))
        fixed = dict(mode='xyzrxyz', fixed_layers=[1, 4])
        self.assertEqual(mx.fit_rank(fixed), 24)
        self.assertEqual(gauge.steering(fixed, X), '')
        self.assertEqual({i for i, _ in mx.model(fixed).values()}, {0, 2, 3, 5})
        for inputs in ([], None, [1.]*6, [1, 2, 3, 4, 5, float('nan')]):
            with self.assertRaises(ValueError):
                gauge.basis(ALL, inputs)
        with self.assertRaises(ValueError):
            mx.model(dict(ALL, target_layers=[0, 2, 4, 5]))

    def _seal(self):
        truth, normal = fixture(self.binary)
        receipt = self.root/'v3-batch-0.complete.json'
        doc = dict(schema='mosaix-versioned-mille-batch-v1', status='pending', version=3,
                   parent_version=3, snapshot_sha256="snap", fit_id="fit", run_number=93,
                   identity=ALL, layer_x_mm=X, batch_sequence=0, batch_size=50, applied=False,
                   accepted_tracks=50, mille=str(self.binary), binary_sha256=digest(self.binary),
                   pede_eligible=True, events=[dict(version=3, run_number=93, tf_id=i,
                                                   input_sequence=i, event_number=0, track_index=0,
                                                   record=i) for i in range(50)])
        receipt.write_text(json.dumps(doc))
        return receipt, truth, normal

    def test_multiplier_steering_and_dimensions(self):
        legacy = worker._steering(self.labels, "", 1.)
        self.assertNotIn("withmultipliers", legacy)
        self.assertIn("800001 0.0 1.0", legacy)
        for mode, n, k in (("yz", 12, 4), ("yzrx", 18, 5), ("xyzrxyz", 36, 9)):
            identity = dict(ALL, mode=mode)
            labels = list(mx.model(identity))
            commands = worker._steering(labels, gauge.steering(identity, X), 0.)
            self.assertIn("\nwithmultipliers\n", commands)
            self.assertNotIn("withelimination", commands.lower())
            self.assertEqual(commands.count("Constraint 0.0"), k)
            self.assertTrue(all(f"\n{label} 0.0 0.0\n" in commands for label in labels))
            log = (" Constraints handled by Lagrange multipliers\n"
                   f" nVarGlob = {n} = number of variable parameters\n"
                   f" nFitPar = {n+k} = number of fit parameters\n"
                   f" nConstra = {k} = number of constraints\n")
            worker._check_multiplier_log(log, n, n-k)
            for wrong in (log.replace("Lagrange multipliers", "elimination"),
                          log.replace(f"nFitPar = {n+k}", f"nFitPar = {n-k}"),
                          log.replace(f"nConstra = {k}", "nConstra = 0"),
                          log.replace(f"nVarGlob = {n}", "nVarGlob = 0")):
                with self.assertRaisesRegex(ValueError, "all-layer gauge"):
                    worker._check_multiplier_log(wrong, n, n-k)

    def test_physical_solution_and_covariance(self):
        receipt, truth, normal = self._seal()
        self.assertEqual(np.linalg.matrix_rank(normal), 27)

        def kkt(binary, before, job, labels, *args, constraints, presigma):
            self.assertEqual(presigma, 0.)
            c = equalities(constraints, labels)
            matrix = np.block([[normal, c.T], [c, np.zeros((9, 9))]])
            cov = np.linalg.inv(matrix)[:36, :36]
            expected = cov @ (normal @ truth)
            errors = np.sqrt(cov.diagonal())
            (job/'millepede.log').write_text('No rank defect of the symmetric matrix\n'
                                            'Constraints handled by Lagrange multipliers\n'
                                            'nVarGlob = 36 = number of variable parameters\n'
                                            'nFitPar = 45 = number of fit parameters\n'
                                            'nConstra = 9 = number of constraints\n')
            (job/'millepede.res').write_text(''.join(
                f'{label} {value:.6g} 0 0 {error:.6g}\n'
                for label, value, error in zip(labels, expected, errors)))
            return worker.read_pede(job/'millepede.res'), ['0'], .01

        with patch.object(worker, 'run_pede', side_effect=kkt):
            fit = worker.solve_batch(receipt, self.job, self.labels, 50, self.root, 20, mosaix=True)
        self.assertEqual(fit['rank'], 27)
        self.assertEqual(fit['gauge']['layer_x_mm'], X)
        self.assertEqual(fit['gauge']['constraints'], 9)
        self.assertEqual(len(fit['data_only_errors']), 36)
        np.testing.assert_allclose([e['value'] for e in fit['estimates']], truth, rtol=1e-5, atol=1e-10)
        np.testing.assert_allclose([e['error'] for e in fit['estimates']], fit['data_only_errors'],
                                   rtol=1e-4, atol=0)

        # The original regression had correct coordinates and incorrect rotation errors.
        result = self.job/'millepede.res'
        lines = result.read_text().splitlines()
        fields = lines[-1].split()
        fields[4] = str(float(fields[4]) * 1.001)
        lines[-1] = ' '.join(fields)
        result.write_text('\n'.join(lines)+'\n')
        with patch.object(worker, 'run_pede', return_value=(worker.read_pede(result), ['0'], .01)):
            with self.assertRaisesRegex(ValueError, r"1/36.*L5 Rz label 800506"):
                worker.solve_batch(receipt, self.job, self.labels, 50, self.root, 20, mosaix=True)

    def test_reject_unobservable_beam_axis_and_missing_endpoint(self):
        for kwargs in (dict(spread=0.), dict(drop_endpoint=True)):
            fixture(self.binary, **kwargs)
            with self.assertRaisesRegex(ValueError, 'rank mismatch|endpoint mismatch'):
                worker.independent_solution(self.binary, self.labels, 50, True,
                                            identity=ALL, projection=self.q)

    def test_external_pede(self):
        if not sys.platform.startswith('linux'):
            self.skipTest("requires a Linux Pede installation")
        try:
            prefix()
        except FileNotFoundError:
            self.skipTest("requires Pede")
        if output := os.environ.get("MOSAIX_PEDE_TEST_OUTPUT"):
            # Keep diagnostics outside the measured run, including on a failed preflight.
            self.job = Path(output)
            self.job.mkdir()
        receipt, truth, normal = self._seal()
        fit = worker.solve_batch(receipt, self.job, self.labels, 50, self.root, 20, mosaix=True)
        self.assertEqual(fit['rank'], 27)
        self.assertEqual(fit['gauge']['constraints'], 9)
        np.testing.assert_allclose([e['value'] for e in fit['estimates']], truth, rtol=1e-4, atol=2e-8)
        c = equalities(gauge.steering(ALL, X), self.labels)
        kkt = np.block([[normal, c.T], [c, np.zeros((9, 9))]])
        sigma = np.sqrt(np.linalg.inv(kkt).diagonal()[:36])
        np.testing.assert_allclose([e['error'] for e in fit['estimates']], sigma, rtol=1e-4, atol=0)

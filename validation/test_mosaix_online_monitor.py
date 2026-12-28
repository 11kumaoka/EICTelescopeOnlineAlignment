"""Measured online status and selections use version-local, validated records."""
import json
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visualization.mosaix.fit_monitor import batch, parameters, run_data, selection_counts


class OnlineMonitorTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.mille = self.root/'mille'
        self.mille.mkdir()
        (self.root/'ready.json').write_text(json.dumps(dict(run_id='measured-93')))
        (self.mille/'surfaces.json').write_text(json.dumps(
            [dict(layer=i, labels=list(range(6))) for i in range(6)]))
        self.state = dict(state='rejected', reason='Insufficient common tracks', updates=1, rollbacks=0,
                          run_id='measured-93', run_number=93, version=1, path='private')

    def write_version(self, v, n):
        row = dict(version=v, run_number=93, resolved_tracks=n+8, accepted_tracks=n,
                   rejected=dict(missingEndpoint=1, outlier=5, measurementCount=2),
                   batch_sequence=0, batch_tracks=n, batch_size=50, eos=False)
        (self.mille/f'v{v}.stats.json').write_text(json.dumps(row))
        (self.mille/f'v{v}.surfaces.json').write_text(json.dumps(dict(snapshot_sha256='snapshot'+str(v))))

    def test_live_and_legacy(self):
        self.write_version(0, 10)
        self.assertIsNone(run_data(self.root)['online'])
        self.write_version(1, 4)
        (self.root/'online_alignment.json').write_text(json.dumps(self.state))
        run = run_data(self.root)
        self.assertEqual(run['fixed'], [])
        self.assertEqual(run['online']['state'], 'rejected')
        self.assertEqual(run['online']['version'], 1)
        self.assertNotIn('path', run['online'])
        self.assertEqual([v['selection']['accepted'] for v in run['versions']], [10, 4])
        self.assertEqual(run['versions'][1]['selection']['rejected']['outlier'], 5)
        self.assertTrue(all(row['output'] is None for v in run['versions'] for row in v['rows']))

    def test_inconsistent_data(self):
        self.write_version(0, 8)
        for change in [dict(version=-1), dict(run_id='wrong'), dict(run_number=44), dict(rollbacks=True)]:
            (self.root/'online_alignment.json').write_text(json.dumps({**self.state, **change}))
            with self.assertRaises(ValueError):
                run_data(self.root)
        self.assertIsNone(selection_counts({}))
        with self.assertRaises(ValueError):
            selection_counts(dict(rejected={'outlier': 5}, accepted_tracks=2, resolved_tracks=3))

    def test_quality_and_publication_are_distinct(self):
        job = self.root/'mailbox'/'jobs'/'v0-batch-0'
        (job/'quality').mkdir(parents=True)
        receipt = dict(fit_id='candidate', run_id='measured-93', identity={}, run_number=93,
                       parent_version=0, version=0, batch_size=50, accepted_tracks=50,
                       batch_sequence=0, pede_eligible=True, receipt_sha256='input',
                       snapshot_sha256='v0', binary_sha256='binary')
        result = dict(receipt, status='fitted', estimates=[
            dict(layer=0, axis='X', unit='mm', value=.001, error=.0001)])
        raw = json.dumps(result).encode()
        (job/'result.json').write_bytes(raw)
        evidence = dict(run_id='measured-93', training_version=0, training_batch=0,
                        holdout_batch=1, training_sha256='input', snapshot_sha256='v0',
                        status='quality_approved', decision=dict(status='quality_approved', reason='Passed'))
        (job/'quality/decision.json').write_text(json.dumps(evidence))
        row = batch(receipt, job, None)
        self.assertEqual(row['quality']['holdout'], 1)
        self.assertIsNone(row['output'])
        applied = dict(parent_version=0, parent_snapshot_sha256='v0', version=1,
                       result_sha256=hashlib.sha256(raw).hexdigest())
        self.assertEqual(batch(receipt, job, applied)['output'], 1)
        evidence['training_sha256'] = 'wrong'
        (job/'quality/decision.json').write_text(json.dumps(evidence))
        with self.assertRaises(ValueError):
            batch(receipt, job, applied)

    def test_all_layers_rigid(self):
        axes = ('X', 'Y', 'Z', 'Rx', 'Ry', 'Rz')
        estimates = [dict(layer=i, axis=axis, value=.001, error=.00025,
                          unit='rad' if axis.startswith('R') else 'mm') for i in range(6) for axis in axes]
        display = parameters(estimates)
        self.assertEqual(len(display), 36)
        self.assertEqual([d['parameter'] for d in display], list(axes)*6)
        self.assertEqual([d['unit'] for d in display], (['µm']*3 + ['mrad']*3)*6)
        self.assertTrue(all(d['value'] == 1 and d['error'] == .25 for d in display))


if __name__ == '__main__':
    unittest.main()

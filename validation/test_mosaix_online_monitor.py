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

    def test_timed_track_sets(self):
        self.write_version(0, 4)
        path = self.mille/'v0.stats.json'
        stats = dict(json.loads(path.read_text()), batch_sequence=2, accepted_tracks=66, resolved_tracks=74)
        path.write_text(json.dumps(stats))
        for n, count, reason in ((0, 12, 'time'), (1, 50, 'count')):
            events = [dict(version=0, run_number=93, record=i, tf_id=n,
                           event_number=i, track_index=0) for i in range(count)]
            receipt = dict(fit_id=f'set{n}', run_id='measured-93', identity={}, run_number=93,
                           version=0, parent_version=0, batch_size=count, track_limit=50,
                           accepted_tracks=count, batch_sequence=n, pede_eligible=True,
                           snapshot_sha256='snapshot0', binary_sha256='binary', close_reason=reason,
                           max_set_windows=200, first_window=200*n, last_window=200*n+199)
            raw = json.dumps(dict(receipt, events=events)).encode()
            (self.mille/f'v0-batch-{n}.complete.json').write_bytes(raw)
            job = self.root/f'jobs/v0-batch-{n}'
            job.mkdir(parents=True)
            result = dict(receipt, receipt_sha256=hashlib.sha256(raw).hexdigest(),
                          status='fitted', estimates=[dict(layer=0, axis='Y', unit='mm', value=.001, error=.0001)])
            (job/'result.json').write_text(json.dumps(result))
            with (self.root/'tracks.jsonl').open('a') as journal:
                for i in range(count):
                    journal.write(json.dumps(dict(tfID=n, eventID=i, alignmentTracks=[dict(chi2=2+n)]))+'\n')
        group, = run_data(self.root)['versions']
        self.assertEqual((group['size'], group['max_set_windows']), (50, 200))
        rows = group['rows']
        self.assertEqual([(row['status'], row['end'], row['complete']) for row in rows],
                         [('fitted', 12, True), ('fitted', 62, True), ('collecting', 66, False)])
        self.assertEqual([row['chi2_sum'] for row in rows[:2]], [24, 150])
        self.assertEqual([row['close_reason'] for row in rows[:2]], ['time', 'count'])
        self.assertEqual((rows[0]['first_window'], rows[0]['last_window']), (0, 199))

        (job/'result.json').write_text(json.dumps(dict(result, status='failed', failure_kind='rank_deficient')))
        failed = run_data(self.root)['versions'][0]['rows'][1]
        self.assertEqual(failed['failure_kind'], 'rank_deficient')
        self.assertIn('Insufficient', failed['warning'])
        (job/'result.json').write_text(json.dumps(result))

        # A terminal receipt may arrive before the final stats. It replaces
        # the collecting row even though the accepted count is below 50.
        final = dict(receipt, fit_id='tail', batch_sequence=2, accepted_tracks=4,
                     close_reason='end', first_window=400, last_window=403,
                     pede_eligible=False, events=events[:4])
        (self.mille/'v0-batch-2.incomplete.json').write_text(json.dumps(final))
        for eos in (False, True):
            path.write_text(json.dumps(dict(stats, eos=eos, max_set_windows=200)))
            rows = run_data(self.root)['versions'][0]['rows']
            self.assertEqual(len(rows), 3)
            self.assertEqual((rows[-1]['status'], rows[-1]['end']), ('incomplete', 66))
        for change in (dict(max_set_windows=201), dict(accepted_tracks=104, resolved_tracks=112)):
            path.write_text(json.dumps({**stats, **change}))
            with self.assertRaises(ValueError):
                run_data(self.root)

    def test_invalid_track_set_metadata(self):
        job = self.root/'jobs/v0-batch-0'
        timed = dict(fit_id='first', version=0, batch_sequence=0, accepted_tracks=20,
                     batch_size=20, pede_eligible=True, track_limit=50, max_set_windows=100,
                     first_window=20, last_window=119, close_reason='time')
        for patch in [dict(track_limit=19), dict(close_reason='count'), dict(close_reason='end'),
                      dict(last_window=120), dict(last_window=19), dict(max_set_windows=True)]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                batch({**timed, **patch}, job, None)
        del timed['first_window']
        with self.assertRaises(ValueError):
            batch(timed, job, None)

    def test_inconsistent_data(self):
        self.write_version(0, 8)
        for change in [dict(version=-1), dict(run_id='wrong'), dict(run_number=44), dict(rollbacks=True)]:
            (self.root/'online_alignment.json').write_text(json.dumps({**self.state, **change}))
            with self.assertRaises(ValueError):
                run_data(self.root)
        self.assertIsNone(selection_counts({}))
        with self.assertRaises(ValueError):
            selection_counts(dict(rejected={'outlier': 5}, accepted_tracks=2, resolved_tracks=3))

    def test_interrupted_selection_keeps_verified_fit_and_marks_partial_batch(self):
        self.write_version(0, 3)
        path = self.mille/'v0.stats.json'
        stats = dict(json.loads(path.read_text()), batch_sequence=1, accepted_tracks=53,
                     resolved_tracks=62)
        path.write_text(json.dumps(stats))
        (self.root/'state.json').write_text(json.dumps(dict(
            state='failed', reason='eicrecon_failed', exit_code=1, run_id='measured-93',
            run_number=93, ended_at='2026-12-28T09:51:37+00:00')))
        receipt = dict(fit_id='first', run_id='measured-93', identity={}, run_number=93,
                       parent_version=0, version=0, batch_size=50, accepted_tracks=50,
                       batch_sequence=0, pede_eligible=True, snapshot_sha256='snapshot0',
                       binary_sha256='binary')
        events = [dict(version=0, run_number=93, record=i) for i in range(50)]
        raw = json.dumps(dict(receipt, events=events)).encode()
        (self.mille/'v0-batch-0.complete.json').write_bytes(raw)
        job = self.root/'jobs/v0-batch-0'
        job.mkdir(parents=True)
        result = dict(receipt, receipt_sha256=hashlib.sha256(raw).hexdigest(),
                      status='fitted_with_warnings', estimates=[
                          dict(layer=0, axis='X', unit='mm', value=.001, error=.0001)])
        (job/'result.json').write_text(json.dumps(result))
        group, = run_data(self.root)['versions']
        self.assertIsNone(group['selection'])
        self.assertEqual(group['selection_warning'],
                         dict(code='interrupted_selection', unaccounted_tracks=1))
        self.assertEqual([(r['status'], r['count']) for r in group['rows']],
                         [('fitted_with_warnings', 50), ('incomplete', 3)])
        self.assertEqual(group['rows'][0]['estimates'][0]['value'], 1)
        self.assertEqual(json.loads(path.read_text()), stats)
        (job/'result.json').write_text(json.dumps(dict(result, receipt_sha256='wrong')))
        with self.assertRaises(ValueError):
            run_data(self.root)

    def test_only_unaccounted_tracks_from_matching_failed_runs_are_tolerated(self):
        self.write_version(0, 3)
        path = self.mille/'v0.stats.json'
        stats = dict(json.loads(path.read_text()), resolved_tracks=12)
        path.write_text(json.dumps(stats))
        state = dict(state='failed', reason='eicrecon_failed', exit_code=1, run_id='measured-93',
                     run_number=93, ended_at='2026-12-28T09:51:37+00:00')
        with self.assertRaises(ValueError):
            run_data(self.root)
        for change in [dict(state='running'), dict(state='completed'), dict(run_number=94),
                       dict(run_id='other'), dict(ended_at=None), dict(reason='other'),
                       dict(exit_code=0), dict(exit_code=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                (self.root/'state.json').write_text(json.dumps(dict(state, **change)))
                run_data(self.root)
        (self.root/'state.json').write_text(json.dumps(state))
        for change in [dict(eos=True), dict(accepted_tracks=2), dict(resolved_tracks=10),
                       dict(rejected=dict(outlier=-1)), dict(resolved_tracks=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                path.write_text(json.dumps(dict(stats, **change)))
                run_data(self.root)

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

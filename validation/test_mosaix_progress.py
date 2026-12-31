"""Exercise the join with non-contiguous resolved indices and inconsistent receipts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.alignment.mosaix import estimates, model
from calibration.alignment.mosaix_progress import collect, layers
from research_common import digest


def fit(identity):
    labels = model(identity)
    values = {k: -(k % 1000) * 1e-6 for k in labels}
    errors = {k: (k % 1000) * 1e-8 for k in labels}
    return dict(status='fitted', identity=identity, estimates=estimates(labels, values, errors)[::-1])


class ProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root/'mille'
        self.directory.mkdir()
        self.stats = dict(version=0, eos=True, accepted_tracks=2)
        binary = self.directory/'v0-batch-0.incomplete.mille.dat'
        binary.write_bytes(b'fixture')
        self.receipt = dict(schema='mosaix-versioned-mille-batch-v1', fit_id='batch-a',
                            batch_sequence=0, version=0, parent_version=0, run_id='sample',
                            run_number=42, binary_sha256=digest(binary), snapshot_sha256='geometry',
                            accepted_tracks=2, batch_size=1000, pede_eligible=False,
                            events=[dict(run_number=42, tf_id=7, event_number=3, record=i,
                                         track_index=i, podio_track_index=j, version=0, input_sequence=7)
                                    for i, j in enumerate((1, 3))])
        self.event = dict(run_id='sample', run=42, tf=7, event=3, resolved_tracks=4, version=0,
                          sequence=7, tracks=[dict(track=i, podio_track_index=j,
                                                   batch_sequence=0, batch_record=i)
                                              for i, j in enumerate((1, 3))])

    def collect(self, result=None):
        stem = 'v0-batch-0'
        receipt = stem + '.incomplete.json'
        if result is not None:
            receipt = stem + '.complete.json'
            (self.directory/(stem + '.incomplete.mille.dat')).rename(self.directory/(stem + '.mille.dat'))
            self.receipt.update(identity=result['identity'], batch_size=2, pede_eligible=True)
        for name, data in [('v0.stats.json', self.stats),
                           ('v0.surfaces.json', dict(snapshot_sha256='geometry')),
                           (receipt, self.receipt), ('events.jsonl', self.event)]:
            (self.directory/name).write_text(json.dumps(data))
        if result is not None:
            job = self.root/'jobs'/stem
            job.mkdir(parents=True)
            data = {**self.receipt, **result, 'receipt_sha256': digest(self.directory/receipt)}
            (job/'result.json').write_text(json.dumps(data))
        return collect(self.root, fit_only=True)

    def test_legacy_translation_fit(self):
        result = fit({})
        del result['identity']
        rows = layers(result, None)
        for i in (1, 2, 3, 4):
            self.assertEqual(rows[i]['translation_mm'], [None, -(100*i+2)*1e-6, -(100*i+3)*1e-6])
            self.assertEqual(rows[i]['rotation_rad'], [None]*3)

    def test_six_layers_with_required_endpoints(self):
        result = fit(dict(active_layers=list(range(6)), min_layers=5, require_endpoints=True))
        _, batches = self.collect(result)
        rows = batches['batch-a']['layers']
        self.assertEqual(rows[3]['translation_error_mm'], [None, 302*1e-8, 303*1e-8])
        for i in (0, 5):
            self.assertEqual(rows[i]['translation_mm'], [None]*3)

    def test_seven_layers_with_inactive_planes_are_not_renumbered(self):
        (self.root/'geometry.json').write_text(json.dumps(dict(layer_x_mm=list(range(7)))))
        result = fit(dict(active_layers=[1, 2, 4, 5, 6], fixed_layers=[], mode="xyzrxyz"))
        _, batches = self.collect(result)
        rows = batches['batch-a']['layers']
        self.assertEqual(len(rows), 7)
        self.assertEqual([r['layer'] for r in rows if r['translation_mm'][1] is not None], [1, 2, 4, 5, 6])

    def test_five_layers_without_plane06(self):
        result = fit(dict(active_layers=[0, 1, 2, 4, 5], fixed_layers=[0, 5], target_layers=[1, 2, 4]))
        result['status'] = 'fitted_with_warnings'
        _, batches = self.collect(result)
        rows = batches['batch-a']['layers']
        self.assertEqual([r['layer'] for r in rows if r['translation_mm'][1] is not None], [1, 2, 4])
        self.assertEqual(rows[4]['translation_mm'], [None, -402*1e-6, -403*1e-6])
        self.assertEqual(rows[3]['translation_error_mm'], [None]*3)

    def test_rotation_slots_and_units(self):
        for mode, axes in (('yzrx', [4, None, None]), ('full', [4, 5, 6]), ('Ry', [None, 5, None])):
            with self.subTest(mode=mode):
                result = fit(dict(mode=mode, fixed_layers=[1, 4]))
                row = layers(result, None)[0]
                self.assertEqual(row['rotation_rad'], [-k*1e-6 if k else None for k in axes])
                self.assertEqual(row['rotation_error_rad'], [k*1e-8 if k else None for k in axes])
                self.assertEqual(row['translation_mm'], [None]*3 if mode == 'Ry' else [None, -2e-6, -3e-6])

    def test_invalid_estimates(self):
        for key, value in (('unit', 'mm'), ('axis', 'Y'), ('error', 0), ('value', float('nan')),
                           ('error', float('inf'))):
            with self.subTest(key=key, value=value):
                result = fit(dict(mode='Rx'))
                result['estimates'][0][key] = value
                with self.assertRaisesRegex(ValueError, 'fit estimate'):
                    layers(result, None)
        result = fit({})
        result['estimates'][0]['unit'] = 'rad'
        with self.assertRaisesRegex(ValueError, 'fit estimate'):
            layers(result, None)
        result = fit({})
        result['estimates'][0] = result['estimates'][1]
        with self.assertRaisesRegex(ValueError, 'fit labels'):
            layers(result, None)

    def test_resolved_indices(self):
        events, batches = self.collect()
        _, _, tracks = events['sample', 42, 7, 3]
        self.assertEqual([t['record'] for t in tracks], [None, 0, None, 1])
        self.assertEqual([t['batch_id'] for t in tracks], [None, 'batch-a', None, 'batch-a'])
        self.assertEqual(batches['batch-a']['fit_tracks'], 0)
        self.assertEqual(batches['batch-a']['layers'][1]['translation_mm'], [None]*3)

    def test_duplicate_track(self):
        self.receipt['events'][1]['podio_track_index'] = 1
        self.assertRaises(ValueError, self.collect)

    def test_mixed_geometry(self):
        self.receipt['events'][0]['version'] = 1
        self.assertRaises(ValueError, self.collect)

    def test_inconsistent_journal(self):
        self.event['tracks'][0]['batch_record'] = 1
        self.assertRaises(ValueError, self.collect)

    def test_before_eos(self):
        self.stats['eos'] = False
        self.assertRaises(ValueError, self.collect)

    def test_stale_snapshot(self):
        self.receipt['snapshot_sha256'] = 'other'
        self.assertRaises(ValueError, self.collect)

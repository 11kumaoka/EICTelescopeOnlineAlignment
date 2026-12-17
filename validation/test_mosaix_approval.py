"""Manual simulation approval must be bound to the active snapshot and reviewed artifacts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.alignment.mosaix import LABELS
from calibration.alignment.mosaix_approval import read, review, Stale
from geometry.mosaix import encode
from research_common import digest, write_json


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.box = Path(temp.name)
        self.job = self.box/'jobs/v0-batch-0'
        self.job.mkdir(parents=True)
        self.batches = self.box/'batches'
        self.batches.mkdir()
        self.parent = self.box/'parent-0.json'
        identity = dict(run_id='simulation', run_number=42, identity={'compact': 'initial'},
                        snapshot_sha256='snapshot')
        write_json(self.box/'active.json', dict(version=0, **identity))
        binary = self.batches/'v0-batch-0.mille.dat'
        binary.write_bytes(b'mille')
        (self.job/'mille.dat').write_bytes(binary.read_bytes())
        receipt = self.batches/'v0-batch-0.complete.json'
        common = dict(**identity, parent_version=0, batch_sequence=0, fit_id='batch',
                      binary_sha256=digest(binary), accepted_tracks=1000)
        write_json(receipt, dict(**common, schema='mosaix-versioned-mille-batch-v1', version=0,
                                 pede_eligible=True, batch_size=1000))
        values = {k: i/1000 for i, k in enumerate(LABELS)}
        self.res = self.job/'millepede.res'
        self.res.write_text(''.join(f'{k} {v} 1 {v} 0.0001 2000\n' for k, v in values.items()))
        (self.job/'millepede.end').write_text('1 warning')
        estimates = [dict(label=k, layer=l, axis=a, value=values[k], error=.0001, unit='mm')
                     for k, (l, a) in LABELS.items()]
        write_json(self.job/'result.json', dict(**common, estimates=estimates, parameters=values,
                   rank=8, status='fitted_with_warnings', pede_status='1', exit_code=0, applied=False,
                   holdout_validated=False, receipt_sha256=digest(receipt), res_sha256=digest(self.res)))
        write_json(self.batches/'surfaces.json', [
            dict(layer=l, tile=t, surface=12*l+t, volume=encode(l, t, 0, 0),
                 labels={'global_'+a.lower(): k for k, (layer, a) in LABELS.items() if layer == l})
            for l in range(6) for t in range(12)])
        self.token = review(self.box, self.batches, 0, 0)
        self.assertFalse(self.parent.exists())

    def approve(self, token=None, warning=True):
        review(self.box, self.batches, 0, 0, token or self.token, warning)

    def test_manual_and_warning_are_separate(self):
        with self.assertRaises(ValueError):
            self.approve(warning=False)
        self.assertFalse(self.parent.exists())
        self.approve()
        data = read(self.parent)
        self.assertTrue(data['manual_approval'])
        self.assertFalse(data['holdout_validated'] or data['applied'])
        self.assertEqual(len({x['volume_id'] for x in data['corrections']}), 48)
        with self.assertRaises(Stale):
            self.approve()
        self.assertEqual(read(self.parent), data)

    def test_unreviewed(self):
        with self.assertRaises(ValueError):
            self.approve('incorrect')
        self.assertFalse(self.parent.exists())

    def test_snapshot_changed(self):
        path = self.box/'active.json'
        path.write_text(json.dumps(dict(read(path), snapshot_sha256='another')))
        with self.assertRaises(Stale):
            self.approve()
        self.assertFalse(self.parent.exists())

    def test_result_changed(self):
        self.res.write_text(self.res.read_text().replace('0.001', 'nan'))
        with self.assertRaises(ValueError):
            self.approve()
        self.assertFalse(self.parent.exists())

    def test_invalid_mapping(self):
        path = self.batches/'surfaces.json'
        tiles = read(path)
        tiles[12]['volume'] = tiles[0]['volume']
        path.write_text(json.dumps(tiles))
        with self.assertRaises(ValueError):
            self.approve()
        self.assertFalse(self.parent.exists())

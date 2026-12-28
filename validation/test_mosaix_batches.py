"""Worker validation independent of the external Pede executable."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from calibration.alignment import versioned_pede as worker


class BatchTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.job = root/'job'
        self.job.mkdir()
        self.binary = root/'v1-batch-0.mille.dat'
        self.binary.write_bytes(b'fixture')
        self.path = root/'v1-batch-0.complete.json'
        self.metadata = dict(schema='mosaix-versioned-mille-batch-v1', status='pending',
                             version=1, run_number=42, batch_sequence=0, batch_size=2, applied=False,
                             accepted_tracks=2, mille=str(self.binary), pede_eligible=True,
                             events=[dict(version=1, run_number=42, tf_id=3, input_sequence=3,
                                          event_number=1, track_index=i, record=i) for i in range(2)])
        self.block = [(0., 1., {i: 1.}, {}) for i in range(1, 5)]
        self.block.extend((0., 1., {}, {label: 1.}) for label in worker.LABELS)

    def run_worker(self, status='0', mutate=False, count=2):
        self.path.write_text(json.dumps(self.metadata))

        def fit(*args):
            if mutate:
                self.binary.write_bytes(b'different')
            (self.job/'millepede.log').write_text('No rank defect of the symmetric matrix')
            (self.job/'millepede.res').write_text(''.join(f'{k} 0 1 0 0.707107 10\n' for k in worker.LABELS))
            return dict.fromkeys(worker.LABELS, 0.), [status, 'warning'], .1

        with patch.object(worker, 'records', return_value=[self.block]*count), \
                patch.object(worker, 'run_pede', side_effect=fit) as pede:
            worker.fit_mosaix(SimpleNamespace(build=self.job, tracks=2, timeout=10), self.path, self.job)
        result = json.loads((self.job/'result.json').read_text())
        self.assertIs(result['applied'], False)
        self.assertFalse((self.job/'result.partial').exists())
        return result, pede.call_count

    def test_two_tracks_one_event(self):
        result, calls = self.run_worker()
        self.assertEqual((result['status'], calls, len(result['estimates'])), ('fitted', 1, 8))

    def test_endpoint_policy_reaches_worker(self):
        self.metadata['identity'] = dict(min_layers=5, require_endpoints=True)
        # A global label on the outermost measurement is inconsistent with
        # the fixed-endpoint writer. Reject the batch before launching Pede.
        self.rejected()
        self.block = self.block[:2] + self.block[4:] + self.block[2:4]
        result, calls = self.run_worker()
        self.assertEqual((result['status'], calls), ('fitted', 1))

    def test_warning(self):
        self.assertEqual(self.run_worker('1')[0]['status'], 'fitted_with_warnings')

    def test_changed_binary(self):
        result, calls = self.run_worker(mutate=True)
        self.assertEqual((result['status'], calls), ('failed', 1))
        self.assertIn('changed', result['error'])

    def rejected(self, **kwargs):
        result, calls = self.run_worker(**kwargs)
        self.assertEqual((result['status'], calls), ('failed', 0))

    def test_duplicate(self):
        self.metadata['events'][1]['track_index'] = 0
        self.rejected()

    def test_mixed_version(self):
        self.metadata['events'][1]['version'] = 0
        self.rejected()

    def test_incomplete(self):
        self.metadata['pede_eligible'] = False
        self.rejected()

    def test_missing_record(self):
        self.rejected(count=1)

    def test_labels(self):
        self.block[-1][3].clear()
        self.rejected()

    def test_rank(self):
        # Keep all labels present but make the final two columns identical.
        self.block[-2][3].update(self.block[-1][3])
        self.block[-1][3].clear()
        self.rejected()

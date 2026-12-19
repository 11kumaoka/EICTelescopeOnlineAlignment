"""Exercise the join with non-contiguous resolved indices and inconsistent receipts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.alignment.mosaix_progress import collect
from research_common import digest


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

    def collect(self):
        for name, data in [('v0.stats.json', self.stats),
                           ('v0.surfaces.json', dict(snapshot_sha256='geometry')),
                           ('v0-batch-0.incomplete.json', self.receipt), ('events.jsonl', self.event)]:
            (self.directory/name).write_text(json.dumps(data))
        return collect(self.root, fit_only=True)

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

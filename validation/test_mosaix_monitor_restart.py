"""A journal can be truncated and regrow in place between dashboard polls."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from geometry.mosaix import Geometry
from visualization.mosaix.alignment_chi2 import TrackAudit
from visualization.mosaix.event_monitor import event_monitor, examples
from visualization.mosaix.statistics_monitor import statistics_monitor
from visualization.mosaix.subtf_monitor import FORMAT, WindowMonitor
from visualization.mosaix.tracking_monitor import tracking_monitor


def write(path, *rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


class JournalRestartTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.children = self.root/'children.jsonl'
        self.tracks = self.root/'tracks.jsonl'

    def test_replay_resets_both_sides_of_join(self):
        child = dict(tfID=1, eventID=0, alignmentVersion=0, hits=[], recHits=[])
        track = dict(tfID=1, eventID=0, resolvedTracks=[])
        write(self.children, child)
        write(self.tracks, track)
        self.assertEqual(set(tracking_monitor(self.root)['versions']), {0})
        # Only one writer restarted. The other file still has the original row.
        write(self.children, dict(child, alignmentVersion=1), dict(child, tfID=2, alignmentVersion=1))
        result = tracking_monitor(self.root)
        self.assertEqual(set(result['versions']), {1})
        self.assertEqual((result['versions'][1]['events'], result['pending']), (1, 1))
        with self.tracks.open('a') as stream:
            print(json.dumps(dict(track, tfID=2)), file=stream)
        with patch('visualization.mosaix.tracking_monitor.json.loads', wraps=json.loads) as parse:
            self.assertEqual(tracking_monitor(self.root)['versions'][1]['events'], 2)
            self.assertEqual(parse.call_count, 1)

    def test_old_run93_example_must_not_replace_current_event(self):
        (self.root/'geometry.json').write_text(json.dumps(Geometry().config))
        (self.root/'manifest.json').write_text(json.dumps(dict(
            config=dict(monitoring=dict(example_events=[[6371, 0]])))))
        child = dict(run=93, tfID=6371, eventID=0, alignmentVersion=0, hits=[], recHits=[], rawHits=[])
        track = dict(tfID=6371, eventID=0, resolvedTracks=[], trackingDiagnostics=dict(seedCount=0))
        write(self.children, child)
        write(self.tracks, track)
        self.assertEqual(event_monitor(self.root)['events'][0]['stage'], 'noSeed')
        write(self.tracks, dict(track, trackingDiagnostics=dict(seedCount=2)), dict(track, tfID=6372))
        self.assertEqual(event_monitor(self.root, compact=True)['events'][0]['stage'], 'ckf')

    def test_pinned_example_rewritten_with_identical_stamp(self):
        child = dict(run=93, tfID=1, eventID=0, alignmentVersion=0, recHits=[], rawHits=[])
        pinned = ((1, 0),)
        write(self.children, child)
        self.assertEqual(examples(self.children, pinned)[1, 0]['version'], 0)
        stamp = self.children.stat()
        write(self.children, dict(child, alignmentVersion=1))
        with patch('visualization.mosaix.event_monitor.os.fstat', return_value=stamp):
            self.assertEqual(examples(self.children, pinned)[1, 0]['version'], 1)

    def test_chi2_totals_rebuilt_for_same_batch(self):
        audit = TrackAudit()
        receipt = self.root/'receipt.json'
        receipt.write_text(json.dumps(dict(events=[dict(tf_id=1, event_number=0, track_index=0)])))
        digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
        def total():
            row = {}
            audit.match(self.root, [(receipt, digest, row)])
            return row['chi2_sum']
        track = dict(tfID=1, eventID=0, alignmentTracks=[dict(chi2=2)])
        write(self.tracks, track)
        self.assertEqual(total(), 2)
        write(self.tracks, dict(track, alignmentTracks=[dict(chi2=4)]), dict(track, tfID=2))
        self.assertEqual(total(), 4)

    def test_statistics_detect_changed_start_even_with_identical_tail(self):
        path = self.root / ('statistics-' + 'a' * 36 + '.jsonl')
        records = [dict(run_id='a', run_number=93, elapsed=i, final=False, tracks=3)
                   for i in range(200)]
        write(path, *records)
        self.assertEqual(statistics_monitor([self.root])[0]['samples'][0]['tracks'], 3)
        records[0]['tracks'] = 2
        write(path, *records, dict(records[-1], elapsed=201))
        self.assertEqual(statistics_monitor([self.root])[0]['samples'][0]['tracks'], 2)

    def test_window_distribution_restarts_with_same_inode(self):
        path = self.root/'subtf-windows.jsonl'
        monitor = WindowMonitor(path)
        def row(tf, n):
            return dict(schema=FORMAT, mode='hit-correlation', run_id='a', run_number=93,
                        timeframe_id=tf, active_layer_mask=1, layers=[
                            dict(layer_id=0, window_begin=0, window_end=n, n_window=n)])
        write(path, row(0, 1))
        self.assertEqual(monitor.snapshot()['distribution'][0], [(1, 1)])
        write(path, row(0, 2), row(1, 2))
        self.assertEqual(monitor.snapshot()['distribution'][0], [(2, 2)])

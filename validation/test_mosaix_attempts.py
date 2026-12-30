"""Full and lazy display parity, compressed audit validation and snapshot lifetimes."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from geometry.mosaix import Geometry, encode
from visualization.mosaix import attempts, event_monitor as monitor
from visualization.mosaix.tracking_monitor import tracking_monitor


def encode_row(row, stream):
    fitted = deepcopy(row)
    diag = fitted['trackingDiagnostics']
    branches = diag.pop('attempts')
    data = json.dumps(dict(tfID=row['tfID'], eventID=row['eventID'], attempts=branches)).encode()
    frame = zlib.compress(data, level=1)
    diag.update(attemptStatusCounts=dict(Counter(branch['status'] for branch in branches)),
                attemptsRef=dict(offset=stream.tell(), size=len(frame), rawSize=len(data)))
    stream.write(frame)
    return fitted


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.run = Path(work.name)
        (self.run/'manifest.json').write_text('{"run_id":"r"}')
        (self.run/'geometry.json').write_text(json.dumps(Geometry().config))
        self.path = self.run/'tracks.jsonl'
        self.sidecar = attempts.attempts_path(self.path)
        cell = encode(0, 2, 3, 4)
        self.fits = []
        with (self.run/'children.jsonl').open('w') as children, self.path.open('w') as tracks:
            for i in range(16):
                child = dict(run=93, tfID=i, eventID=1, alignmentVersion=0,
                             rawHits=[[cell, 0, 0]], hits=[dict(layer=0)],
                             recHits=[dict(cellID=cell, positionMM=[250,0,0], timeNS=i)])
                attempts_list = [dict(seed=i, status='rejected', measurements=2)] * (i % 3)
                track = dict(tfID=i, eventID=1, tracks=[], resolvedTracks=[],
                             trackingDiagnostics=dict(seedCount=2, attempts=attempts_list))
                print(json.dumps(child), file=children)
                print(json.dumps(track), file=tracks)
                self.fits.append(track)
        self.original = monitor.event_monitor(self.run)
        self.statistics = tracking_monitor(self.run)
        with self.sidecar.open('wb') as out:
            self.rows = [encode_row(row, out) for row in self.fits]
        self.path.unlink()
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in self.rows))

    def verify(self, rows):
        with attempts.AttemptVerifier(self.path) as verifier:
            for row in rows:
                verifier.check(row)

    def test_only_recent_events_and_selected_detail_decode(self):
        with patch.object(attempts, '_read', wraps=attempts._read) as decode:
            self.assertEqual(tracking_monitor(self.run), self.statistics)
            self.assertEqual(decode.call_count, 0)
            data = monitor.event_feed(self.run, 'recent=10')
            self.assertEqual(decode.call_count, 10)
            self.assertEqual(data['events'][-10:], self.original['events'][-10:])
            key = data['events'][1]['detail']
            self.assertEqual(monitor.event_feed(self.run, 'detail='+key)['event'], self.original['events'][1])
            self.assertEqual(decode.call_count, 11)
        self.assertEqual(monitor.event_monitor(self.run), self.original)
        self.verify(self.rows)
        # Old page must not show similarly numbered replacement data.
        self.path.write_text(self.path.read_text().replace('"seedCount": 2', '"seedCount": 3'))
        self.assertIsNone(monitor.event_feed(self.run, 'detail='+key))

    def test_exceptional_inline_event_preserves_next_offset(self):
        extra = deepcopy(self.fits[1])
        extra['trackingDiagnostics']['inlineOverflow'] = True
        self.verify([self.rows[0], extra, *self.rows[1:]])
        extra['trackingDiagnostics']['attemptsRef'] = {}
        with self.assertRaises(ValueError):
            self.verify([self.rows[0], extra, *self.rows[1:]])

    def test_diagnostic_reader_reconstructs_every_branch(self):
        from validation.run93_diagnostics import _joined
        self.assertEqual([row['trackingDiagnostics']['attempts'] for _, row in _joined(self.run)],
                         [row['trackingDiagnostics']['attempts'] for row in self.fits])

    def test_sidecar_replaced_after_selection(self):
        data = monitor.event_feed(self.run, 'recent=10')
        key = data['events'][1]['detail']
        replacement = self.run/'replacement'
        replacement.write_bytes(self.sidecar.read_bytes())
        replacement.replace(self.sidecar)
        self.assertIsNone(monitor.event_feed(self.run, 'detail='+key))

    def test_verified_set_uses_original_ids_and_writes_ordinary_json(self):
        folder = self.run/'set_alignment'
        folder.mkdir()
        path = folder/'events.json'
        spec = dict(firstTF=99, trackSetID=4, appliedCalibrationID='cal', sourceRunID='r',
                    geometryHash='verified', alignmentStatus='STABLE', ckfChi2Cut=10000)
        children = self.run/'children.jsonl'
        with children.open('rb') as c, self.path.open('rb') as t:
            c.readline()
            child = dict(json.loads(c.readline()), **spec, originalTFID=100)
            t.readline()
            (self.run/'display-offsets.json').write_text(json.dumps([[0,t.tell()]]))
        children.write_text(json.dumps(child)+'\n')
        geometry = dict(Geometry().config, updates=[{}])
        expected = monitor.verified_display(self.run, geometry, spec)
        compact = monitor.verified_display(self.run, geometry, spec, compact=True)
        monitor.publish_display(path, dict(run_id='r', cutoff=10000, events=[], planes={}), compact)
        self.assertEqual(json.loads(path.read_bytes()), json.loads(json.dumps(expected)))
        self.assertEqual(expected['events'][0]['tf'], 100)
        self.assertEqual(expected['events'][0]['attempts'][0]['seed'], 1)

    def test_seed_fallback_skipped_and_same_cursor_after_verification(self):
        from visualization.mosaix import tracking_monitor as tracking
        tracking_monitor(self.run)
        with patch.object(tracking, 'seed_source', return_value='complete'), \
             patch.object(tracking, 'saved_seeds', side_effect=AssertionError('No PODIO fallback expected')), \
             patch.object(tracking._JournalPair, 'consume', side_effect=AssertionError('Re-read journal')):
            self.assertEqual(tracking_monitor(self.run), self.statistics)

    def test_compressed_record_corruption_and_legacy_inputs(self):
        self.verify(self.rows)
        for bad in (self.rows[1:], self.rows[:-1], self.rows*2, self.fits):
            with self.assertRaises(ValueError):
                self.verify(bad)
        for key, value in [('rawSize', 1), ('offset', -1), ('size', 1), ('size', True),
                           ('rawSize', 64*1024**2+1)]:
            broken = deepcopy(self.rows)
            broken[0]['trackingDiagnostics']['attemptsRef'][key] = value
            with self.assertRaises(ValueError):
                self.verify(broken)
        for key in ('tfID', 'eventID'):
            with self.assertRaises(ValueError):
                self.verify([dict(self.rows[0], **{key: 999}), *self.rows[1:]])
        broken = deepcopy(self.rows)
        broken[1]['trackingDiagnostics']['attemptStatusCounts'] = {}
        with self.assertRaises(ValueError):
            self.verify(broken)
        raw = self.sidecar.read_bytes()
        for damaged in (raw[:-1], raw+b'x', b'x'*8 + raw[8:]):
            self.sidecar.write_bytes(damaged)
            with self.assertRaises(ValueError):
                self.verify(self.rows)
        self.sidecar.unlink()
        with self.assertRaises(ValueError):
            self.verify(self.rows)
        self.verify(self.fits)
        self.sidecar.symlink_to(self.path)
        with self.assertRaises(ValueError):
            self.verify(self.rows)

    def test_final_publication_keeps_only_locators_and_exact_archive(self):
        out = self.run/'set_alignment/events.json'
        out.parent.mkdir()
        def block(k, events):
            return dict(run_id='r', cutoff=10, planes={str(k):self.original['planes'][0]},
                        events=[dict(e, version=k, set=k, event=2) for e in events])
        first, second = block(0, self.original['events'][:4]), block(1, self.original['events'][4:])
        state = monitor.publish_display(out, dict(run_id='r', cutoff=10, events=[], planes={}), second)
        self.assertTrue(all('attempts' not in row and 'tracks' not in row for row in state['events']))
        key = monitor.event_feed(self.run, 'recent=10')['final']['events'][0]['detail']
        monitor.publish_display(out, state, first)
        self.assertIsNone(monitor.event_feed(self.run, 'detail='+key))
        actual = json.loads(out.read_bytes())
        self.assertEqual(actual, json.loads(json.dumps(monitor.merge_display(second, first))))
        self.assertEqual(monitor.event_monitor(self.run)['final'], monitor.match_events(self.original, actual))
        rows = monitor.event_feed(self.run, 'recent=10')['final']['events']
        self.assertTrue(all(row['acquisitionEvent'] == 1 for row in rows))
        self.assertTrue(all('attempts' in e for e in rows[-10:]))
        self.assertTrue(all('attempts' not in e for e in rows[:-10]))

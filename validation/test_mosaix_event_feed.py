"""Compact event index, immutable older details and full offline compatibility."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geometry.mosaix import Geometry, encode
from visualization.mosaix import event_monitor as monitor


class CompactEventTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / 'geometry.json').write_text(json.dumps(Geometry().config))
        self.manifest = self.root / 'manifest.json'
        self.manifest.write_text(json.dumps(dict(run_id='sample',
            config=dict(monitoring=dict(example_events=[[6371, 0]])))))
        self.append(6371)  # Run 93 example preceding the history window.
        for tf in range(7000, 7200):
            self.append(tf)

    def append(self, tf):
        cell = encode(0, 2, 3, 4)
        child = dict(run=93, tfID=tf, eventID=0, alignmentVersion=0,
                     rawHits=[[cell, 1, 0]], hits=[dict(layer=0)],
                     recHits=[dict(cellID=cell, positionMM=[250, 0, 0], timeNS=tf)])
        fit = dict(tfID=tf, eventID=0, resolvedTracks=[],
                   trackingDiagnostics=dict(seedCount=1, attempts=[dict(seed=tf)]))
        for key, record in [('children', child), ('tracks', fit)]:
            with (self.root / f'{key}.jsonl').open('a') as stream:
                print(json.dumps(record, sort_keys=True), file=stream)

    def test_only_explicit_examples_are_kept_even_for_run93(self):
        before = monitor.event_monitor(self.root)
        self.assertEqual([e['tf'] for e in before['events'] if e['example']], [6371])
        self.manifest.write_text(json.dumps(dict(run_id='sample')))
        unpinned = monitor.event_monitor(self.root)
        self.assertEqual(len(unpinned['events']), monitor.LIMIT)
        self.assertFalse(any(e['example'] for e in unpinned['events']))
        self.manifest.write_text(json.dumps(dict(run_id='sample', config=dict(
            monitoring=dict(example_events=[[7000, 0], [6371, 1]])))))
        changed = monitor.event_monitor(self.root, compact=True)
        self.assertEqual([e['tf'] for e in changed['events'] if e.get('example')], [7000])

    def test_other_run_can_pin_its_own_event(self):
        path = self.root / 'children.jsonl'
        rows = [dict(json.loads(line), run=105) for line in path.read_text().splitlines()]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        pinned = [e for e in monitor.event_monitor(self.root)['events'] if e['example']]
        self.assertEqual([(e['run'], e['tf'], e['event']) for e in pinned], [(105, 6371, 0)])

    def test_saved_event_details_are_individually_readable(self):
        from visualization.mosaix.archive import pack_events
        original = json.loads(json.dumps(monitor.event_monitor(self.root)))
        payload = {"/events.json": json.dumps(original).encode()}
        pack_events(payload)
        compact = json.loads(payload["/events.json"])
        self.assertEqual(compact['events'][-10:], original['events'][-10:])
        for i, row in enumerate(compact['events'][:-10]):
            detail = json.loads(payload["/events.json?detail=" + row['detail']])
            self.assertEqual(detail, dict(detail=row['detail'], event=original['events'][i]))

    def test_recent_complete_history_exact_and_renumbered(self):
        before = monitor.event_monitor(self.root)
        folder = self.root / 'set_alignment'
        folder.mkdir()
        # Re-splitting changed the child IDs, but hit identities match.
        final = dict(run_id='sample', planes={'1': before['planes'][0]}, events=[
            dict(e, event=2, version=1, set=1) for e in before['events']])
        (folder / 'events.json').write_text(json.dumps(final))
        index = monitor.event_feed(self.root, 'recent=10')
        self.assertIs(index, monitor.event_feed(self.root, 'recent=10'))
        original = monitor.event_monitor(self.root)
        self.assertLess(len(json.dumps(index)), len(json.dumps(original)) / 2)
        for full, compact in [(original, index), (original['final'], index['final'])]:
            events = compact['events']
            self.assertEqual(len(events), 201)
            self.assertEqual(events[-10:], full['events'][-10:])
            self.assertTrue(events[0]['example'])
            self.assertIn('raw', events[0])
            self.assertNotIn('attempts', events[0])
            self.assertNotIn('raw', events[1])
            for row, expected in zip(events[:-10], full['events'][:-10]):
                detail = monitor.event_feed(self.root, 'detail=' + row['detail'])
                self.assertEqual(detail, dict(event=expected, detail=row['detail']))
            self.assertTrue(all('detail' not in row for row in full['events']))
        self.assertTrue(all(row['acquisitionEvent'] == 0 for row in index['final']['events']))

    def test_pinned_generation_and_expiration(self):
        rows = monitor.event_feed(self.root, 'recent=10')['events']
        query = 'detail=' + rows[1]['detail']
        self.assertIsNone(monitor.event_feed(self.root / 'other', query))
        self.append(7200)
        newer = monitor.event_feed(self.root, 'recent=10')['events']
        self.assertEqual(newer[1]['tf'], 7001)
        self.assertEqual(monitor.event_feed(self.root, query)['event']['tf'], 7000)
        self.append(7201)
        monitor.event_feed(self.root, 'recent=10')
        self.assertIsNone(monitor.event_feed(self.root, query))
        for bad in ('detail=../../other', 'detail=1', 'recent=0', 'recent=10&other=true'):
            with self.assertRaises(ValueError):
                monitor.event_feed(self.root, bad)

    def test_pending_and_bad_sidecar_do_not_prevent_live_browsing(self):
        folder = self.root / 'set_alignment'
        folder.mkdir()
        (folder / 'progress.json').write_text('{"state":"RUNNING"}')
        index = monitor.event_feed(self.root, 'recent=10')
        self.assertEqual(index['final'], {'status': 'pending'})
        self.assertIs(index, monitor.event_feed(self.root, 'recent=10'))
        (folder / 'events.json').write_text('{"run_id":"sample","events":[{}]}')
        index = monitor.event_feed(self.root, 'recent=10')
        self.assertEqual(index['final'], {'status': 'unavailable'})
        self.assertEqual(index['events'][-1]['tf'], 7199)

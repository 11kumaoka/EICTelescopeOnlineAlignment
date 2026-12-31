"""Backlog changes must not trigger a refresh of all fits and residuals."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from visualization.mosaix import server
from visualization.mosaix.set_monitor import export_set_report


class BacklogMonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        folder = self.run / 'set_alignment'
        folder.mkdir()
        (folder / 'progress.json').write_text(json.dumps({
            'schema': server.SET_SCHEMA, 'run_id': 'example', 'sets': [], 'state': 'RUNNING'}))
        self.path = folder / 'backlog.json'
        self.sample = dict(run_id='example', retention='segmented', queued_sets=3,
                           acquired_tf=91_400, finalized_tf=0, pending_tf=91_400,
                           oldest_wait_s=12.2, free_bytes=None, private_path='secret',
                           history=[dict(elapsed_s=i, queued_sets=3, other='secret') for i in range(200)])

    def feed(self, query):
        return server.live_feed('/set_alignment.json' + query, self.run / 'snapshots', [self.run], None)

    def test_cheap_live_feed_and_embedded_archives(self):
        compact, etag = self.feed('?compact=1')
        self.assertTrue(json.loads(compact)['live_backlog'])
        self.assertFalse(json.loads(self.feed('?backlog=1')[0])['enabled'])
        self.assertNotIn('backlog', json.loads(self.feed('')[0])['runs'][0])
        with patch('visualization.mosaix.server.set_monitor', side_effect=AssertionError):
            self.path.write_text(json.dumps(self.sample))
            first, stamp = self.feed('?backlog=1')
            self.assertEqual(self.feed('?compact=1'), (compact, etag))
            self.assertNotIn(b'secret', first)
            data, = json.loads(first)['runs']
            self.assertEqual(data['queued_sets'], 3)
            self.assertEqual(len(data['history']), 180)
            self.assertEqual(data['history'][0], dict(elapsed_s=20, queued_sets=3))
            self.path.write_text(json.dumps(dict(self.sample, queued_sets=0)))
            last, newer = self.feed('?backlog=1')
            self.assertNotEqual(stamp, newer)
            self.assertEqual(self.feed('?compact=1'), (compact, etag))
        expected, = json.loads(last)['runs']
        self.assertEqual(json.loads(self.feed('')[0])['runs'][0]['backlog'], expected)
        output = self.run / 'report.html'
        export_set_report(self.run, output)
        encoded = output.read_text().split('id="set-summary">')[1].split('</script>')[0]
        self.assertEqual(json.loads(encoded)['runs'][0]['backlog'], expected)

    def test_reject_invalid_rows_and_wrong_run(self):
        for change in (dict(active_sets=True), dict(pending_tf=-1),
                       dict(history=[dict(elapsed_s=float('inf'))]), dict(run_id='mismatch')):
            self.path.write_text(json.dumps(dict(self.sample, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.feed('')
        self.path.unlink()
        self.path.symlink_to(self.path.with_name('progress.json'))
        with self.assertRaises(ValueError):
            self.feed('?backlog=1')

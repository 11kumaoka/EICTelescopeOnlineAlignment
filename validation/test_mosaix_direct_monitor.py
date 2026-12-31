"""Direct MXTF carries relative windows, without the legacy TF Builder journal."""
import base64
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from visualization.mosaix import archive, server


class DirectMonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name) / 'run-direct'
        self.snapshots = self.run / 'snapshots'
        self.snapshots.mkdir(parents=True)
        self.manifest = self.run / 'manifest.json'
        self.config = dict(run_id=self.run.name, config=dict(input_mode='direct-mxtf', private='secret'))
        self.manifest.write_text(json.dumps(self.config))

    def test_live_direct_marker_is_explicit_and_scoped_to_one_run(self):
        windows = Mock()
        windows.snapshot.return_value = None
        def feed():
            return server.feed('/subtf.json', self.snapshots, [self.run], windows)
        self.assertEqual(feed(), dict(input_mode='direct-mxtf', run_id=self.run.name, available=False))
        windows.snapshot.assert_not_called()
        for bad in (dict(self.config, run_id='other'), dict(self.config, config={}),
                    dict(self.config, config=dict(input_mode='mxcr')), {}):
            self.manifest.write_text(json.dumps(bad))
            self.assertIsNone(feed())
        self.manifest.rename(self.run / 'elsewhere')
        self.assertIsNone(feed())
        self.manifest.symlink_to(self.run / 'elsewhere')
        self.assertIsNone(feed())

    def test_complete_archive_checks_all_other_feeds(self):
        meta = dict(file='snapshot_000001.root', run_id=self.run.name, snapshot_id=1, timeframes=9)
        (self.snapshots/'latest.json').write_text(json.dumps(meta))
        (self.snapshots/meta['file']).write_bytes(b'root')
        (self.run/'state.json').write_text(json.dumps(dict(run_id=self.run.name, state='completed', ended_at='now')))
        bundle = self.run/'jsroot.js'
        bundle.write_bytes(b'/* fixture */')
        (self.run/'LICENSE').write_text('Test')
        (self.run/'set_alignment').mkdir()
        feeds = {'/events.json':dict(events=[], final=dict(run_id=self.run.name, events=[])),
                 '/tracking.json':dict(versions={}, pending=0, unread=False),
                 '/set_alignment.json':dict(runs=[dict(schema=server.SET_SCHEMA, run_id=self.run.name,
                                                           state='COMPLETED', sets=[])])}
        live_feed = server.feed
        def feed(route, *args):
            return live_feed(route, *args) if route == '/subtf.json' else feeds.get(route, dict(runs=[]))
        with patch.object(server, 'BUNDLE', bundle), patch.object(server, 'feed', feed), \
                patch.object(server, 'SHA256', hashlib.sha256(bundle.read_bytes()).hexdigest()):
            target = self.run/'monitor.html'
            saved = archive.export(self.run, target, require_complete=True)
            self.assertEqual(saved.timeframes, 9)
            page = target.read_text()
            self.assertIn('MXTF acquisition completed', page)
            self.assertIn('window.mosaixDirectMxtf = true', page)
            data = json.loads(re.search('id="archive-data">(.*?)</script>', page)[1])
            status = json.loads(base64.b64decode(data['/subtf.json']))
            self.assertEqual(status, dict(input_mode='direct-mxtf', run_id=self.run.name, available=False))
            with patch.dict(feeds, {'/tracking.json':dict(versions={}, pending=1)}), \
                    self.assertRaisesRegex(RuntimeError, 'unpaired tracking records'):
                archive.export(self.run, self.run/'bad.html', require_complete=True)
            self.manifest.unlink()
            with self.assertRaisesRegex(RuntimeError, '/subtf.json'):
                archive.export(self.run, self.run/'legacy.html', require_complete=True)

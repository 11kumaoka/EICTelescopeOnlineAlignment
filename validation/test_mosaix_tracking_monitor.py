"""Tracking diagnostics need only standard-library JSON journals, including for live runs."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geometry.mosaix import Geometry
from visualization.mosaix.event_monitor import event_monitor
from visualization.mosaix.tracking_monitor import tracking_monitor, no_track_stage, residual_um


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.children = self.run/'children.jsonl'
        self.tracks = self.run/'tracks.jsonl'
        (self.run/'geometry.json').write_text(json.dumps(Geometry().config))

    def add_child(self, tf, version=0):
        row = dict(run=93, tfID=tf, eventID=1, alignmentVersion=version, rawHits=[],
                   hits=[dict(layer=0), dict(layer=4, nominalWindow=dict(relativeWindow=7))],
                   recHits=[dict(positionMM=[250.,0.,0.]), dict(positionMM=[410.,1.5,1.7])])
        with self.children.open('a') as f:
            print(json.dumps(row), file=f)

    def add_track(self, tf, legacy=False):
        track = dict(hitIndices=[0], positionMM=[250.,0.,0.], momentumGeV=[-1.,-.01,-.01],
                     ndf=2, chi2=0., outliers=1)
        if not legacy:
            track.update(measurementChi2=[0.], outlierChi2=[15.], outlierIndices=[1])
        row = dict(tfID=tf, eventID=1, tracks=[track], resolvedTracks=[track],
                   alignmentDecisions=['outlier'] if legacy else ['accepted'])
        with self.tracks.open('a') as f:
            print(json.dumps(row), file=f)

    def test_chunked_catch_up_does_not_double_count(self):
        for i in range(4):
            self.add_child(i)
            self.add_track(i)
        previous = 0
        for i in range(4):
            row = tracking_monitor(self.run, byte_budget=1)
            self.assertEqual(row["versions"][0]["events"], i + 1)
            if i < 3:
                self.assertGreater(row['continuation'], previous)
                previous = row['continuation']
        self.assertNotIn('continuation', row)
        self.assertEqual(row, tracking_monitor(self.run))

    def test_out_of_order_truncated_and_independent_versions(self):
        self.assertIsNone(tracking_monitor(self.run))
        self.add_child(5)
        self.add_child(6, 1)
        self.add_track(6, True)
        a = tracking_monitor(self.run)
        self.assertEqual(a['pending'], 1)
        self.assertEqual(a['versions'][1]['missingIds'], 1)
        self.assertEqual(a['versions'][1]['decisions'], {'outlier':1})
        self.add_track(5)
        with self.tracks.open('a') as f:
            f.write('{"tfID":42348,')
        b = tracking_monitor(self.run)
        self.assertTrue(b['unread'])
        self.assertEqual(tracking_monitor(self.run), b)
        self.assertNotIn(0, a['versions'])
        layer = b['versions'][0]['layers'][4]['outlier']
        self.assertEqual(layer['n'], 1)
        self.assertEqual(layer['chi2'][5], 1)
        self.assertEqual(layer['radius'][7], 1)
        self.assertEqual(b['versions'][0]['acceptedWithOutliers'], 1)
        self.add_child(42348)
        with self.tracks.open('a') as f:
            f.write('"eventID":1,"resolvedTracks":[],"tracks":[],"trackingDiagnostics":{"seedCount":2,'
                    '"attempts":[{"status":"tooFewMeasurements"}]}}\n')
        c = tracking_monitor(self.run)
        self.assertFalse(c['unread'])
        self.assertEqual(c['pending'], 0)
        self.assertEqual(c['versions'][0]['events'], 2)
        self.assertEqual(c['versions'][0]['noTrack'], {'ckf':1})
        self.assertEqual(c['versions'][0]['attempts'], {'tooFewMeasurements':1})
        self.tracks.write_text('')
        self.children.write_text('')
        self.assertEqual(tracking_monitor(self.run)['versions'], {})

    def test_examples_residual_and_stage(self):
        (self.run / 'manifest.json').write_text(json.dumps(dict(
            config=dict(monitoring=dict(example_events=[[42348, 1]])))))
        self.add_child(42348)
        self.add_track(42348)
        item = event_monitor(self.run)['events'][0]
        self.assertTrue(item['example'])
        track = item['tracks'][0]
        self.assertEqual(track['alignment'], 'accepted')
        hit = track['outlierClusters'][0]
        self.assertEqual(hit['window'], 7)
        self.assertAlmostEqual(hit['residualUm'][0], -100)
        self.assertAlmostEqual(hit['residualUm'][1], 100)
        self.assertIsNone(residual_um([1,2,3],[0,0,0],[0,1,0]))
        row = dict(resolvedTracks=[],tracks=[])
        self.assertEqual(no_track_stage(row), 'seedOrCkf')
        self.assertEqual(no_track_stage(row, 0), 'noSeed')
        self.assertEqual(no_track_stage(row, 2), 'ckf')
        self.assertEqual(no_track_stage(dict(row, tracks=[{}])), 'ambiguity')
        self.assertEqual(no_track_stage(dict(row, trackingDiagnostics={'seedCount':0}), 2), 'noSeed')

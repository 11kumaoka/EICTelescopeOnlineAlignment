"""Small checks for verified live/offline event matching and paired tracking controls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from geometry.mosaix import Geometry, encode
from research_common import digest, write_json
from validation import run93_tracking as ab
from validation.test_mosaix_wire_segments import SegmentedWire
from visualization.mosaix import event_monitor as monitor


def journal(path, rows):
    with path.open('w') as out:
        for row in rows:
            print(json.dumps(row), file=out)


class TrackingTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.root = self.run/'set_alignment'
        self.root.mkdir()
        self.wire = self.run/'input'
        self.rows = [dict(timeframe_id=i+42, hits=[[l, 0, i, 3, 1] for l in range(6)]) for i in range(13)]
        journal(self.wire, self.rows)
        self.model = Geometry()
        self.child = dict(tfID=42, eventID=0, run=93, alignmentVersion=0,
                          rawHits=[[encode(0, 2, 1, 4), 1, 50000]], hits=[dict(layer=0)],
                          recHits=[dict(cellID=encode(0, 2, 1, 4), timeNS=50, positionMM=[250,0,1])])
        self.fit = dict(tfID=42, eventID=0, resolvedTracks=[], tracks=[],
                        trackingDiagnostics=dict(seedCount=2, tileRetrySeeds=1))
        self.spec = dict(firstTF=41, trackSetID=6, appliedCalibrationID='cal-6',
                         sourceRunID='run93', geometryHash='hash', alignmentStatus='INCOMPLETE',
                         ckfChi2Cut=10000)

    def test_verified_display_renumbered_child_and_incomplete_set(self):
        write_json(self.run/'geometry.json', self.model.config)
        write_json(self.run/'manifest.json', dict(run_id='run93'))
        journal(self.run/'children.jsonl', [self.child])
        journal(self.run/'tracks.jsonl', [self.fit])
        write_json(self.root/'progress.json', dict(state='RUNNING'))
        self.assertEqual(monitor.event_monitor(self.run)['final']['status'], 'pending')
        corrected = ab.set_replay.compose(self.model.config, [[0., .1, 0., 0., 0., 0.]]*6)
        directory = self.run/'final'
        directory.mkdir()
        rec = dict(self.child, **self.spec, tfID=1, originalTFID=42, eventID=1)
        journal(directory/'children.jsonl', [rec])
        journal(directory/'tracks.jsonl', [dict(self.fit,tfID=1,eventID=1)])
        write_json(directory/'display-offsets.json', [[0,0]])
        display = monitor.verified_display(directory, corrected, dict(self.spec, exampleEvents=[[42, 1]]))
        self.assertTrue(display["events"][0]["example"])
        write_json(self.root/'events.json', display)
        data = monitor.event_monitor(self.run)
        current = data['events'][0]
        event = data['final']['events'][0]
        self.assertEqual((event['set'],event['tf'],event['event'],event['acquisitionEvent']), (6,42,1,0))
        self.assertEqual((event['setStatus'],event['calibration'],event['tileRetrySeeds']), ('INCOMPLETE','cal-6',1))
        self.assertAlmostEqual(event['raw'][0][1]-current['raw'][0][1], .1)
        self.assertIn('6', data['final']['planes'])
        self.assertEqual(data['final']['status'], 'ready')
        journal(self.run/'children.jsonl', [dict(self.child, eventID=1, rawHits=[[encode(0,2,2,4),1,50000]])])
        journal(self.run/'tracks.jsonl', [dict(self.fit,eventID=1)])
        self.assertIsNone(monitor.event_monitor(self.run)['final']['events'][0]['acquisitionEvent'])
        with self.assertRaises(ValueError):
            monitor.verified_display(directory, corrected, dict(self.spec, geometryHash='wrong'))
        (self.root/'events.json').write_text('{"run_id":"another"}')
        stale = monitor.event_monitor(self.run)
        self.assertEqual(stale['final']['status'],'unavailable')
        self.assertEqual(len(stale['events']),1)

    def test_no_ambiguous_pair_or_different_tf(self):
        a = dict(identity='key', tf=1, event=0, run=93)
        other = dict(a,event=1)
        match = lambda x,y: monitor.match_events(dict(events=x),dict(events=y))['events'][0]['acquisitionEvent']
        self.assertIsNone(match([a,other],[a]))
        self.assertIsNone(match([a],[a,other]))
        self.assertIsNone(match([a],[dict(a,tf=2)]))
        self.assertIsNone(match([a],[dict(a,run=94)]))
        self.assertIsNone(match([a],[dict(a,identity=None)]))

    def test_late_worker_keeps_latest_200_and_examples(self):
        def block(s, start, n):
            return dict(run_id='r',cutoff=10000,planes={str(s):[]},
                        events=[dict(tf=i,event=0,set=s,example=(i==1)) for i in range(start,start+n)])
        merged = monitor.merge_display(block(2,301,200),block(1,0,301))
        self.assertEqual([e['tf'] for e in merged['events']], [1,*range(301,501)])
        self.assertEqual(set(monitor.merge_display(merged,block(3,501,200))['planes']),{'1','3'})
        with self.assertRaises(ValueError):
            monitor.merge_display(merged,block(0,1,1))

    def test_mixing_is_a_permutation_per_layer(self):
        path = self.run/'mixed'
        ab.mix(self.wire,path,42,13)
        mixed = list(map(json.loads,path.read_text().splitlines()))
        self.assertEqual([r['timeframe_id'] for r in mixed],list(range(42,55)))
        for r in mixed:
            self.assertEqual(len(set(h[2] for h in r['hits'])),6)
        self.assertEqual(sorted(h for r in mixed for h in r['hits']),sorted(h for r in self.rows for h in r['hits']))
        with self.assertRaises(ValueError):
            ab.mix(self.wire,path,42,5)

    def test_paired_comparison_from_archive(self):
        (self.run/'builder').mkdir()
        source = self.run/'builder/wire.jsonl'
        source.write_bytes(self.wire.read_bytes())
        write_json(self.run/'manifest.json', dict(config={}))
        self.check_paired(0)
        self.assertEqual(source.read_bytes(), self.wire.read_bytes())

    def test_paired_comparison_across_received_segments(self):
        received = self.run/'received'
        received.mkdir()
        write_json(self.run/'manifest.json', dict(config=dict(wire_segment_tfs=8)))
        prefix = [json.dumps(dict(timeframe_id=i, hits=[]))+'\n' for i in range(42)]
        with SegmentedWire(received, 8) as writer:
            for line in prefix + self.wire.read_text().splitlines(keepends=True):
                writer.write(line)
        before = {path:digest(path) for path in (received/'wire').iterdir()}
        self.check_paired(sum(map(len, prefix)))
        self.assertEqual(before, {path:digest(path) for path in (received/'wire').iterdir()})

    def check_paired(self, start):
        mask=self.root/'pixel_mask.json'
        write_json(mask, [])
        data=dict(run_id='run93',run_number=93,geometry=self.model.config,set_id=0,first_tf=42,last_tf=54,
                  status='STABLE',calibration_id='cal-0',geometry_hash=ab.set_replay.geometry_hash(self.model.config),
                  mask_sha256=digest(mask),byte_start=start,byte_end=start+self.wire.stat().st_size,
                  wire_sha256=digest(self.wire))
        (self.root/'set-000000').mkdir()
        write_json(self.root/'set-000000/calibration.json',data)
        write_json(self.root/'progress.json',dict(run_id='run93',state='COMPLETED',sets=[dict(set_id=0)]))
        write_json(self.root/'initial.json',dict(mask_sha256=digest(mask),
                   settings=dict(seed_mm=5.,preferred_mm=3.,search_cut=10000.)))
        calls=[]
        def stub(work, wire, geometry, pixel_mask, **kw):
            enabled = kw['tracking_variant']
            self.assertEqual((geometry,pixel_mask),(data['geometry'],mask))
            calls.append((digest(wire),enabled))
            items=[dict(hitIndices=[3,2,1,0], states=[dict(residualMM=[.003,.004])]*4,
                        tileRetry=True,outliers=0)] if enabled else []
            journal(Path(work)/'tracks.jsonl',[dict(self.fit,measurements=4,resolvedTracks=items)])
            journal(Path(work)/'children.jsonl',[dict(self.child,recHits=self.child['recHits']*4,
                                                      hits=[dict(parentRecHitIndex=i) for i in range(4)])])
            return dict(events=1,resolved=len(items),tracks=0)
        with patch.object(ab.set_replay,'replay',side_effect=stub):
            report=ab.compare(self.run,self.run,self.run/'result.json')
        self.assertEqual([e for k,e in calls],[False,True]*2)
        self.assertEqual(calls[0][0],calls[1][0])
        self.assertEqual(calls[2][0],calls[3][0])
        self.assertNotEqual(calls[0][0],calls[2][0])
        self.assertEqual(report['measured']['changes'],dict(kept=0,added=1,missing=0))
        self.assertEqual(report['mixed']['updated']['retry_tracks'],1)
        self.assertNotIn('stable_residual_rms_um',report['mixed']['updated'])
        self.assertAlmostEqual(report['measured']['updated']['stable_residual_rms_um'],(25/2)**.5)
        self.assertFalse(list(self.run.rglob('mixed.jsonl')))

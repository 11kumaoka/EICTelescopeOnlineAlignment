"""Event display checks using small out-of-order audit journals."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geometry.mosaix import Geometry, encode
from visualization.mosaix.event_monitor import event_monitor


class EventMonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.geometry = Geometry()
        (self.root / 'geometry.json').write_text(json.dumps(self.geometry.config))
        self.children = self.root / 'children.jsonl'
        self.tracks = self.root / 'tracks.jsonl'

    def child(self, tf, event=0, version=0):
        self.append(self.children, dict(run=93, tfID=tf, eventID=event, alignmentVersion=version,
                    rawHits=[[encode(1, 2, 3, 4), 1, 0]], hits=[dict(layer=0), dict(layer=1)],
                    recHits=[dict(positionMM=[250, 0, 0]), dict(positionMM=[300, 1, 2])]))

    def track(self, tf, event=0, indices=()):
        tracks = [dict(hitIndices=[i], positionMM=[249, 0, 0], momentumGeV=[1, 0, .01],
                       chi2=1, ndf=2) for i in indices]
        self.append(self.tracks, dict(tfID=tf, eventID=event, resolvedTracks=tracks))

    @staticmethod
    def append(path, record):
        with path.open('a') as stream:
            print(json.dumps(record), file=stream)

    def test_matching(self):
        self.assertIsNone(event_monitor(self.root))
        self.child(5, 1)
        self.child(5)
        self.track(5, 0, (1, 0))
        self.track(5, 1)
        self.child(6)
        with self.tracks.open('a') as stream:
            stream.write('{"tfID":6')
        events = event_monitor(self.root)['events']
        self.assertEqual([r['event'] for r in events], [0, 1])
        self.assertEqual(events[0]['raw'][0], self.geometry.pixel_global(1, 2, 3, 4))
        self.assertEqual(events[0]['tracks'][0]['clusters'][0]['position'], [300, 1, 2])
        self.assertEqual(events[0]['tracks'][1]['clusters'][0]['layer'], 0)
        self.assertFalse(events[1]['tracks'])
        with self.tracks.open('a') as stream:
            stream.write(',"eventID":0,"resolvedTracks":[]}\n')
        self.assertEqual(event_monitor(self.root)['events'][-1]['tf'], 6)

    def test_invalid_cluster(self):
        self.child(1)
        self.track(1, 0, (-1,))
        with self.assertRaises(ValueError):
            event_monitor(self.root)

    def test_versioned_surface(self):
        self.child(2, version=3)
        self.track(2)
        directory = self.root / 'mille'
        directory.mkdir()
        self.assertFalse(event_monitor(self.root)['events'])
        positions = []
        for i in range(6):
            for j in range(12):
                pose = self.geometry.tile_pose(i, j)
                transform = [list(row) + [v] for row, v in zip(pose.rotation, pose.translation)]
                transform[2][3] += 1
                positions.append(dict(layer=i, tile=j, volume=encode(i, j, 0, 0),
                                      transform=transform + [[0, 0, 0, 1]]))
        (directory / 'v3.surfaces.json').write_text(json.dumps(dict(positions=positions)))
        point = event_monitor(self.root)['events'][0]['raw'][0]
        self.assertAlmostEqual(point[2], self.geometry.pixel_global(1, 2, 3, 4)[2] + 1)

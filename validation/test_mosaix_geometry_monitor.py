"""Exercise non-commuting geometry updates, absent data and non-rigid snapshots."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geometry.mosaix.cellid import encode
from geometry.transforms import RigidTransform, axis_rotation, rotation_exp, multiply
from visualization.mosaix.geometry_monitor import history


class HistoryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/'mailbox').mkdir()
        (self.root/'mille').mkdir()
        self.center = (280., 14., -9.)
        self.old = [RigidTransform(axis_rotation('z', 0.01*i), (280., 14.+i-5.5, -9.+(i%2)-0.5))
                    for i in range(12)]
        self.publish(0, self.old)

    def publish(self, v, poses, applied=True):
        tiles = [dict(layer=2, tile=i, volume=encode(2,i,0,0), center_mm=p.translation,
                      transform=[[*r, t] for r,t in zip(p.rotation,p.translation)] + [[0,0,0,1]])
                 for i,p in enumerate(poses)]
        (self.root/f'mille/v{v}.surfaces.json').write_text(json.dumps(
            dict(positions=tiles[::-1], snapshot_sha256=str(v))))
        state = dict(run_id='test', run_number=1, identity={}, version=v, snapshot_sha256=str(v),
                     first_sequence=100*v, applied=applied)
        if v:
            state.update(parent_version=v-1, parent_snapshot_sha256=str(v-1), schema='coarse')
        (self.root/f'mailbox/v{v}.json').write_text(json.dumps(state))

    def test_composition(self):
        q1, q2 = axis_rotation('x', .1), axis_rotation('y', -.2)
        first = [p.updated(q1, (.001, .002, 0.), self.center) for p in self.old]
        second = [p.updated(q2, pivot=(280.001, 14.002, -9.)) for p in first]
        self.publish(1, first)
        self.publish(2, second)
        row = history(self.root)['updates'][-1]
        self.assertIsNone(row['batch_id'])
        self.assertIsNone(row['cumulative'][0])
        self.assertLess(math.dist(row['applied'][2], [0.,0.,0.,0.,-200.,0.]), 1e-9)
        total = row['cumulative'][2]
        self.assertLess(math.dist(total[:3], [1.,2.,0.]), 1e-9)
        self.assertGreater(abs(total[5]), 1.)  # Adding rotation vectors would give zero.
        reconstructed = rotation_exp([x/1000 for x in total[3:]])
        for a,b in zip(reconstructed, multiply(q2,q1)):
            self.assertLess(math.dist(a,b), 1e-12)

    def test_unapplied_and_late_surface(self):
        self.publish(1, self.old, applied=False)
        self.assertEqual(len(history(self.root)['updates']), 1)
        self.publish(1, self.old)
        path = self.root/'mille/v1.surfaces.json'
        path.rename(path.with_suffix('.tmp'))
        self.assertIsNone(history(self.root)['updates'][1]['applied'][2])
        path.with_suffix('.tmp').rename(path)
        self.assertEqual(history(self.root)['updates'][1]['applied'][2], [0.]*6)

    def test_missing_or_nonrigid_tile(self):
        for bad in [self.old[:-1], self.old[:-1]+[self.old[-1].updated(translation=(0,.001,0))],
                    self.old[:-1]+[self.old[-1].updated(axis_rotation('z', 0.01), pivot=self.old[-1].translation)]]:
            self.publish(1, bad)
            row = history(self.root)['updates'][1]
            self.assertIsNone(row['applied'][2])
            self.assertIsNone(row['cumulative'][2])

    def test_wrong_snapshot_and_missing_baseline(self):
        self.publish(1, self.old)
        self.publish(2, self.old)
        path = self.root/'mille/v0.surfaces.json'
        path.write_text(path.read_text().replace('"snapshot_sha256": "0"', '"snapshot_sha256": "wrong"'))
        rows = history(self.root)['updates']
        self.assertIsNone(rows[1]['applied'][2])
        self.assertIsNone(rows[2]['cumulative'][2])
        self.assertEqual(rows[2]['applied'][2], [0.]*6)

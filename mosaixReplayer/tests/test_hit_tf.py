from dataclasses import FrozenInstanceError, replace
import unittest

from mosaixReplayer.hit_buffer import Batch, Corrected, Progress, Watermark
from mosaixReplayer.hit_tf import FixedTFBuilder
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.mxcr_local_time import LocalObservation
from mosaixReplayer.tests import test_hit_buffer
from mosaixReplayer.tests.test_mxcr_tf import packet, read, heartbeat, PROFILE
from mosaixReplayer.mxcr_export import wrapped_record


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.cfg = CalibrationConfig(layers=(0, 1, 2, 4), phase_tolerance=.25)
        self.tiles = dict.fromkeys(self.cfg.layers, (0,))
        self.builder = FixedTFBuilder(self.cfg, self.tiles, suppressed=True)

    def batch(self, seq, ends, rows=(), final=False):
        marks = tuple(Watermark(i, 0, 0, end) for i, end in zip(self.cfg.layers, ends))
        return Batch(True, rows, progress=Progress(1, seq, marks, final))

    def test_width_and_phase(self):
        for width in (0, 601, -50):
            with self.assertRaises(ValueError):
                FixedTFBuilder(self.cfg, self.tiles, suppressed=False, tf_width_us=width)
        with self.assertRaises(ValueError):
            FixedTFBuilder(replace(self.cfg, phase_tolerance=None), self.tiles, suppressed=True)
        b = FixedTFBuilder(self.cfg, self.tiles, suppressed=True, tf_width_us=150)
        frames = b.consume(self.batch(1, [6]*4, final=True))
        self.assertEqual([(f.begin, f.end) for f in frames], [(0, 3), (3, 6)])

    def test_slowest_clock_and_final_partial(self):
        self.assertEqual(self.builder.consume(self.batch(1, [24, 24, 11, 24])), ())
        f, = self.builder.consume(self.batch(2, [24, 24, 12, 24]))
        self.assertFalse(f.observations or f.partial)
        self.assertEqual(len(f.coverage[0].suppressed_or_unknown), 12)
        last, = self.builder.consume(self.batch(3, [24, 24, 15, 24], final=True))
        self.assertTrue(last.partial)
        self.assertEqual(last.coverage[2].end, 15)
        self.assertEqual(len(last.coverage[2].suppressed_or_unknown), 3)
        with self.assertRaises(FrozenInstanceError):
            f.begin = 42

    def test_status_empty_missing_and_known_loss(self):
        status = wrapped_record(4, 0, 1, 1, [0x9c00, 0xf001], PROFILE, tag_offset=0)
        rows = tuple(Corrected(1, w, LocalObservation(0, 0, w, read(raw)))
                     for w, raw in enumerate((packet(0, ()), status)))
        first = self.batch(1, [8]*4, rows)
        second = self.batch(2, [12]*4)
        dense = FixedTFBuilder(self.cfg, self.tiles, suppressed=False)
        dense.consume(first)
        f, = dense.consume(second)
        self.assertEqual(f.observations, rows)
        self.assertEqual(f.coverage[0].missing, tuple((w, 0) for w in range(1, 12)))
        self.builder.consume(first, known_losses=[(0, 2, 0)])
        g, = self.builder.consume(second)
        self.assertEqual(g.coverage[0].missing, ((2, 0),))
        self.assertEqual(len(g.coverage[0].suppressed_or_unknown), 10)

    def test_invalid_progress_and_late_replay(self):
        first = self.batch(1, [12]*4)
        self.builder.consume(first)
        row = Corrected(1, 11, LocalObservation(0, 0, 11, read(packet(11))))
        for bad in (first, self.batch(3, [24]*4), self.batch(2, [24]*3),
                    self.batch(2, [24]*4, (row,)), self.batch(2, [11]*4),
                    self.batch(2, [10**10]*4)):
            with self.assertRaises(ValueError):
                self.builder.consume(bad)
        self.assertEqual(self.builder.consume(self.batch(2, [24]*4))[0].tf_id, 1)

    def test_real_clock_boundaries_and_restart(self):
        fixture = test_hit_buffer.BufferTests()
        fixture.setUp()
        sync = fixture.make(local_starts={0: 2, 1: 0, 2: 0, 4: 0})
        b = FixedTFBuilder(sync.cfg, self.tiles, suppressed=True)
        for w in (0, 7, 8):
            sync.feed(4, read(packet(w)))
        initial = fixture.synchronize(sync)
        frames = b.consume(initial)
        self.assertEqual(frames[0].begin, -12)
        self.assertEqual([r.window for r in frames[0].observations], [-8, -1])
        self.assertEqual(frames[1].observations[0].window, 0)
        self.assertEqual(frames[1].coverage[0].begin, 2)
        self.assertTrue(frames[1].partial)
        self.assertEqual(frames[-1].end, 1488)
        sync.feed(0, read(packet(1499)))
        for i in self.cfg.layers:
            live = b.consume(sync.feed(i, read(heartbeat(1610))))
        self.assertTrue(any(r.observation.late for f in live for r in f.observations))
        sync.feed(0, read(packet(1608)))
        for i in self.cfg.layers:
            b.consume(sync.feed(i, read(heartbeat(1622))))
        self.assertFalse(b.consume(sync.feed(0, read(heartbeat(100)))))
        self.assertEqual(sync.state, 'RESYNCHRONIZING')
        second = fixture.synchronize(sync.restart())
        with self.assertRaises(ValueError):
            b.consume(second)
        self.assertEqual([r.window for r in b.abort()], [1608])
        next_id = b.next_id
        fresh = b.consume(second)
        self.assertEqual(fresh[0].tf_id, next_id)
        self.assertTrue(all(f.calibration_id == 2 and
                            all(r.calibration_id == 2 for r in f.observations) for f in fresh))
        with self.assertRaises(ValueError):
            b.consume(initial)

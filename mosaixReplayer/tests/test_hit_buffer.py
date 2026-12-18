import random
import unittest

from mosaixReplayer.hit_buffer import HitSynchronizer
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.tests.test_mxcr_tf import packet, read, heartbeat, trigger


class BufferTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.time = 0.
        self.cfg = CalibrationConfig(layers=(0, 1, 2, 4), radius=12, calibration_ms=25,
                                     phase_tolerance=.25)
        self.offsets = {0: 0, 1: -4, 2: 5, 4: 8}

    def make(self, **options):
        return HitSynchronizer(self.cfg, self.events.append, now=lambda: self.time, **options)

    def synchronize(self, job):
        rng = random.Random(812)
        times = sorted(t for a, b in self.cfg.intervals(0) for t in rng.sample(range(a,b), 90))
        for i, shift in self.offsets.items():
            for t in times:
                self.assertFalse(job.feed(i, read(packet(t+shift, ((t%150, 1),)))).observations)
            batch = job.feed(i, read(heartbeat(1500)))
            if i != 4:
                self.assertFalse(batch.observations)
                self.assertEqual(job.state, 'CALIBRATING')
        self.assertEqual(job.state, 'SYNCHRONIZED')
        self.assertEqual(job.job.result['offsets'], self.offsets)
        return batch

    def test_early_data_late_data_and_order(self):
        job = self.make()
        first = read(packet(0))
        control = read(trigger(12, 70))
        job.feed(4, first)
        job.feed(4, control)
        tail = read(packet(1499))
        # The first plane advances before other clocks have any data.
        job.feed(0, read(heartbeat(0)))
        batch = self.synchronize(job)
        self.assertEqual(batch.observations[0].window, -8)
        self.assertIs(batch.observations[0].observation.record, first)
        self.assertIn((4, control), batch.controls)
        self.assertEqual(len(batch.observations), 721)
        job.feed(0, tail)
        job.feed(4, read(packet(1501)))
        self.assertFalse(job.feed(0, read(heartbeat(1600))).observations)
        for i in (1, 2, 4):
            live = job.feed(i, read(heartbeat(1600)))
        self.assertEqual([r.window for r in live.observations], [1493, 1499])
        self.assertTrue(live.observations[1].observation.late)
        self.assertIs(live.observations[1].observation.record, tail)
        self.assertEqual(list(job.retained()), [])
        self.assertEqual(job.stats['bytes'], 0)

    def test_drain_only_at_clean_eos(self):
        job = self.make()
        self.synchronize(job)
        job.feed(0, read(packet(1501)))
        self.assertFalse(job.feed(0, read(heartbeat(1502))).observations)
        self.assertEqual([r.window for r in job.finish().observations], [1501])
        self.assertFalse(job.finish().observations)
        self.assertFalse(job.feed(1, read(packet(1502))).accepted)

    def test_unbracketed_tail_stays_in_quarantine(self):
        job = self.make()
        self.synchronize(job)
        late = read(packet(1501))
        job.feed(1, late)
        self.assertFalse(job.finish().observations)
        self.assertEqual(job.reason, 'unresolved_tail')
        self.assertEqual(list(job.retained()), [(1, late)])

    def test_ambiguous_input_held_without_release(self):
        job = self.make()
        for layer in self.cfg.layers:
            job.feed(layer, read(packet(20, ())))
            self.assertFalse(job.feed(layer, read(heartbeat(1500))).observations)
        self.assertEqual((job.state, job.reason), ('FAILED', 'ambiguous'))
        self.assertEqual(len(list(job.retained())), 8)
        self.assertFalse(job.feed(0, read(packet(1502))).accepted)

    def test_timeout_and_record_ownership(self):
        for options in (dict(max_records=1), dict(max_bytes=40)):
            job = self.make(**options)
            r = read(packet(3))
            self.assertTrue(job.feed(1, r).accepted)
            self.assertFalse(job.feed(0, read(packet(2))).accepted)
            self.assertEqual(job.reason, 'buffer_limit')
            self.assertEqual(list(job.retained()), [(1, r)])
        job = self.make()
        self.time = self.cfg.timeout_s
        self.assertEqual(job.poll(), 'FAILED')
        self.assertEqual(job.reason, 'timeout')
        job = self.make(max_hold_s=1.)
        job.feed(0, read(packet(8)))
        self.time += 1.
        self.assertEqual(job.poll(), 'FAILED')
        self.assertEqual(job.reason, 'hold_timeout')

    def test_blocked_clock_requires_fresh_calibration(self):
        job = self.make()
        prior = self.synchronize(job)
        job.feed(2, read(packet(1550)))
        self.assertFalse(job.feed(2, read(heartbeat(1400))).observations)
        self.assertEqual(job.state, 'RESYNCHRONIZING')
        self.assertFalse(job.feed(2, read(heartbeat(1600))).accepted)
        new = job.restart()
        self.assertEqual(len(list(job.retained())), 2)
        self.assertEqual(new.state, 'BUFFERING')
        second = self.synchronize(new)
        self.assertEqual(prior.observations[-1].calibration_id, 1)
        self.assertEqual(second.observations[0].calibration_id, 2)

    def test_duplicate_or_regression_blocks_whole_batch(self):
        for raw in (packet(1510), packet(1501)):
            job = self.make()
            self.synchronize(job)
            job.feed(0, read(packet(1510)))
            job.feed(0, read(raw))
            batch = job.feed(0, read(heartbeat(1600)))
            self.assertFalse(batch.observations)
            self.assertEqual(job.state, 'RESYNCHRONIZING')
            self.assertEqual(len(list(job.retained())), 3)

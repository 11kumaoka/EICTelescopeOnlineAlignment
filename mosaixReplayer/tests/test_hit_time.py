import random
import unittest
from types import SimpleNamespace
from dataclasses import replace

from mosaixReplayer.hit_time import Calibration, CalibrationConfig, correlate, estimate
from mosaixReplayer.mxcr_local_time import LocalClock
from mosaixReplayer.tests.test_mxcr_tf import heartbeat, packet, read, trigger


class HitTimeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = CalibrationConfig(layers=(0, 1, 2, 4), reference=2, radius=12,
                                     calibration_ms=25)
        self.offsets = {0: -12, 1: 12, 2: 0, 4: 3}

    def sample(self, drift=0, start=0):
        rng = random.Random(43)
        data = {i: {} for i in self.cfg.layers}
        for phase, (lo, hi) in enumerate(self.cfg.intervals(start)):
            for w in rng.sample(range(lo, hi), 90):
                for i, d in self.offsets.items():
                    t = w + d + (phase*drift if i == 4 else 0)
                    data[i][t] = {(0, w % 150, 0)}
        return data

    def test_extreme_lags_and_sparse_reference(self):
        result = estimate(self.sample(), self.cfg)
        self.assertEqual(result['offsets'], self.offsets)
        self.assertEqual(result['phases']['validation']['pairs']['0-1']['lag'], 24)

    def test_integer_histogram_matches_direct_count(self):
        lo, hi = 45, 130
        left = set(range(10, 200, 3))
        right = set(range(15, 150, 5))
        score = correlate(left, right, (lo, hi), 12, self.cfg)
        self.assertEqual(score['counts'], [sum(w in left and w+d in right for w in range(lo, hi))
                                           for d in range(-12, 13)])

    def test_held_out_drift(self):
        result = estimate(self.sample(drift=1), self.cfg)
        self.assertIsNone(result['offsets'])
        self.assertTrue(all(k.startswith('validation/') for k in result['failed_pairs']))
        self.assertIn('inconsistent_lag', result['phases']['validation']['pairs']['2-4']['reasons'])

    def test_non_reference_pair_can_veto(self):
        data = self.sample()
        for plane, keep in ((0, 0), (1, 1)):
            data[plane] = {w: p for j, (w, p) in enumerate(data[plane].items()) if j % 2 == keep}
        result = estimate(data, self.cfg)
        self.assertIsNone(result['offsets'])
        self.assertIn('calibration/0-1', result['failed_pairs'])
        self.assertFalse(any('/2-' in k for k in result['failed_pairs']))

    def test_periodic_competitors(self):
        data = {i: {w: {(0, w % 101, 0)} for w in range(0, 1200, 5)} for i in self.cfg.layers}
        result = estimate(data, self.cfg)
        self.assertIsNone(result['offsets'])
        self.assertIn('competing_peak', result['phases']['calibration']['pairs']['2-0']['reasons'])

    def test_multiplicity_and_hot_pixel(self):
        data = self.sample()
        expected = estimate(data, self.cfg)
        for records in data.values():
            for w in range(1200):
                records.setdefault(w, set()).add((0, 155, 443))
            for w, pixels in records.items():
                if len(pixels) > 1:
                    pixels.update((1, i, w % 443) for i in range(20))
        result = estimate(data, self.cfg)
        self.assertEqual(result['offsets'], self.offsets)
        for name, phase in result['phases'].items():
            self.assertEqual(phase['pairs'], expected['phases'][name]['pairs'])
            self.assertEqual(phase['layers'][0]['hot_pixels'], 1)

    def test_no_signal_or_missing_layer(self):
        for data in ({i: {} for i in self.cfg.layers}, self.sample() | {4: {}}):
            self.assertIsNone(estimate(data, self.cfg)['offsets'])

    def test_search_range_too_small(self):
        self.assertIsNone(estimate(self.sample(), replace(self.cfg, radius=5))['offsets'])

    def test_noise_only(self):
        for seed in range(50):
            rng = random.Random(seed)
            data = {i: {w: {(0, w % 150, 1)} for w in rng.sample(range(1200), 150)}
                    for i in self.cfg.layers}
            self.assertIsNone(estimate(data, self.cfg)['offsets'])

    def test_end_to_end_wrap_trigger_invariance_and_lag(self):
        start = 65500
        data = self.sample(start=start)
        for use_triggers in (False, True):
            job = Calibration(self.cfg, start)
            for i in self.cfg.layers:
                clock = LocalClock(i, self.fail)
                job.feed(clock, read(heartbeat(start)))
                for w in sorted(data[i]):
                    if use_triggers:
                        job.feed(clock, read(trigger(99, 7)))
                    job.feed(clock, read(packet(w, ((w % 150, 1),))))
                self.assertIsNone(job.feed(clock, read(heartbeat(job.stop))))
                job.feed(clock, read(heartbeat(job.stop+clock.lag)))
            self.assertEqual(job.result['offsets'], self.offsets)
            self.assertEqual(job.result['offsets_us'], {i: d*50 for i, d in self.offsets.items()})
            for layer, d in self.offsets.items():
                obs = SimpleNamespace(layer=layer, window=start+d, epoch=0)
                self.assertEqual(job.corrected_window(obs), start)
                obs.epoch = 1
                with self.assertRaises(ValueError):
                    job.corrected_window(obs)

    def test_clock_overflow_cannot_confirm_partial_data(self):
        job = Calibration(self.cfg)
        clock = LocalClock(0, lambda row: None, max_records=1)
        self.assertIsNone(job.feed(clock, read(packet(1))))
        result = job.feed(clock, read(packet(2)))
        self.assertEqual((result['status'], result['overflow_layer']), ('invalid_clock', 0))
        self.assertIsNone(result['offsets_us'])
        self.assertIs(job.feed(clock, read(heartbeat(job.stop+10))), result)

    def test_distinct_timing_and_deadline(self):
        now = [5.]
        job = Calibration(self.cfg, now=lambda: now[0])
        now[0] = 6.5
        for i in self.cfg.layers:
            job.feed(LocalClock(i, self.fail), read(heartbeat(job.stop+4)), received_at=6.)
        timing = job.result['timing']
        self.assertEqual(timing['anchor_wait_s'], 1.)
        self.assertEqual(timing['physical_ms'], 25)
        self.assertEqual(timing['elapsed_s'], 1.5)
        self.assertEqual(timing['compute_s'], 0.)
        self.assertEqual(job.result['intervals']['validation'], self.cfg.intervals(0)[1])

    def test_idle_timeout_and_clock_reset(self):
        now = [0.]
        job = Calibration(self.cfg, now=lambda: now[0])
        clock = LocalClock(0, lambda row: None)
        now[0] = 1.
        self.assertIsNone(job.feed(clock, read(heartbeat(20))))
        now[0] = self.cfg.timeout_s
        self.assertEqual(job.poll()['status'], 'timeout')
        self.assertEqual(job.result['intervals']['calibration'], (24, 524))
        self.assertIsNone(job.result['offsets_us'])
        self.assertIsNone(job.result['offsets'])
        with self.assertRaises(RuntimeError):
            job.corrected_window(None)
        job = Calibration(self.cfg)
        job.feed(clock, read(heartbeat(40)))
        clock.reset(offset=1)
        self.assertEqual(job.feed(clock, read(heartbeat(1)))['status'], 'invalid_clock')

    def test_no_empty_peak(self):
        times = [0.]
        job = Calibration(self.cfg, now=lambda: times[0])
        for i in self.cfg.layers:
            clock = LocalClock(i, self.fail)
            job.feed(clock, read(heartbeat(job.stop+4)))
        self.assertEqual(job.result['status'], 'ambiguous')
        self.assertIsNone(job.result['phases']['calibration']['pairs']['2-0']['lag'])
        self.assertIsNone(job.result['offsets'])

    def test_expiry_inside_correlation(self):
        with self.assertRaises(TimeoutError):
            estimate(self.sample(), self.cfg, expired=lambda: True)

    def test_config(self):
        for kwargs in (dict(layers=(0, 1, 2, 2)), dict(reference=5), dict(radius=0),
                       dict(timeout_s=0), dict(window_ps=0)):
            with self.assertRaises(ValueError):
                replace(self.cfg, **kwargs)

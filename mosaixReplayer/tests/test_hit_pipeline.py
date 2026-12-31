import random
import time
import unittest

from mosaixReplayer.hit_pipeline import HitPipeline
from mosaixReplayer.mxcr_export import header, wrapped_record
from mosaixReplayer.tests.test_mxcr_tf import PROFILE, heartbeat, packet, trigger


class PipelineTests(unittest.TestCase):
    layers = (0, 1, 2, 4)

    def setUp(self):
        self.sent = []
        self.rows = [dict(layer=i, active_gta=[0], zero_suppression=i != 2,
                          gta_to_logical_tile=list(reversed(range(12)))) for i in self.layers]

    def make(self, **buffer):
        return HitPipeline(self.rows, 50_000_000, lambda row: None,
                           dict(width=600, calibration=dict(radius=12, calibration_ms=25),
                                buffer=buffer))

    def publish(self, doc, wire, now):
        self.sent.append((doc['frame'], wire))

    def prefix(self, i):
        return header(dict(tiles=['UTA[0,0,0]'], acquisition=dict(
            clock_hz=40000000, sync_interval_cycles=2000, zero_suppression=i != 2)))

    def test_fragmented_mixed_input(self):
        pipeline = self.make()
        rng = random.Random(812)
        times = sorted(t for a, b in pipeline.cfg.intervals(0) for t in rng.sample(range(a, b), 90))
        for i in self.layers:
            raw = self.prefix(i) + trigger(71, 0) + packet(1, ())
            raw += wrapped_record(4, 0, 1, 1, [0x9c00, 0xf001], PROFILE, tag_offset=0)
            raw += b''.join(packet(t, ((t % 150, 1),)) for t in times) + heartbeat(1500)
            for start in range(0, len(raw), 71):
                pipeline.feed(time.monotonic_ns(), i, raw[start:start+71], self.publish)
            if i != 4:
                self.assertFalse(self.sent)
            pipeline.feed(time.monotonic_ns(), i, b'', self.publish)
        pipeline.finish(time.monotonic_ns(), self.publish)
        self.assertEqual(len(self.sent), 125)
        first, empty = self.sent[0]
        self.assertEqual(empty, dict(timeframe_id=0, hits=[], active_layer_mask=23))
        self.assertEqual(len(first['records']), 8)
        self.assertEqual(len(first['coverage'][2]['missing']), 11)
        self.assertEqual(len(first['coverage'][0]['suppressed_or_unknown']), 11)
        self.assertEqual(sorted((layer, wire['timeframe_id']*12+w, tile, x, y)
                                for _, wire in self.sent for layer, tile, x, y, w in wire['hits']),
                         [(i, t, 11, t % 150, 1) for i in self.layers for t in times])

    def test_hit_sync_varies_layer_count_and_mask(self):
        for active in (tuple(range(5)), tuple(range(6)), tuple(range(7)), (0, 1, 2, 3, 4, 6)):
            with self.subTest(active=active):
                self.check_active_layers(active)

    def check_active_layers(self, active):
        self.layers = active
        self.setUp()
        pipeline = self.make()
        rng = random.Random(812)
        times = sorted(t for a, b in pipeline.cfg.intervals(0) for t in rng.sample(range(a, b), 90))
        for i in self.layers:
            raw = self.prefix(i) + b''.join(packet(t, ((t % 150, 1),)) for t in times) + heartbeat(1500)
            pipeline.feed(time.monotonic_ns(), i, raw, self.publish)
            pipeline.feed(time.monotonic_ns(), i, b'', self.publish)
        pipeline.finish(time.monotonic_ns(), self.publish)
        self.assertTrue(self.sent)
        mask = sum(1 << i for i in active)
        self.assertTrue(all(wire.get('active_layer_mask', 63) == mask for _, wire in self.sent))
        self.assertEqual(sorted((layer, wire['timeframe_id']*12+w)
                                for _, wire in self.sent for layer, _, _, _, w in wire['hits']),
                         [(i, t) for i in self.layers for t in times])

    def test_reversed_socket_arrival_preserves_wire_and_audit_indices(self):
        pipeline = self.make()
        rng = random.Random(812)
        times = sorted(t for a, b in pipeline.cfg.intervals(0) for t in rng.sample(range(a, b), 90))
        for i in reversed(self.layers):
            raw = self.prefix(i) + b''.join(packet(t, ((t % 150, 1),)) for t in times)
            pipeline.feed(time.monotonic_ns(), i, raw + heartbeat(1500), self.publish)
            pipeline.feed(time.monotonic_ns(), i, b'', self.publish)
        pipeline.finish(time.monotonic_ns(), self.publish)
        self.assertEqual(sum(len(w['hits']) for _, w in self.sent), len(times)*4)
        for doc, wire in self.sent:
            hits = wire['hits']
            self.assertEqual(hits, sorted(hits, key=lambda h: (h[0], h[4])))
            for j, row in enumerate(doc['records']):
                self.assertEqual((row['first_hit'], row['layer']), (j, hits[j][0]))

    def test_reject_configuration_mismatch(self):
        for key, value in [('zero_suppression', False), ('active_gta', [1])]:
            old = self.rows[0][key]
            self.rows[0][key] = value
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                self.make().feed(0, 0, self.prefix(0)+heartbeat(4), self.publish)
            self.rows[0][key] = old
        self.assertFalse(self.sent)

    def test_overflow_and_no_beam_publish_nothing(self):
        with self.assertRaisesRegex(ValueError, 'buffer_limit'):
            self.make(max_records=1).feed(0, 0, self.prefix(0)+packet(1)+packet(2), self.publish)
        pipeline = self.make()
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            for i in self.layers:
                pipeline.feed(0, i, self.prefix(i)+heartbeat(1500), self.publish)
        self.assertFalse(self.sent)

import io
import unittest

from mosaixReplayer.mxcr import DATA_HEADER, iter_records
from mosaixReplayer.mxcr_local_time import LocalClock, unwrap_candidates
from mosaixReplayer.tests.test_mxcr_tf import heartbeat, packet, trigger


def status(w, tile=0):
    return (DATA_HEADER.pack(4, 2, w & 65535, 16*tile, tile, 0, 0, 0)
            + bytes([(w >> 8) & 255, 0x9c, w & 255, 0xf0]))


def run(clock, *raw):
    return [item for r in iter_records(io.BytesIO(b''.join(raw))) for item in clock.feed(r)]


class LocalTimeTests(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.clock = LocalClock(4, self.log.append)

    def test_independent_epochs_and_trigger_invariance(self):
        a = [heartbeat(65000), status(65520), packet(65535), packet(65536), heartbeat(66000)]
        b = [a[0], trigger(97, 2), *a[1:3], trigger(2, 2000000), *a[3:]]
        for raw in (a, b):
            clock = LocalClock(4, self.log.append)
            rows = run(clock, *raw)
            self.assertEqual([(r.layer, r.window) for r in rows],
                             [(4, 65520), (4, 65535), (4, 65536)])
            self.assertEqual(clock.stats['wrap8_kind1'], 1)
            self.assertEqual(clock.stats['wrap16_kind1'], 1)
        other = run(LocalClock(0, self.log.append), packet(0), heartbeat(2))
        self.assertEqual(other[0].window, 0)
        self.assertEqual(self.log, [])

    def test_suppression_and_long_unique_gap(self):
        rows = run(self.clock, status(0), packet(6), status(240), heartbeat(20002),
                   heartbeat(40002), status(49920), packet(50000), status(50160), heartbeat(60002))
        self.assertEqual([r.window for r in rows if r.record.kind == 1], [6, 50000])
        self.assertEqual(self.clock.stats['unique_low8'], 2)
        self.assertEqual(self.clock.stats['unresolved'], 0)
        self.assertEqual(self.clock.stats['wrap8_kind1'], 195)

    def test_upper_byte_alias_and_invalid_chip_byte(self):
        bad = bytearray(packet(7, ()))
        bad[DATA_HEADER.size] ^= 1
        rows = run(self.clock, status(0), bad, packet(255), packet(256),
                   status(270), heartbeat(500))
        self.assertEqual([r.window for r in rows if r.record.kind == 1], [255, 256])
        self.assertEqual(self.clock.stats['wrap8_kind1'], 1)
        self.assertEqual(self.clock.stats['wrapper_required'], 1)
        self.assertEqual(self.clock.stats['invalid_data'], 1)

    def test_status_rejects_wrong_upper_byte_per_tile(self):
        rows = run(self.clock, status(0), packet(266), packet(266, tile=1),
                   status(240), heartbeat(500))
        self.assertEqual([r.record.tile_raw for r in rows if r.record.kind == 1], [1])
        self.assertEqual(self.clock.stats['outside_bounds'], 1)

    def test_out_of_order_across_wrap_and_counter_regression(self):
        rows = run(self.clock, heartbeat(65520), packet(65536), packet(65534),
                   packet(65521), packet(65537), heartbeat(65540))
        self.assertEqual([(r.window, r.late) for r in rows],
                         [(65536, False), (65534, True), (65537, False)])
        self.assertEqual(self.clock.stats['late_data'], 1)
        self.assertEqual(self.clock.stats['counter_regression'], 1)
        self.assertEqual(self.clock.stats['wrap16_kind1'], 0)
        self.assertEqual(run(self.clock, packet(65538), heartbeat(65550))[0].late, True)

    def test_status_regression_does_not_move_frontier(self):
        rows = run(self.clock, status(200), status(199), status(200), status(440), heartbeat(450))
        self.assertEqual([r.window for r in rows], [200, 440])
        self.assertEqual(self.clock.stats['counter_regression'], 1)
        self.assertEqual(self.clock.stats['duplicate_status'], 1)

    def test_unknown_epoch_and_eof(self):
        self.assertEqual(unwrap_candidates(0, 0, 65536), (0, 2))
        self.assertEqual(run(self.clock, packet(1), status(2), heartbeat(70000)), [])
        self.assertEqual(self.clock.stats['ambiguous_window'], 2)
        self.assertEqual(run(self.clock, packet(70005), trigger(1, 70010)), [])
        self.clock.finish()
        self.assertEqual(self.clock.stats['unresolved'], 3)
        self.assertEqual(self.log[-1]['reason'], 'unbracketed_tail')

    def test_reset_requires_confirmation(self):
        self.assertEqual(run(self.clock, heartbeat(300), packet(301), heartbeat(0),
                             packet(1), heartbeat(10)), [])
        self.assertTrue(self.clock.blocked)
        self.assertEqual(self.clock.stats['unresolved'], 2)
        self.clock.reset(offset=999)
        item, = run(self.clock, packet(1), heartbeat(2))
        self.assertEqual((item.epoch, item.window), (1, 1))
        self.assertEqual(self.clock.stats['confirmed_reset'], 1)

    def test_buffer_caps_fail_closed(self):
        for options in (dict(max_records=1), dict(max_bytes=40)):
            clock = LocalClock(1, self.log.append, **options)
            with self.assertRaises(BufferError):
                run(clock, packet(1), packet(2))
            self.assertEqual(clock.stats['unresolved'], 2)
            self.assertEqual(clock.pending_bytes, 0)
            self.assertTrue(clock.blocked)

    def test_two_turns_without_empty_data(self):
        wanted = [0, 255, 256, 65535, 65536, 117459, 131071, 131072]
        raw = []
        for base in range(0, 140000, 20000):
            raw.extend(packet(w) for w in wanted if base <= w < base + 20000)
            raw.append(heartbeat(base + 20000))
        rows = run(self.clock, *raw)
        self.assertEqual([r.window for r in rows], wanted)
        self.assertEqual(self.clock.stats['wrap16_kind1'], 2)
        self.assertEqual(self.clock.stats['wrap8_kind1'], 512)
        self.assertEqual(self.clock.stats['unresolved'], 0)

    def test_no_heartbeat_does_not_manufacture_an_epoch(self):
        self.assertEqual(run(self.clock, status(0), packet(1), status(240), trigger(1, 500)), [])
        self.clock.finish()
        self.assertEqual(self.clock.stats['unresolved'], 3)
        self.assertEqual(self.log[-1]['count'], 3)

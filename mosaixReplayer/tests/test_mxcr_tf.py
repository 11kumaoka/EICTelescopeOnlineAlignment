import io
import unittest

from mosaixReplayer.mxcr import (DATA_HEADER, HEARTBEAT_HEADER, TRIGGER_HEADER, FormatError,
                                  MixedStreamDecoder, iter_records)
from mosaixReplayer.mxcr_export import data_record, header
from mosaixReplayer.mxtf import project
from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy, WindowResolver
from mosaixReplayer.subtf_windows import record as window_record

NS_MS = 1_000_000
PROFILE = dict(info_high=1, field=0, sequence_modulus=256, flags=0)
HEADER = header({'acquisition': {'clock_hz': 40_000_000, 'sync_interval_cycles': 2000}})


def trigger(trigger_id, window, sub_tick=0):
    return TRIGGER_HEADER.pack(2, window & 65535, trigger_id, window + 1, sub_tick)


def heartbeat(window):
    return HEARTBEAT_HEADER.pack(3, 0, 0, window + 1)


def packet(window, pixels=((38, 5),), tile=0):
    return data_record(tile, window, 0, pixels, PROFILE, tag_offset=0)


def read(raw):
    return next(iter_records(io.BytesIO(raw)))


class DirectBuilderTests(unittest.TestCase):
    def setUp(self):
        self.audit = []
        self.policy = Policy(wait_ms=4, progress_windows=2, timeout_ms=30, counter_lag_windows=64)
        self.builder = self.new_builder(self.audit)

    def new_builder(self, audit):
        builder = DirectTFBuilder(self.policy, [list(range(12)) for _ in range(6)], audit.append)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        for layer in range(6):
            builder.header(layer, decoder.header)
        return builder

    def observer(self, builder, layer, data, ms=0):
        builder.observe(layer, read(data), ms * NS_MS)

    def pair(self, builder, trigger_id, windows, ms=0, tick=0):
        for layer, window in enumerate(windows):
            self.observer(builder, layer, trigger(trigger_id, window, tick), ms)

    def test_prefix_is_bounded_and_layer_local(self):
        self.policy = Policy(max_buffered=3)
        b = self.new_builder(self.audit)
        for _ in range(20):
            self.observer(b, 0, packet(3))
        self.observer(b, 0, heartbeat(4))
        self.observer(b, 0, trigger(1, 3))  # Rejected anchor must not open the layer.
        self.observer(b, 0, packet(4))
        status = DATA_HEADER.pack(4, 2, 4, 0, 0, 0, 0, 0) + b'\0\0\4\0'
        self.observer(b, 0, status)
        self.observer(b, 0, trigger(1, 5))
        self.observer(b, 0, packet(5))
        self.observer(b, 0, trigger(2, 6))
        self.assertEqual(b.buffered_packets, 1)
        for i in range(1, 6):
            self.observer(b, i, packet(4))
            self.observer(b, i, trigger(1, 5))
            self.observer(b, i, trigger(2, 6))
        (parent, _), = b.ready(0, eos=True)
        window, = parent['frame']['layers']['layer0']['windows']
        self.assertEqual((window['data_packets'], len(window['hits'])), (1, 1))
        self.assertEqual([r['count'] for r in self.audit if r['kind'] == 'pre_trigger_data'],
                         [21, 1, 1, 1, 1, 1])
        self.assertEqual(b.stats['resolved_readout_status'], 1)
        self.assertEqual([r['raw'] for r in self.audit if 'raw' in r],
                         [heartbeat(4).hex(), status.hex()])

    def test_start_window_precedes_trigger_and_missing_first_id(self):
        b = self.builder
        self.observer(b, 0, trigger(1, 3))
        self.observer(b, 0, packet(3))
        self.observer(b, 1, packet(5))
        self.observer(b, 1, heartbeat(5))
        self.pair(b, 2, [5] * 6)
        self.pair(b, 3, [6] * 6)
        (parent, _), = b.ready(0, eos=True)
        self.assertEqual(parent['frame']['trigger_ids'], [2, 3])
        self.assertIn('start_window_before_trigger', parent['frame']['layers']['layer1']['issues'])
        self.assertEqual(b.stats['pre_sync_window'], 1)
        self.assertEqual(b.stats['trigger_id_missing'], 1)

    def test_prefix_without_trigger_and_ambiguous_epoch(self):
        b = self.builder
        self.observer(b, 1, packet(4))
        self.observer(b, 0, packet(1))
        self.observer(b, 0, trigger(1, 65540))
        b.finish_inputs()
        self.assertEqual(b.stats['prefix_window_unresolved'], 1)
        self.assertIn(dict(kind='pre_trigger_data', layer=1, count=1,
                           trigger_id=None, window=None), self.audit)

    def test_sparse_inputs_keep_physical_plane_numbers(self):
        active = [0, 1, 2, 4]
        b = DirectTFBuilder(self.policy, [range(12)] * 4, self.audit.append, active_layers=active)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        for i in active:
            b.header(i, decoder.header)
            self.observer(b, i, trigger(1, 100 + i))
            if i == 4:
                self.observer(b, i, packet(105))
            self.observer(b, i, trigger(2, 102 + i))
        (parent, _), = b.ready(0, eos=True)
        self.assertEqual(list(parent['frame']['layers']), ['layer0', 'layer1', 'layer2', 'layer4'])
        self.assertEqual(project(parent, 50_000_000)['hits'], [[4, 0, 38, 5, 1]])
        self.assertEqual(project(parent, 50_000_000)['active_layer_mask'], 0x17)
        del parent['frame']['active_layers']
        with self.assertRaises(ValueError):
            project(parent, 50_000_000)
        for ids in [[], [1, 1], [0, 7], [1, 0], [True]]:
            with self.assertRaises(ValueError):
                DirectTFBuilder(self.policy, [range(12)] * len(ids), self.audit.append, active_layers=ids)

    def test_periodic_active_layers_preserve_logical_ids(self):
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        # The last case has six streams but is not the historical 0x3f assignment.
        for active in [list(range(n)) for n in range(4, 8)] + [[0, 1, 2, 3, 4, 6]]:
            with self.subTest(active=active):
                b = DirectTFBuilder(self.policy, [range(12)] * len(active), self.audit.append,
                                    active_layers=active)
                for i in active:
                    b.header(i, decoder.header)
                    self.observer(b, i, trigger(1, 100 + i))
                    self.observer(b, i, packet(101 + i))
                    self.observer(b, i, trigger(2, 102 + i))
                (parent, _), = b.ready(0, eos=True)
                wire = project(parent, 50_000_000)
                self.assertEqual(wire.get('active_layer_mask', 63), sum(1 << i for i in active))
                self.assertEqual('active_layer_mask' in wire, active != list(range(6)))
                self.assertEqual([h[0] for h in wire['hits']], active)

    def test_fragmented_decode_and_offsets(self):
        records = [trigger(1, 65535, 32), packet(65535), trigger(2, 65536),
                   heartbeat(65539), packet(65536)]
        decoder = MixedStreamDecoder()
        result = [r for byte in HEADER + b''.join(records) for r in decoder.feed(bytes([byte]))]
        decoder.finish()
        self.assertEqual([r.raw for r in result], records)
        self.assertEqual([r.offset for r in result],
                         [len(HEADER) + sum(map(len, records[:i])) for i in range(len(records))])
        with self.assertRaisesRegex(FormatError, 'unknown_record_kind'):
            list(decoder.feed(b'\x05\x00'))
        broken = MixedStreamDecoder()
        list(broken.feed(HEADER + records[0][:-1]))
        with self.assertRaisesRegex(FormatError, 'truncated_mxcr_stream'):
            broken.finish()

    def test_data_fields_match_file_decoder_for_every_split(self):
        raw = (packet(65535, pixels=(), tile=11) + trigger(4, 65536)
               + packet(65536, pixels=((38, 5), (39, 6)), tile=5)
               + heartbeat(65540) + packet(65537))
        expected = list(iter_records(io.BytesIO(raw)))
        for split in range(len(raw) + 1):
            decoder = MixedStreamDecoder()
            got = list(decoder.feed(HEADER + raw[:split])) + list(decoder.feed(raw[split:]))
            decoder.finish()
            # The stream includes the file header, unlike the reference above.
            self.assertEqual([r.offset for r in got], [len(HEADER) + r.offset for r in expected])
            self.assertEqual([r.raw for r in got], [r.raw for r in expected])
            for r, ref in zip(got, expected):
                self.assertEqual(vars(r), dict(vars(ref), offset=len(HEADER) + ref.offset))

    def test_empty_tile_coverage_and_malformed_packets(self):
        b = self.builder
        self.pair(b, 1, [65535] * 6)
        self.observer(b, 0, packet(65535, pixels=(), tile=11))
        self.observer(b, 0, packet(65535, tile=5))
        self.pair(b, 2, [65536] * 6)
        (parent, _), = b.ready(0, eos=True)
        window, = parent['frame']['layers']['layer0']['windows']
        self.assertEqual(window['observed_tiles'], [5, 11])
        self.assertEqual(window['explicit_empty_tiles'], [11])
        self.assertEqual(window['data_packets'], 2)
        self.assertEqual(b.stats['unconfigured_tile'], 0)  # Header omits tiles.
        for tag, tile, word in ((1, 0, 0xe000), (192, 12, 0xe000), (0, 0, 0xe001), (0, 0, 0xa000)):
            raw = DATA_HEADER.pack(1, 1, 0, tag, tile, 0, 0, 0) + word.to_bytes(2, 'little')
            with self.assertRaises(FormatError):
                b._packet(0, read(raw), 65536, 65536)

    def test_unconfigured_tile_follows_resolved_window_and_retains_hits(self):
        # The configured GTA 0 maps to logical tile 1, not 0.
        mapping = [1, 0, *range(2, 12)]
        b = DirectTFBuilder(self.policy, [mapping] * 6, self.audit.append)
        decoder = MixedStreamDecoder()
        timing = dict(clock_hz=40_000_000, sync_interval_cycles=2000)
        list(decoder.feed(header(dict(tiles=['UTA[0,0,0]'], acquisition=timing))))
        for layer in range(6):
            b.header(layer, decoder.header)
        self.pair(b, 1, [65534] * 6)
        self.observer(b, 0, packet(65534, tile=0))
        self.pair(b, 2, [65536] * 6)
        self.observer(b, 0, packet(65536, tile=1))
        self.pair(b, 3, [65538] * 6)
        self.observer(b, 0, packet(65537, tile=1))  # Arrives late but still belongs to TF 2.
        self.observer(b, 1, packet(65538, pixels=(), tile=1))
        self.pair(b, 4, [65540] * 6)
        for layer in range(6):
            self.observer(b, layer, heartbeat(65542))
        docs = [doc for doc, _ in b.ready(5 * NS_MS)]
        self.assertEqual([project(doc, 50_000_000)['hits'] for doc in docs],
                         [[[0, 1, 38, 5, 0]], [[0, 0, 38, 5, 0], [0, 0, 38, 5, 1]], []])
        issues = [[row['quality']['issues'] for row in window_record(doc, range(6), 0, 'test')['layers'][:2]]
                  for doc in docs]
        self.assertEqual(issues, [[[], []], [['unconfigured_tile'], []], [[], ['unconfigured_tile']]])
        self.assertEqual(b.stats['unconfigured_tile'], 3)
        entries = [r for r in self.audit if r['kind'] == 'unconfigured_tile']
        self.assertEqual([(r['layer'], r['gta'], r['logical_tile'], r['window']) for r in entries],
                         [(0, 1, 0, 65536), (0, 1, 0, 65537), (1, 1, 0, 65538)])
        # A packet received after publication belongs to the audit only.
        self.observer(b, 0, packet(65535, tile=1), ms=6)
        self.pair(b, 5, [65544] * 6, ms=7)
        (next_doc, _), = b.ready(7 * NS_MS, eos=True)
        self.assertEqual(b.stats['unconfigured_tile'], 4)
        self.assertEqual(b.stats['post_publication_data'], 1)
        for doc in (docs[0], next_doc):
            self.assertEqual(doc['frame']['layers']['layer0']['issues'], [])

    def test_ambiguous_wrap_is_audited(self):
        audit = []
        resolver = WindowResolver(self.policy, lambda reason, **row: audit.append((reason, row)))
        resolver.push(read(heartbeat(1)))
        resolver.push(read(packet(2)))
        self.assertEqual(resolver.push(read(heartbeat(2 * 65536 + 4))), [])
        self.assertEqual((audit[0][0], audit[0][1]['candidates']), ('window_unresolved', 3))
        resolver.push(read(heartbeat(7)))
        self.assertEqual(audit[-1][0], 'anchor_regression')

    def test_unresolved_window_stays_with_its_receipt_interval(self):
        # Keep TF 1 waiting for progress while TF 2 encounters an unresolved
        # Window16 on a faster layer. With reversal filtering TF 2 is skipped.
        for skip in (False, True):
            with self.subTest(skip=skip):
                audit = []
                b = self.new_builder(audit)
                b.skip_reversed_stf = skip
                self.pair(b, 1, [2000] * 6)
                self.pair(b, 2, [2012] * 6)
                self.observer(b, 3, packet(2014))
                self.observer(b, 3, packet(991))
                self.observer(b, 3, packet(992))
                self.observer(b, 3, trigger(3, 2024))
                self.observer(b, 3, trigger(4, 2036))
                for i in (0, 1, 2, 4, 5):
                    self.observer(b, i, trigger(3, 2024))
                    self.observer(b, i, trigger(4, 2036))
                frames = [doc['frame'] for doc, _ in b.ready(0, eos=True)]
                self.assertEqual([f['trigger_ids'][0] for f in frames], [1, 3] if skip else [1, 2, 3])
                self.assertEqual([f['layers']['layer3']['issues'] for f in frames],
                                 [[], []] if skip else [[], ['window_unresolved'], []])
                unresolved = [r for r in audit if r['kind'] == 'window_unresolved']
                self.assertEqual([r['receipt_trigger_id'] for r in unresolved], [2] if skip else [2, 2])

    def test_duplicate_issue_follows_resolved_window_even_when_late(self):
        b = self.builder
        self.pair(b, 1, [100] * 6)
        self.pair(b, 2, [112] * 6)
        self.observer(b, 0, packet(113))
        self.pair(b, 3, [124] * 6)
        self.observer(b, 0, packet(113))
        self.pair(b, 4, [136] * 6)
        self.observer(b, 0, packet(137))
        b.finish_inputs()
        frames = [doc['frame'] for doc, _ in b.ready(0, eos=True)]
        self.assertEqual([f['layers']['layer0']['issues'] for f in frames],
                         [[], ['duplicate_data'], []])
        self.assertEqual(b.stats['unbracketed_tail'], 1)

    def test_late_before_and_after_publication_and_tick_invariance(self):
        def run(tick):
            audit = []
            b = self.new_builder(audit)
            initial = [65535 + layer for layer in range(6)]
            self.pair(b, 1, initial, tick=tick)
            self.pair(b, 2, [value + 2 for value in initial], ms=1, tick=tick)
            self.assertEqual(list(b.ready(NS_MS)), [])
            self.observer(b, 0, packet(65536), ms=2)
            self.observer(b, 0, packet(65536), ms=2)
            for i, value in enumerate(initial):
                self.observer(b, i, heartbeat(value + 4), ms=3)
            self.assertEqual(list(b.ready(4 * NS_MS)), [])
            (doc, _), = b.ready(5 * NS_MS)
            layer = doc['frame']['layers']['layer0']
            self.assertEqual((layer['window_begin'], layer['window_end']), (65535, 65537))
            (window,) = layer['windows']
            self.assertEqual((window['absolute_window'], window['relative_window'],
                              window['nominal_start_seconds']), (65536, 1, [2000, 40_000_000]))
            self.assertEqual(len(window['late_hits']), 1)
            self.observer(b, 0, packet(65536, ((0, 5),)), ms=6)
            self.observer(b, 0, heartbeat(65542), ms=7)
            self.assertEqual(audit[-1]['kind'], 'post_publication_data')
            self.assertEqual(len(window['late_hits']), 1)
            return doc, audit

        self.assertEqual(run(0), run(0xffffffff))

    def test_repeated_boundary_missing_id_timeout_and_tail(self):
        b = self.builder
        self.observer(b, 0, packet(4))
        self.pair(b, 1, [5] * 6)
        self.pair(b, 2, [5] * 6)
        self.pair(b, 3, [5, 6, 6, 6, 6, 6])
        (doc, _), = b.ready(30 * NS_MS)
        self.assertEqual(doc['frame']['trigger_ids'], [2, 3])
        self.assertEqual(doc['frame']['publication']['reason'], 'timeout')
        self.assertEqual(doc['frame']['occupancy'], 'unknown')
        self.assertIn('unchanged_boundary', doc['frame']['layers']['layer0']['issues'])
        self.pair(b, 5, [9] * 6)
        for i in range(1, 6):
            self.observer(b, i, trigger(6, 10))
        self.pair(b, 7, [11] * 6)
        self.pair(b, 8, [12] * 6)
        b.finish_inputs()
        (doc, _), = b.ready(31 * NS_MS, eos=True)
        self.assertEqual(doc['frame']['trigger_ids'], [7, 8])
        self.assertEqual(doc['frame']['publication']['reason'], 'eos')
        b.finish()
        self.assertTrue({'trigger_id_gap', 'trigger_id_missing', 'pre_trigger_data',
                         'unclosed_final_tf'} <= {row['kind'] for row in self.audit})

    def test_zero_occupancy_only_with_explicit_coverage(self):
        b = self.builder
        self.pair(b, 1, [0] * 6)
        for layer in range(6):
            for tile in range(12):
                self.observer(b, layer, packet(0, (), tile))
        self.pair(b, 2, [1] * 6)
        for layer in range(6):
            self.observer(b, layer, heartbeat(3))
        (doc, _), = b.ready(5 * NS_MS)
        self.assertEqual(doc['frame']['occupancy'], 'empty')

    def test_reversed_stf_is_skipped_for_every_layer(self):
        b = DirectTFBuilder(self.policy, [range(12)] * 6, self.audit.append,
                            skip_reversed_stf=True)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        for i in range(6):
            b.header(i, decoder.header)
        self.pair(b, 1, [100] * 6)
        for i in range(6):
            self.observer(b, i, packet(100))
        self.pair(b, 2, [104] * 6)
        for i in range(6):
            self.observer(b, i, packet(106))
        self.observer(b, 3, packet(105))  # Same GTA, reversed WindowID.
        self.observer(b, 4, packet(105, tile=1))  # Independent GTA, not a reversal.
        self.pair(b, 3, [108] * 6)
        for i in range(6):
            self.observer(b, i, packet(109))
        self.pair(b, 4, [112] * 6)
        docs = [parent for parent, _ in b.ready(0, eos=True)]
        self.assertEqual([d['frame']['trigger_ids'] for d in docs], [[1, 2], [3, 4]])
        self.assertEqual([d['frame']['index'] for d in docs], [0, 1])
        self.assertEqual(b.count, 2)
        self.assertEqual(b.stats['skipped_reversed_stf'], 1)
        self.assertEqual(b.buffered_packets, 0)
        for d in docs:
            self.assertEqual([h[0] for h in project(d, 50_000_000)['hits']], list(range(6)))
        skipped, = [r for r in self.audit if r['kind'] == 'skipped_reversed_stf']
        self.assertEqual(skipped['trigger_ids'], [2, 3])
        self.assertEqual(skipped['reversed_layers'], [3])
        self.assertEqual(skipped['dropped_layers'], list(range(6)))
        self.assertEqual(skipped['dropped_hits'], {0: 1, 1: 1, 2: 1, 3: 1, 4: 2, 5: 1})

    def test_reversal_filter_normal_wrap_and_equal_ids(self):
        b = DirectTFBuilder(self.policy, [range(12)] * 6, self.audit.append,
                            skip_reversed_stf=True)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        for i in range(6):
            b.header(i, decoder.header)
        self.pair(b, 1, [65534] * 6)
        for i in range(6):
            self.observer(b, i, packet(65535))
            self.observer(b, i, packet(65535, ((40, 5),)))
            self.observer(b, i, packet(65536))
            self.observer(b, i, packet(65534, tile=1))
        self.pair(b, 2, [65538] * 6)
        (doc, _), = b.ready(0, eos=True)
        self.assertEqual(len(project(doc, 50_000_000)['hits']), 24)
        self.assertEqual(b.stats['skipped_reversed_stf'], 0)

    def test_reversal_filter_drops_cross_boundary_packet(self):
        b = DirectTFBuilder(self.policy, [range(12)] * 6, self.audit.append,
                            skip_reversed_stf=True)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))
        for i in range(6):
            b.header(i, decoder.header)
        self.pair(b, 1, [100] * 6)
        for i in range(6):
            self.observer(b, i, packet(103))
        self.pair(b, 2, [104] * 6)
        self.observer(b, 0, packet(102))  # Would otherwise leak into TF 1.
        self.pair(b, 3, [108] * 6)
        (doc, _), = b.ready(0, eos=True)
        self.assertEqual(doc['frame']['trigger_ids'], [1, 2])
        self.assertEqual(len(project(doc, 50_000_000)['hits']), 6)
        self.assertEqual(b.stats['skipped_reversed_stf'], 1)

    def test_reversed_readout_status_skips_all_active_layers_once(self):
        active = [0, 1, 2, 4, 5]
        b = DirectTFBuilder(self.policy, [range(12)] * len(active), self.audit.append,
                            active_layers=active, skip_reversed_stf=True)
        decoder = MixedStreamDecoder()
        list(decoder.feed(HEADER))

        def status(window):
            return DATA_HEADER.pack(4, 2, window, 0, 0, 0, 0, 0) + bytes((0, 0, window, 0))

        for i in active:
            b.header(i, decoder.header)
            self.observer(b, i, trigger(1, 100))
            self.observer(b, i, packet(101))
            if i in (2, 5):
                self.observer(b, i, status(102))
                self.observer(b, i, status(101))
            self.observer(b, i, trigger(2, 104))
            self.observer(b, i, packet(105))
            self.observer(b, i, trigger(3, 108))
        (doc, _), = b.ready(0, eos=True)
        self.assertEqual(doc['frame']['trigger_ids'], [2, 3])
        self.assertEqual([h[0] for h in project(doc, 50_000_000)['hits']], active)
        self.assertEqual(b.stats['skipped_reversed_stf'], 1)
        skipped, = [r for r in self.audit if r['kind'] == 'skipped_reversed_stf']
        self.assertEqual(skipped['reversed_layers'], [2, 5])
        self.assertEqual(skipped['dropped_layers'], active)

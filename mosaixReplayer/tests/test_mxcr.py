import io
import json
import struct
import unittest
import zlib

from mosaixReplayer.mxcr import (
    DATA_HEADER, FILE_HEADER, FormatError, HeartbeatRecord, ReadoutStatusRecord,
    Record, TriggerRecord, decode, decode_payload, gta_to_uta, iter_records,
    packet_checksum, read_header, records, uta_to_gta,
)
from mosaixReplayer.mxcr_audit import audit
from mosaixReplayer.mxcr_export import header as make_header

# Reconstructed from the handoff's fixed example. No measured bytes are tracked.
GOLDEN = bytes.fromhex(
    '01 00 04 00 08 00 01 00 51 00 00 00 05 00 00 00 '
    '01 00 00 00 3d 00 00 00 00 00 00 00 0c a0 08 ac 25 2a 75 b0')


class MeasuredProfileTests(unittest.TestCase):
    def test_fixed_record(self):
        record, = records(io.BytesIO(GOLDEN))
        self.assertEqual(record.raw, GOLDEN)
        self.assertEqual((record.info_raw, record.tag_raw, record.field_raw,
                          record.seq_raw, record.flags_raw), (0x10008, 0x51, 1, 61, 0))
        hit = decode(record)
        self.assertEqual((hit['gta'], hit['uta'], hit['window16'], hit['window8']),
                         (5, (1, 2, 0), 8, 8))
        self.assertEqual(hit['pixels'], [(0, 37, 168)])
        self.assertEqual((hit['checksum'], hit['checksum_status']), (0x75, 'not_checked'))
        multi = decode_payload((0xa00c, 0xac7d, 0x30a0, 0x30e0, 0xb001))
        self.assertEqual(multi['pixels'], [(0, 32, 194), (0, 32, 195)])
        self.assertEqual(decode_payload((0xe008,))['window8'], 8)

    def test_run540_packet_checksum(self):
        hit, = records(io.BytesIO(GOLDEN))
        self.assertEqual(decode(hit, verify_checksum=True)['checksum_status'], 'verified')
        self.assertEqual(packet_checksum((0xa00c, 0xac7d, 0x30a0, 0x30e0)), 0x01)
        for mask, error in ((1, 'Packet Checksum mismatch'), (0x100, 'TRU status zero')):
            mutated = bytearray(GOLDEN)
            index = len(mutated) - 2 + bool(mask >> 8)
            mutated[index] ^= mask & 255 or mask >> 8
            record, = records(io.BytesIO(mutated))
            with self.assertRaisesRegex(FormatError, error):
                decode(record, verify_checksum=True)

    def test_address_boundaries(self):
        for gta in range(12):
            self.assertEqual(uta_to_gta(*gta_to_uta(gta)), gta)
        for region, (lo, hi) in enumerate(((0, 38), (38, 76), (76, 116), (116, 156))):
            header = 0xac00 | (region << 8)
            packet = decode_payload((0xa000, header, 0, (443 << 6) | (hi - lo - 1), 0xb000))
            self.assertEqual(packet['pixels'], [(region, lo, 0), (region, hi - 1, 443)])
            for bad in (hi - lo, 444 << 6):
                with self.assertRaisesRegex(ValueError, 'bounds'):
                    decode_payload((0xa000, header, bad, 0xb000))
        with self.assertRaises(ValueError):
            gta_to_uta(12)

    def test_exact_json_and_extension(self):
        body = b'{ "a": 1 }'
        fixed = FILE_HEADER.pack(b'MXCRAW01', 2, 49+len(body), 1, len(body),
                                 zlib.crc32(body), 42, bytes(range(16)))
        header = read_header(io.BytesIO(fixed + body + b'x'))
        self.assertEqual(header.raw, fixed + body + b'x')
        self.assertEqual((header.json_bytes, header.extension), (body, b'x'))
        for data, reason in ((fixed[:47], 'truncated_file_header'),
                             (fixed + body[:-1], 'truncated_json'),
                             (fixed + body, 'truncated_header_extension'),
                             (fixed + b' ' * len(body) + b'x', 'json_crc32_mismatch')):
            with self.assertRaisesRegex(FormatError, reason):
                read_header(io.BytesIO(data))

    def test_structural_stop_and_wrapper_mismatch(self):
        for tail, reason in ((b'\x02', 'truncated_record_kind'),
                             (b'\x02\x00', 'unknown_record_kind'),
                             (GOLDEN[:25], 'truncated_data_header'),
                             (GOLDEN[:-1], 'truncated_data_payload')):
            scan = records(io.BytesIO(GOLDEN + tail))
            self.assertEqual(next(scan).raw, GOLDEN)
            with self.assertRaisesRegex(FormatError, reason) as error:
                next(scan)
            self.assertEqual(error.exception.offset, len(GOLDEN))
        data = bytearray(GOLDEN)
        data[4] = 9
        with self.assertRaisesRegex(FormatError, 'wrapper and payload'):
            decode(next(records(io.BytesIO(data))))


# Small reconstructed examples. The original measurements are used out of tree.
TRIGGER = bytes.fromhex('02 00 c8 da 01 00 00 00 c9 da 01 00 00 00 00 00 c4 02 00 00')
HEARTBEAT = bytes.fromhex('03 00 34 12 56 34 12 00 00 00 04 00 00 00 00 00')
STATUS = bytes.fromhex(
    '04 00 02 00 f0 00 01 00 50 00 00 00 05 00 00 00 '
    '02 00 00 00 40 00 00 00 11 00 00 00 00 9c f0 f0')
PLANE0_DATA = GOLDEN[:8] + b'\x50' + GOLDEN[9:]


class MixedRecordTests(unittest.TestCase):
    def test_configured_tiles_metadata(self):
        for tiles, expected in ((['UTA[1,1,0]', 'UTA[0,2,1]'], (4, 8)), ([], ())):
            self.assertEqual(read_header(io.BytesIO(make_header({'tiles': tiles}))).configured_tiles, expected)
        self.assertIsNone(read_header(io.BytesIO(make_header({}))).configured_tiles)
        for tiles in (None, 'UTA[0,0,0]', ['UTA[2,0,0]'], ['UTA[0,0,0]'] * 2):
            with self.subTest(tiles=tiles), self.assertRaises(FormatError):
                read_header(io.BytesIO(make_header({'tiles': tiles}))).configured_tiles

    def test_audit_records_anomalies_without_conflating_wrap_and_regression(self):
        metadata = {'tiles': ['UTA[1,2,0]'],
                    'acquisition': {'clock_hz': 40_000_000, 'sync_interval_cycles': 2000}}
        def data(window, tile=5, status=0):
            return (DATA_HEADER.pack(1, 1, window, tile * 16, tile, 0, 0, 0)
                    + struct.pack('<H', 0xe000 | status << 8 | (window & 255)))
        raw = (make_header(metadata) + data(65535) + data(0) + data(65535, status=2)
               + data(1, tile=0) + TRIGGER + HEARTBEAT + STATUS)
        log = io.StringIO()
        result = audit(io.BytesIO(raw), log, profile='plane0-20261217')
        issues = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(result['record_counts'], dict(data=4, trigger=1, heartbeat=1, readout_status=1))
        self.assertEqual(result['quality'], 'anomalies_detected')
        self.assertEqual(result['anomalies'], {'nonzero_tru_status': 1, 'unconfigured_tile': 1,
                                              'window_counter_regression_or_ambiguous_gap': 1})
        self.assertEqual([issue['type'] for issue in issues],
                         ['window_counter_regression_or_ambiguous_gap', 'nonzero_tru_status',
                          'unconfigured_tile'])
        self.assertTrue(all('offset' in issue for issue in issues))
        self.assertEqual(result['checksum_verified_hits'], 0)

    def test_audit_checksum_and_nonzero_hit_status(self):
        header = make_header({'tiles': ['UTA[1,2,0]']})
        bad_checksum = bytearray(PLANE0_DATA)
        bad_checksum[-2] ^= 1
        nonzero_status = bytearray(PLANE0_DATA)
        nonzero_status[-1] |= 1
        log = io.StringIO()
        result = audit(io.BytesIO(header + PLANE0_DATA + bad_checksum + nonzero_status),
                       log, profile='plane0-20261217')
        self.assertEqual(result['checksum_verified_hits'], 1)
        self.assertEqual(result['checksum_unchecked_nonzero_tru_hits'], 1)
        self.assertEqual(result['anomalies'], {'checksum_mismatch': 1, 'nonzero_tru_status': 1})

    def test_audit_records_trigger_and_heartbeat_counter_anomalies(self):
        header = make_header({'tiles': [], 'acquisition': {'sync_interval_cycles': 2000}})
        trigger = lambda ident, sync, tick: struct.pack('<HHIQI', 2, (sync - 1) & 65535,
                                                        ident, sync, tick)
        heartbeat = lambda counter, sync: struct.pack('<HHIQ', 3, 0, counter, sync)
        raw = (header + trigger(1, 100, 1) + trigger(3, 99, 2000)
               + heartbeat(5, 100) + heartbeat(4, 99))
        log = io.StringIO()
        result = audit(io.BytesIO(raw), log, profile='plane0-20261217')
        self.assertEqual(result['triggers']['missing_ids'], 1)
        self.assertEqual(result['anomalies'], {'trigger_id_gap': 1, 'trigger_sync_regression': 1,
                                              'trigger_tick_out_of_range': 1,
                                              'trigger_time_regression': 1,
                                              'heartbeat_counter_regression': 1,
                                              'heartbeat_sync_regression': 1})

    def test_header_timing_from_metadata(self):
        for cycles, window in ((1000, 25e-6), (2000, 50e-6)):
            metadata = {'acquisition': {'clock_hz': 40_000_000, 'sync_interval_cycles': cycles}}
            body = json.dumps(metadata).encode()
            fixed = FILE_HEADER.pack(b'MXCRAW01', 2, 48 + len(body), 0, len(body),
                                     zlib.crc32(body), 0, bytes(16))
            header = read_header(io.BytesIO(fixed + body))
            self.assertEqual(header.tick_seconds, 25e-9)
            self.assertEqual(header.window_seconds, window)
            self.assertEqual(header.raw, fixed + body)

    def test_mixed_stream_keeps_raw_fields_and_order(self):
        data = PLANE0_DATA + TRIGGER + HEARTBEAT + STATUS
        stream = io.BytesIO(data)
        trigger_offset = len(PLANE0_DATA)
        hit, trigger, heartbeat, status = iter_records(stream)
        self.assertEqual(stream.tell(), len(data))
        self.assertEqual(b''.join(record.raw for record in (hit, trigger, heartbeat, status)), data)
        self.assertEqual([type(record) for record in (hit, trigger, heartbeat, status)],
                         [Record, TriggerRecord, HeartbeatRecord, ReadoutStatusRecord])
        self.assertEqual([record.kind for record in (hit, trigger, heartbeat, status)], [1, 2, 3, 4])
        self.assertEqual((trigger.offset, trigger.trigger_id, trigger.window16, trigger.sync_index,
                          trigger.local_absolute_window, trigger.sub_window_tick),
                         (trigger_offset, 1, 56008, 121545, 121544, 708))
        self.assertEqual((heartbeat.field16_raw, heartbeat.counter32_raw, heartbeat.sync64_raw),
                         (0x1234, 0x123456, 0x40000))
        self.assertEqual((status.window16, status.words, status.flags_raw), (0xf0, (0x9c00, 0xf0f0), 0x11))
        self.assertEqual(decode(hit, profile='plane0-20261217', verify_checksum=True)['pixels'],
                         [(0, 37, 168)])

    def test_profiles_reject_each_others_tags_and_preserve_empty_packets(self):
        for packet, profile in ((GOLDEN, 'plane0-20261217'), (PLANE0_DATA, 'run540')):
            with self.assertRaisesRegex(FormatError, 'wrapper and payload disagree'):
                decode(next(iter_records(io.BytesIO(packet))), profile=profile)
        for profile, tag in (('run540', 0x51), ('plane0-20261217', 0x50)):
            raw = DATA_HEADER.pack(1, 1, 8, tag, 5, 0, 0, 0) + b'\x08\xe0'
            packet = decode(next(iter_records(io.BytesIO(raw))), profile=profile, verify_checksum=True)
            self.assertEqual((packet['kind'], packet['pixels']), ('empty', []))

    def test_wrap_repeated_trigger_window_and_late_data(self):
        before = struct.pack('<HHIQI', 2, 65535, 1, 65536, 1000)
        after = struct.pack('<HHIQI', 2, 0, 2, 65537, 3)
        same_window = struct.pack('<HHIQI', 2, 0, 3, 65537, 10)
        late = DATA_HEADER.pack(1, 1, 65535, 0x50, 5, 0, 0, 0) + b'\xff\xe0'
        a, b, data, c = iter_records(io.BytesIO(before + after + late + same_window))
        self.assertEqual([a.local_absolute_window, b.local_absolute_window, c.local_absolute_window],
                         [65535, 65536, 65536])
        self.assertEqual([a.window16, b.window16, data.window16, c.window16], [65535, 0, 65535, 0])
        self.assertEqual(decode(data, profile='plane0-20261217')['kind'], 'empty')

    def test_truncated_and_unknown_records_report_start_offset(self):
        for tail, reason, kind in (
                (b'\x02', 'truncated_record_kind', None),
                (b'\x05\x00' + TRIGGER, 'unknown_record_kind', 5),
                (PLANE0_DATA[:27], 'truncated_data_header', 1),
                (PLANE0_DATA[:-1], 'truncated_data_payload', 1),
                (TRIGGER[:-1], 'truncated_trigger_header', 2),
                (HEARTBEAT[:-1], 'truncated_heartbeat_header', 3),
                (STATUS[:27], 'truncated_readout_status_header', 4),
                (STATUS[:-1], 'truncated_readout_status_payload', 4)):
            with self.subTest(reason=reason):
                scan = iter_records(io.BytesIO(TRIGGER + tail))
                self.assertEqual(next(scan).raw, TRIGGER)
                with self.assertRaisesRegex(FormatError, reason) as error:
                    next(scan)
                self.assertEqual((error.exception.offset, error.exception.kind), (len(TRIGGER), kind))

    def test_trigger_and_status_window_mismatches_report_record_offset(self):
        for raw, byte, reason in ((TRIGGER, 2, 'trigger_window_mismatch'),
                                  (STATUS, 28, 'readout_status_window_mismatch')):
            corrupt = bytearray(raw)
            corrupt[byte] ^= 1
            scan = iter_records(io.BytesIO(HEARTBEAT + corrupt))
            next(scan)
            with self.assertRaisesRegex(FormatError, reason) as error:
                next(scan)
            self.assertEqual(error.exception.offset, len(HEARTBEAT))
        short_status = DATA_HEADER.pack(4, 1, 0, 0, 0, 0, 0, 0) + b'\x00\x00'
        with self.assertRaisesRegex(FormatError, 'readout_status_requires_two_window_words'):
            next(iter_records(io.BytesIO(short_status)))

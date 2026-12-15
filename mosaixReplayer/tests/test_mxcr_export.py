import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mosaixReplayer.mxcr import decode, decode_payload, records
from mosaixReplayer.mxcr_export import MOSAIX_OBSERVATION_SCHEMA, SYNC_SCHEMA, data_record, digest, export, header, hit_body
from mosaixReplayer.mxcr_filesink import scheduled_ranges
from mosaixReplayer.mxcr_sync import MXCRStreamDecoder, SyncDecoder, builder_rows
from simulation.timeframe_timing import TimingPlan


class MxcrExportTests(unittest.TestCase):
    profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)

    def test_empty_window_wrap(self):
        for window in (255, 256, 65535, 65536):
            raw = data_record(11, window, window, [], self.profile)
            record = next(records(io.BytesIO(raw)))
            packet = decode(record)
            self.assertEqual((packet['kind'], packet['gta']), ('empty', 11))
            self.assertEqual((packet['window8'], packet['window16'], record.seq_raw),
                             (window % 256, window % 65536, window % 256))
            self.assertEqual(len(raw), 30)

    def test_multi_region_hit_roundtrip(self):
        hits = [(155, 443), (75, 12), (76, 1), (37, 168), (38, 0)]
        body = hit_body(5, 8, hits)
        self.assertEqual(body, [0xa00c, 0xac08, 0x2a25, 0xad08, 0,
                                (12 << 6) | 37, 0xae08, 64, 0xaf08, (443 << 6) | 39])
        record, = records(io.BytesIO(data_record(5, 8, 0, hits, self.profile)))
        result = decode(record, verify_checksum=True)
        self.assertEqual((result['gta'], result['window16']), (5, 8))
        self.assertEqual(result['pixels'], [(0, 37, 168), (1, 38, 0), (1, 75, 12),
                                            (2, 76, 1), (3, 155, 443)])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            hit_body(5, 8, [(1, 1), (1, 1)])

    def test_incremental_packet_and_sync_join(self):
        config = json.loads(Path('simulation/config/mosaix_timeframe_timing_assumed.json').read_text())
        acquisition = TimingPlan(config, stop_ps=100_000_000).acquisition_config()
        sync = {'schema': SYNC_SCHEMA, 'acquisition': acquisition,
                'logical_tile_to_gta': {f'layer{i}': list(range(12)) for i in range(6)}}
        decoder = SyncDecoder(sync)
        pixel = dict(schema=MOSAIX_OBSERVATION_SCHEMA, source_id='layer0', kind='pixel_data',
                     sequence=0, clock_counter=20, local_sync_count=8, local_trigger_count=1,
                     signal=42, packet=0, pixel=0)
        raw = data_record(5, 8, 0, [(75, 12)], self.profile)
        decoder.packet('layer0', next(records(io.BytesIO(raw))))
        row = decoder.observation(pixel)
        self.assertEqual((row['tile'], row['pixel_x'], row['pixel_z']), (5, 75, 12))
        self.assertEqual(pixel['packet'], 0)
        decoder.finish()
        decoder = SyncDecoder(sync)
        decoder.packet('layer0', next(records(io.BytesIO(raw))))
        with self.assertRaisesRegex(ValueError, 'without synchronization'):
            decoder.finish()
        decoder = SyncDecoder(sync)
        with self.assertRaisesRegex(ValueError, 'missing or repeated'):
            decoder.observation(pixel)

    def test_fragmented_mxcr_stream(self):
        prefix = header({'source': {'chip_index': 0, 'chip_name': 'chip0'}})
        body = (data_record(5, 8, 0, [(75, 12)], self.profile)
                + data_record(6, 8, 1, [], self.profile))
        decoder = MXCRStreamDecoder(0, 'chip0')
        found = []
        data = prefix + body
        for offset in range(0, len(data), 7):
            found.extend(decoder.feed(data[offset:offset + 7]))
        decoder.finish()
        self.assertEqual(b''.join(record.raw for record in found), body)
        self.assertEqual([decode(record)['kind'] for record in found], ['hit', 'empty'])
        decoder = MXCRStreamDecoder(0, 'chip0')
        decoder.feed(data[:-1])
        with self.assertRaisesRegex(ValueError, 'truncated'):
            decoder.finish()
        decoder = MXCRStreamDecoder(1, 'chip1')
        with self.assertRaisesRegex(ValueError, 'source metadata mismatch'):
            decoder.feed(data)
        decoder = MXCRStreamDecoder(0, 'chip0')
        broken = bytearray(data)
        broken[len(prefix) + 1] = 2
        with self.assertRaisesRegex(ValueError, 'record kind'):
            decoder.feed(bytes(broken))

    def test_empty_export_schedule_is_readable_by_sender(self):
        repo = Path(__file__).resolve().parents[2]
        timing = repo / 'simulation/config/mosaix_timeframe_timing_assumed.json'
        profile = repo / 'mosaixReplayer/configs/mxcr_simulation.json'
        metadata = {
            'response': {
                'profile': MOSAIX_OBSERVATION_SCHEMA,
                'timing_configuration_sha256': digest(timing),
            },
            'geometry': {'sha256': 'test'},
            'run_duration_ps': 100_000_000,
        }
        with TemporaryDirectory() as temp, patch(
                'mosaixReplayer.mxcr_export.read_timeframes', return_value=(metadata, ())), patch(
                'mosaixReplayer.mxcr_export.read_columns', return_value=()):
            source = Path(temp) / 'input.root'
            source.touch()
            output = Path(temp) / 'export'
            export(source, timing, profile, output)
            sources = json.loads((output / 'manifest.json').read_text())['sources']
            self.assertEqual(len(sources), 6)
            for row in sources:
                row['index'] = output / row['index']
                ranges = list(scheduled_ranges(row, row['bytes']))
                self.assertEqual(len(ranges), row['records'] + 1)
                self.assertEqual(ranges[0][0], 0)
                self.assertGreater(ranges[-1][0], 0)
            self.assertEqual(list(builder_rows(output)), [])
            sidecar = output / 'sync-observations.jsonl'
            sidecar.write_text('{}\n')
            with self.assertRaisesRegex(ValueError, 'sidecar digest mismatch'):
                list(builder_rows(output))

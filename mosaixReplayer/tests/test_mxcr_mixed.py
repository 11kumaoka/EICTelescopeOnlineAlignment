import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from mosaixReplayer.mxcr import decode, iter_records
from mosaixReplayer.mxcr_export import header
from mosaixReplayer.mxcr_mixed import DECODER_PROFILE, layer_packets, read_mixed_profile, trigger_times
from simulation.timeframe_timing import TimingPlan

ROOT = Path(__file__).resolve().parents[2]
US = 1_000_000


class MixedExportTests(unittest.TestCase):
    def setUp(self):
        config = ROOT / 'simulation/config/mosaix_timeframe_timing_mixed_mxcr.json'
        self.timing = json.loads(config.read_text())
        self.plan = TimingPlan(self.timing, stop_ps=251 * US)
        self.profile = read_mixed_profile(ROOT / 'mosaixReplayer/configs/mxcr_mixed_simulation.json')
        self.profile['layers'][0]['initial_window'] = 65535
        self.profile['heartbeat_interval_ps'] = 100 * US
        self.profile['readout_status_interval_windows'] = 2
        self.profile['triggers'] = {'mode': 'explicit', 'times_ps': [10 * US, 20 * US, 50 * US, 60 * US]}
        self.times = trigger_times(self.plan, self.profile['triggers'])
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE hits (layer, window, start, end, tile, col, row, sequence)')

    def records(self, layer):
        events = list(layer_packets(self.db, layer, self.plan, self.profile, self.times))
        self.assertEqual([time for time, *_ in events], sorted(time for time, *_ in events))
        raw = io.BytesIO(b''.join(packet for _, _, packet, _ in events))
        decoded = list(iter_records(raw))
        self.assertEqual(len(decoded), len(events))
        return list(zip((time for time, *_ in events), decoded))

    def test_common_trigger_ids_with_independent_phase_and_wrap(self):
        triggers = [[r for _, r in self.records(layer) if r.kind == 2] for layer in range(6)]
        self.assertTrue(all([r.trigger_id for r in rows] == [1, 2, 3, 4] for rows in triggers))
        self.assertEqual([r.window16 for r in triggers[0]], [65535, 65535, 0, 0])
        self.assertEqual([r.sync_index for r in triggers[0]], [65536, 65536, 65537, 65537])
        self.assertEqual([r.sub_window_tick for r in triggers[0]], [400, 800, 0, 400])
        self.assertGreater(len({(rows[2].sync_index, rows[2].sub_window_tick) for rows in triggers}), 1)
        self.assertTrue(all(0 <= r.sub_window_tick < 2000 for rows in triggers for r in rows))

    def test_delayed_data_tile_order_and_flush(self):
        self.profile['data_delay_ps_by_gta'][0] = 300 * US
        self.db.executemany('INSERT INTO hits VALUES (0, 0, 0, ?, ?, ?, ?, ?)', (
            (50 * US, 0, 83, 27, '0'), (50 * US, 0, 84, 28, '1'), (50 * US, 1, 37, 10, '2')))
        records = self.records(0)
        data = [(when, r) for when, r in records if r.kind == 1]
        self.assertEqual([(when, r.tile_raw, r.window16) for when, r in data],
                         [(60 * US, 1, 65535), (350 * US, 0, 65535)])
        self.assertEqual([r.kind for when, r in records if when == 60 * US], [2, 1])
        self.assertEqual(decode(data[1][1], verify_checksum=True, profile=DECODER_PROFILE)['pixels'],
                         [(2, 83, 27), (2, 84, 28)])

    def test_empty_output_switch_preserves_trigger_status_and_heartbeat(self):
        sparse = self.records(0)
        self.profile['emit_empty'] = True
        dense = self.records(0)
        self.assertEqual([r.raw for _, r in sparse if r.kind in (2, 3)],
                         [r.raw for _, r in dense if r.kind in (2, 3)])
        self.assertFalse(any(r.kind == 1 for _, r in sparse))
        empties = [r for _, r in dense if r.kind == 1]
        self.assertEqual(len(empties), 60)
        self.assertTrue(all(decode(r, profile=DECODER_PROFILE)['kind'] == 'empty' for r in empties))
        for records in (sparse, dense):
            heartbeat = [(time, r.counter32_raw, r.sync64_raw) for time, r in records if r.kind == 3]
            self.assertEqual(heartbeat, [(100 * US, 4, 65538), (200 * US, 4, 65540)])
            for window in (65535, 1, 3):
                statuses = [r for _, r in records if r.kind == 4 and r.window16 == window]
                self.assertEqual({r.tile_raw for r in statuses}, set(range(12)))
                self.assertEqual(len(statuses), 12)
                self.assertTrue(all((r.words[0] >> 8, r.words[1] >> 8) == (156, 240) for r in statuses))

    def test_periodic_and_empty_explicit_trigger_modes(self):
        plan = TimingPlan(self.timing, stop_ps=1800 * US)
        self.assertEqual(trigger_times(plan, {'mode': 'periodic'}), (0, 600 * US, 1200 * US))
        self.times = trigger_times(self.plan, {'mode': 'explicit', 'times_ps': []})
        records = self.records(0)
        self.assertEqual([(r.kind, r.counter32_raw) for _, r in records if r.kind == 3], [(3, 0), (3, 0)])
        for values in ([20 * US, 10 * US], [self.plan.stop_ps], [True]):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, 'explicit trigger'):
                trigger_times(self.plan, {'mode': 'explicit', 'times_ps': values})

    def test_six_opaque_streams_without_sidecar(self):
        try:
            from validation.check_mxcr_streams import capture
        except ImportError:
            self.skipTest('pyzmq is required for the transport check')

        with TemporaryDirectory() as work:
            directory = Path(work)
            sources = []
            for layer in range(6):
                path = directory / f'input{layer}.mxcr'
                packets = layer_packets(self.db, layer, self.plan, self.profile, self.times)
                path.write_bytes(header({'source': {'chip_name': f'L{layer}'}})
                                 + b''.join(raw for _, _, raw, _ in packets))
                sources.append(dict(file=path, layer=layer))
            receipt = capture(sources, directory / 'received', chunk_size=101)
            self.assertEqual(receipt['verification'], 'byte-identical')
            for layer, source in enumerate(sources):
                self.assertEqual(source['file'].read_bytes(),
                                 (directory / 'received' / f'layer{layer}.mxcr').read_bytes())

import io
import json
from pathlib import Path
import sqlite3
import unittest

from mosaixReplayer.mxcr import decode, iter_records
from mosaixReplayer.mxcr_measured import export, read_profile, records, response_pixels, status_schedule
from simulation.timeframe_timing import TimingPlan


class ProfileTests(unittest.TestCase):
    def test_empirical_status_phase(self):
        specs = read_profile()['layers']
        self.assertEqual([s['layer'] for s in specs], [0, 1, 2, 4])
        for spec, expected in zip(specs, (6695, 6677, 6672, 6688)):
            schedule = status_schedule(spec, spec['first_trigger_window'] + 12000)
            self.assertEqual(sum(map(len, schedule.values())), expected)
            self.assertEqual(schedule[0], [(g, 0) for g in spec['gtas']])
        self.assertIn((1, 1921), status_schedule(specs[0], 2000)[12*1921])

    def test_small_stream(self):
        p = read_profile()
        s = p['layers'][1]
        s.update(first_trigger_window=2, frequent_orders=[(s['gtas'], 1)])
        p.update(heartbeat_first=1)
        raw = b''.join(records(p, s, 1, lambda i, w: {4: [(0, 0)], 7: [(155, 443)]} if w == 0 else {}))
        rows = list(iter_records(io.BytesIO(raw)))
        self.assertEqual([r.kind for r in rows[:11]], [4]*11)
        self.assertEqual([r.sync64_raw for r in rows if r.kind == 3], [2])
        self.assertEqual([(r.trigger_id, r.local_absolute_window) for r in rows if r.kind == 2],
                         [(1, 2), (2, 14)])
        data = [r for r in rows if r.kind == 1]
        self.assertEqual(len(data), 11*14)
        self.assertNotIn(4, {r.tile_raw for r in data})
        self.assertEqual([(r.tile_raw, r.window16, pixel) for r in data
                          for pixel in decode(r, profile='plane0-20261217', verify_checksum=True)['pixels']],
                         [(7, 2, (3, 155, 443))])

    def test_six_periodic(self):
        p = read_profile(Path(__file__).resolve().parents[1] / 'configs/mxcr_six_periodic.json')
        self.assertEqual([s['layer'] for s in p['layers']], list(range(6)))
        with self.assertRaisesRegex(ValueError, 'Response ROOT'):
            export(p, None)
        for spec in p['layers']:
            raw = b''.join(records(p, spec, 2, lambda i, w: {}))
            rows = list(iter_records(io.BytesIO(raw)))
            self.assertEqual([(r.trigger_id, r.local_absolute_window, r.sub_window_tick)
                              for r in rows if r.kind == 2], [(1, 0, 0), (2, 12, 0), (3, 24, 0)])
            self.assertEqual([(r.window16, r.tile_raw) for r in rows if r.kind == 1],
                             [(w, g) for w in range(24) for g in range(12)])

    def test_response_adapter(self):
        path = Path(__file__).resolve().parents[2] / 'simulation/config/mosaix_timeframe_timing_mixed_mxcr.json'
        plan = TimingPlan(json.loads(path.read_text()), stop_ps=600_000_000)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE hits (layer, window, start, end, tile, col, row, sequence)')
        db.execute("INSERT INTO hits VALUES (0, 0, 0, 50000000, 11, 154, 442, '0')")
        pixels = response_pixels(db, plan, read_profile(), 1)
        self.assertEqual(pixels(0, -1), {})
        self.assertEqual(pixels(0, 0), {11: [(154, 442)]})
        with self.assertRaises(ValueError):
            pixels(1, 0)
        with self.assertRaises(ValueError):
            response_pixels(db, plan, read_profile(), 2)

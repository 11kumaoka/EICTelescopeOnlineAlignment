"""Resolve generic MOSAIX file replay and live wiring without a container or measured files."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.mosaix_inputs import resolve_inputs
from mosaixReplayer.mxcr_export import header
from mosaixReplayer.mxcr_filesink import load_sources
from mosaixReplayer.plane_map import check_chip, logical_rows
from mosaixReplayer.mxcr import read_header


class InputTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.planes = [1, 0, 2, 6, 3, 4]
        self.geometry = dict(daq_planes=self.planes)
        self.pattern = '{plane:02d}_run{run:06d}.mxcr'
        self.files = [self.base / self.pattern.format(plane=p, run=127) for p in self.planes]
        for p, path in zip(self.planes, self.files):
            path.write_bytes(header(dict(source=dict(chip_name=f'Sensor{p}'),
                                         acquisition=dict(clock_hz=40_000_000, sync_interval_cycles=2000))))

    def replay(self, **kwargs):
        return resolve_inputs({'files': self.pattern, **kwargs}, self.base, self.geometry, 127)

    def test_mapped_files_share_receiver_and_sender_order(self):
        plan = self.replay()
        cfg = self.base / 'planes.json'
        cfg.write_text(json.dumps(plan))
        sources = load_sources(cfg)
        layers = logical_rows(plan, 'layers')
        self.assertEqual([s['plane'] for s in sources], self.planes)
        self.assertEqual([s['file'] for s in sources], [p.resolve() for p in self.files])
        self.assertEqual([s['chip'] for s in sources], [f'Sensor{p}' for p in self.planes])
        for i, (s, row) in enumerate(zip(sources, layers)):
            self.assertEqual((s['layer'], s['endpoint']), (i, f'tcp://127.0.0.1:{5600+i}'))
            self.assertEqual(s['endpoint'], row['endpoint'])
            self.assertEqual(row['gta_to_logical_tile'], list(range(12)))

    def test_explicit_paths_and_expected_chips(self):
        self.files[3] = self.files[3].rename(self.base / '05_run000127.mxcr')
        files = {f'{p:02d}': path.name for p, path in zip(self.planes, self.files)}
        plan = self.replay(files=files, chips=[f'Sensor{p}' for p in self.planes])
        row = plan['sources'][3]
        self.assertEqual((row['plane'], row['chip']), (6, 'Sensor6'))
        self.assertEqual(Path(row['file']).name, '05_run000127.mxcr')
        self.assertEqual(plan, self.replay(files=[str(p) for p in self.files]))

    def test_live_chips_follow_logical_layer_mapping(self):
        live = resolve_inputs(dict(chips={str(i): f'Sensor{i}' for i in self.planes}),
                              self.base, self.geometry, 127, live=True)
        rows = logical_rows(live, 'layers')
        with self.files[3].open('rb') as stream:
            sensor = read_header(stream)
        check_chip(3, sensor, rows[3]['expected_chip'])
        with self.assertRaisesRegex(ValueError, "expected MXCR chip"):
            check_chip(0, sensor, rows[0]['expected_chip'])

    def test_sparse_and_live(self):
        active = list(range(5))
        plan = resolve_inputs({'files': self.pattern}, self.base, {}, 127, active_layers=active)
        self.assertEqual([s['layer'] for s in logical_rows(plan, 'sources')], active)
        self.assertNotIn('daq_planes', plan)
        with self.assertRaisesRegex(ValueError, 'six'):
            resolve_inputs({}, self.base, self.geometry, 127, active_layers=active, live=True)
        live = resolve_inputs(dict(endpoint='tcp://*:{port}', first_port=6100,
                                   active_gta=[2, 7], zero_suppression=True,
                                   gta_to_logical_tile=list(reversed(range(12)))),
                              self.base, self.geometry, 127, live=True)
        self.assertNotIn('sources', live)
        layer = logical_rows(live, 'layers')[3]
        self.assertEqual(layer['endpoint'], 'tcp://*:6103')
        self.assertEqual(layer['active_gta'], [2, 7])
        self.assertTrue(layer['zero_suppression'])
        self.assertEqual(layer['gta_to_logical_tile'][0], 11)

    def test_timing_and_readout_follow_header(self):
        for p, path in zip(self.planes, self.files):
            path.write_bytes(header(dict(source=dict(chip_name=f'Sensor{p}'), tiles=['UTA[0,0,0]'],
                                         acquisition=dict(clock_hz=40_000_000, sync_interval_cycles=1000,
                                                          zero_suppression=True))))
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.replay()
        def read(**kwargs):
            return resolve_inputs(dict(files=self.pattern, **kwargs), self.base, self.geometry, 127,
                                  integration_window_ps=25_000_000)
        layer = read()['layers'][0]
        self.assertEqual(layer['active_gta'], [0])
        self.assertTrue(layer['zero_suppression'])
        for bad in (dict(zero_suppression=False), dict(active_gta=[0, 1])):
            with self.assertRaises(ValueError):
                read(**bad)

    def test_reject_invalid_wiring(self):
        for bad in (dict(files='absent'), dict(files='{unknown}'), dict(files=self.files[0].name),
                    dict(files={'1': 'x'}), dict(chips=['wrong'] * 6), dict(endpoint='tcp://localhost:1234'),
                    dict(first_port=65534), dict(endpoint='tcp://*:{port}'), dict(gta_to_logical_tile=[0] * 12),
                    dict(active_gta=[]), dict(zero_suppression='yes'), dict(typo='unexpected')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.replay(**bad)
        self.files[0].write_bytes(self.files[1].read_bytes())
        with self.assertRaisesRegex(ValueError, 'duplicate chip'):
            self.replay()


if __name__ == '__main__':
    unittest.main()

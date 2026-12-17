import unittest

from mosaixReplayer.mxtf import project, receiver_width
from mosaixReplayer.mxcr_tf import SCHEMA


class DirectMxtfTests(unittest.TestCase):
    def setUp(self):
        self.layers = {f'layer{i}': dict(window_begin=100 + 2*i, window_end=110 + 2*i,
                                        first_trigger_window=90 + i, clock_hz=40_000_000,
                                        sync_interval_cycles=2000, calibration_offset_ps=0,
                                        windows=[]) for i in range(6)}
        self.parent = dict(schema=SCHEMA, time_basis='nominal_window',
                           frame=dict(index=2**40, layers=self.layers))

    def test_empty_and_sparse(self):
        self.assertEqual(project(self.parent, 50_000_000), dict(timeframe_id=2**40, hits=[]))
        hit = dict(tile=11, pixel_x=155, pixel_z=443)
        self.layers['layer5']['windows'].append(dict(absolute_window=111, relative_window=16,
                                                    hits=[hit], late_hits=[hit]))
        self.assertEqual(project(self.parent, 50_000_000)['hits'], [[5, 11, 155, 443, 6]] * 2)

    def test_exact_width_and_receiver_mismatch(self):
        self.layers['layer4'].update(clock_hz=20_000_000, sync_interval_cycles=1000)
        self.assertEqual(project(self.parent, 50_000_000)['hits'], [])
        with self.assertRaisesRegex(ValueError, 'EICrecon'):
            project(self.parent, 25_000_000)
        self.layers['layer4']['clock_hz'] += 1
        with self.assertRaisesRegex(ValueError, 'Layer 4'):
            project(self.parent, 50_000_000)

    def test_reject_calibration_even_without_hits(self):
        self.layers['layer0']['calibration_offset_ps'] = -1
        with self.assertRaisesRegex(ValueError, 'calibration_offset_ps'):
            project(self.parent, 50_000_000)

    def test_window_range_and_assignment(self):
        layer = self.layers['layer0']
        layer['window_end'] = 2**33
        window = dict(absolute_window=100 + 2**32, relative_window=10 + 2**32, hits=[], late_hits=[])
        layer['windows'].append(window)
        with self.assertRaisesRegex(ValueError, 'uint32'):
            project(self.parent, 50_000_000)
        window.update(absolute_window=99, relative_window=9)
        with self.assertRaisesRegex(ValueError, 'assignment'):
            project(self.parent, 50_000_000)

    def test_receiver_identity(self):
        ready = dict(schema='telescope-zmq-source-ready-v1', protocol='ack-v3',
                     payload_encoding='mxtf-flatbuffers', flatbuffer_identifier='MXTF',
                     advertised_endpoint='tcp://localhost:5569', run_number=42,
                     integration_window_ps=25_000_000)
        endpoint = ready['advertised_endpoint']
        self.assertEqual(receiver_width(ready, endpoint, 42), 25_000_000)
        for change in [dict(payload_encoding='telescope-flatbuffers'), dict(run_number=0),
                       dict(advertised_endpoint='tcp://localhost:5568'), dict(integration_window_ps=0)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                receiver_width(ready | change, endpoint, 42)

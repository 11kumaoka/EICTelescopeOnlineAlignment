import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from geometry.mosaix import Geometry, READOUT, encode
from mosaixReplayer.opaque_replay import SOURCES, _indices, prepare, receive, replay
from mosaixReplayer.tests.test_opaque_replay import available_ports
from simulation.timeframe_export import MOSAIX_OBSERVATION_COLUMNS, OBSERVATION_COLUMNS, export_observations
from simulation.timeframe_response import WindowResponse, load_adapter
from simulation.timeframe_root import empty_frame, merge_truth
from simulation.timeframe_timing import TimingPlan
from validation.test_timeframe_response import fixture


class MosaixWindowReplayTest(unittest.TestCase):
    def run_fixture(self, root, with_hits):
        config_dir = Path('simulation/config')
        config = json.loads((config_dir / 'mosaix_timeframe_response.json').read_text())
        timing = json.loads((config_dir / 'mosaix_timeframe_timing_assumed.json').read_text())
        timing['board'].update(nominal_hz=10**12, period_ticks=10_000_000)
        for sensor in timing['sensors']:
            sensor.update(nominal_hz=10**12, sync_period_ticks=6_000_000,
                          drift_ppb=0, phase_ps=0, sync_phase_ticks=5_000_000)
        timing['sensors'][2]['missed_periodic_ids'] = [2]
        plan = TimingPlan(timing, stop_ps=30_000_000)
        compact = root / 'geometry.xml'
        Geometry().write_xml(compact)
        adapter = load_adapter(compact, config, plan.sensor_ids)
        response = WindowResponse(plan, adapter, plan.stop_ps, 10_000_000, config['threshold_ev'],
                                  merge_truth, lambda row: None)
        if with_hits:
            frames = fixture(10)
            for frame in frames:
                frame['start_ps'] *= 1_000_000
                frame['duration_ps'] *= 1_000_000
                hits = frame['hits'].pop('SiMAPSHits')
                frame['hits'][READOUT] = hits
                for row in frame['particles'] + hits:
                    row['truth_ps'] *= 1_000_000
                    row['relative_ps'] *= 1_000_000
                for row in hits:
                    tile = (row['entry'] == 4) * 11
                    row['cell_id'] = encode(0, tile, 2, 3)
                    if tile:
                        row['energy_gev'] = 800 / 1e9
        else:
            frames = [empty_frame(i, i * 10_000_000, 10_000_000, [READOUT]) for i in range(3)]
        declared = OBSERVATION_COLUMNS | MOSAIX_OBSERVATION_COLUMNS
        export = root / 'export'
        export_observations(({name: frame['columns'][name] for name in declared}
                             for frame in response.apply(frames)), plan.acquisition_config(), export,
                            mosaix={'duration_ps': plan.stop_ps, 'geometry_sha256': 'a' * 64})
        return response, export

    def test_windows_tile_identity_loss_and_empty_layers(self):
        with TemporaryDirectory() as temp:
            response, export = self.run_fixture(Path(temp), with_hits=True)
            def rows(source):
                return list(map(json.loads, (export / 'observed' / f'{source}.jsonl').read_text().splitlines()))
            data = [row for row in rows('layer0') if row['kind'] == 'pixel_data']
            self.assertEqual([(r['tile'], r['pixel_x'], r['pixel_z'], r['signal']) for r in data],
                             [(0, 2, 3, 600), (0, 2, 3, 800), (11, 2, 3, 800), (0, 2, 3, 700)])
            self.assertEqual(data[1]['local_sync_count'], data[2]['local_sync_count'])
            self.assertGreater(response.summary['cross_tf_contributions'], 0)
            self.assertEqual(response.summary['partial_signals'], 2)
            for source in SOURCES[1:-1]:
                self.assertTrue(any(row['kind'] == 'sync_boundary' for row in rows(source)))
                self.assertFalse(any(row['kind'] == 'pixel_data' for row in rows(source)))
            self.assertEqual(sum(r['kind'] == 'periodic_trigger' for r in rows('layer2')),
                             sum(r['kind'] == 'periodic_trigger' for r in rows('trigger-board')) - 1)
            schedule = export / 'sender-schedule/layer0.jsonl'
            schedule.write_bytes(schedule.read_bytes().replace(b'5000000', b'5000001', 1))
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                prepare(export, Path(temp) / 'tampered', 127, 0, observations=True)
            self.assertFalse((Path(temp) / 'tampered/run.json').exists())

    def test_all_layers_empty_roundtrip_and_sender_only_timing(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            response, export = self.run_fixture(root, with_hits=False)
            self.assertEqual(response.summary['pixel_data'], 0)
            prepared, received = root / 'prepared', root / 'received'
            prepare(export, prepared, 41, 0, observations=True)
            failures = []
            port = available_ports()

            def sink():
                try:
                    receive(received, port, 3000)
                except Exception as error:
                    failures.append(error)

            worker = threading.Thread(target=sink)
            worker.start()
            metrics = {}
            replay(prepared, port, 0.01, 3000, 4, metrics=metrics)
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(failures, [])
            self.assertEqual(metrics['scheduled_duration_ns'], 30_000)
            self.assertGreaterEqual(metrics['elapsed_to_all_acks_ns'], 3_000_000)
            self.assertEqual({p.name for p in received.iterdir()},
                             {'receipt.json', *(source + '.raw' for source in SOURCES)})
            for source in SOURCES:
                observed = (export / 'observed' / f'{source}.jsonl').read_bytes()
                self.assertTrue(observed)
                self.assertEqual((received / f'{source}.raw').read_bytes(), observed)
                self.assertNotIn(b'scheduled_ps', observed)
                self.assertNotIn(b'pixel_data', observed)
            batched = root / 'batched'
            prepare(export, batched, 65536, 0, observations=True, schedule_quantum_ns=10_000)
            run = json.loads((batched / 'run.json').read_text())
            self.assertEqual(run['schedule_quantum_ns'], 10_000)
            for source in SOURCES:
                index = list(_indices(batched, source, run['entries'][source]))
                self.assertLessEqual(len(index), 4)
                self.assertTrue(all(row['scheduled_ns'] in {0, 10_000, 20_000, 30_000} for row in index))
                self.assertEqual((batched / f'{source}.raw').read_bytes(),
                                 (received / f'{source}.raw').read_bytes())

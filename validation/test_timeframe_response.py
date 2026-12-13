"""Window response, cross-entry ownership, and public sequence export tests."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from simulation.timeframe_export import OBSERVATION_COLUMNS, export_observations, observation_rows
from simulation.timeframe_response import COLUMNS, EMITTED, PARTIAL, SUPPRESSED, Pixel, WindowResponse, load_adapter
from simulation.timeframe_root import empty_frame, merge_truth, read_columns, read_timeframes, write_timeframes
from simulation.timeframe_timing import TimingPlan


class SyntheticPixels:
    hit_collection = 'SiMAPSHits'

    def pixel(self, cell_id):
        return Pixel('layer0', cell_id, -cell_id, 4)


def make_plan():
    phase = {'nominal_hz': 10**12, 'width_bits': 3, 'initial_counter': 6,
             'sync_period_ticks': 6, 'sync_phase_ticks': 5, 'window_counter_bits': 1,
             'trigger_counter_bits': 2}
    return TimingPlan({'schema': 'mosaix-offline-timing-config-v1', 'profile': 'assumed',
        'assumed_configuration': True, 'frame_count': 3,
        'board': {'source_id': 'board', 'nominal_hz': 10**12, 'width_bits': 4,
                  'period_ticks': 10, 'periodic_counter_bits': 2, 'physics_counter_bits': 2},
        'sensors': [{**phase, 'source_id': 'layer0', 'missed_periodic_ids': [2],
                    'counter_resets': [{'time_ps': 10, 'value': 1}]},
                    {**phase, 'source_id': 'layer1', 'sync_phase_ticks': 0}],
        'physics_triggers': []})


def fixture(width):
    frames = [empty_frame(index, start, width, ['SiMAPSHits'])
              for index, start in enumerate(range(0, 30, width))]
    hits = [(3, 2, 900), (9, 2, 300), (10, 2, 300), (12, 2, 800),
            (12, 3, 100), (18, 2, 700), (29, 2, 700)]
    for index, (time, cell, signal) in enumerate(hits):
        owner = time // width
        frame = frames[owner]
        particle = dict(truth_ps=time - 1, relative_ps=0, injection=index, entry=index, index=0,
            owner_tf=owner, duplicate=False, pdg=11, generator_status=1, simulator_status=0,
            charge=-1., mass=.000511, helicity=0, parents=[], daughters=[], vertex=(0., 0., 0.),
            endpoint=(0., 0., 0.), momentum=(2., 0., 0.), momentum_at_endpoint=(2., 0., 0.))
        hit = dict(truth_ps=time, relative_ps=1, injection=index, entry=index, index=0,
            owner_tf=owner, duplicate=False, cell_id=cell, position=(1., 0., 0.),
            momentum=(2., 0., 0.), energy_gev=signal / 1e9, mc=len(frame['particles']),
            path_length=0.05, quality=0)
        frame['particles'].append(particle)
        frame['hits']['SiMAPSHits'].append(hit)
    return frames


def root_columns(frame):
    return {name: frame['columns'][name] for name in OBSERVATION_COLUMNS}


def canonical(frames, sources):
    observations, signals = [], []
    for frame in frames:
        columns = frame['columns']
        observations.extend(record for _, record in observation_rows(root_columns(frame), sources))
        hits = frame['hits']['SiMAPSHits']
        for i, window in enumerate(columns['SignalWindow']):
            linked = [hits[int(hit_idx)] for signal_idx, hit_idx in
                      zip(columns['ContributionSignal'], columns['ContributionHit']) if signal_idx == i]
            physical_window = (columns['WindowSource'][window], columns['WindowIndex'][window])
            identities = tuple(sorted((hit['injection'], hit['entry'], hit['index']) for hit in linked))
            signals.append((physical_window, columns['SignalCellID'][i], columns['SignalSum'][i],
                            columns['SignalDisposition'][i], identities))
    return (sorted(observations, key=lambda row: (row['source_id'], row['sequence'])), sorted(signals))


class WindowResponseTest(unittest.TestCase):
    def run_fixture(self, width=10):
        plan = make_plan()
        timing_truth = []
        response = WindowResponse(plan, SyntheticPixels(), plan.stop_ps, width, 500, merge_truth,
                                  timing_truth.append)
        output = list(response.apply(iter(fixture(width))))
        return response, output, timing_truth

    def test_cross_entry_threshold_rollover_reset_and_partial(self):
        response, output, truth = self.run_fixture()
        observations, signals = canonical(output, response.sources)
        self.assertEqual(signals, [((1, -1), 2, 900, PARTIAL, ((0, 0, 0),)),
                                   ((1, 0), 2, 600, EMITTED, ((1, 1, 0), (2, 2, 0))),
                                   ((1, 1), 2, 800, EMITTED, ((3, 3, 0),)),
                                   ((1, 1), 3, 100, SUPPRESSED, ((4, 4, 0),)),
                                   ((1, 2), 2, 700, EMITTED, ((5, 5, 0),)),
                                   ((1, 4), 2, 700, PARTIAL, ((6, 6, 0),))])
        data = [row for row in observations if row['kind'] == 'pixel_data']
        self.assertEqual([row['local_sync_count'] for row in data], [0, 1, 0])
        self.assertEqual([row['clock_counter'] for row in data], [2, 0, 6])
        self.assertTrue(all(row['source_id'] == 'layer0' for row in data))
        self.assertNotIn('physics_trigger', {row['kind'] for row in observations})
        periodics = [row for row in observations if row['source_id'] == 'layer0' and row['kind'] == 'periodic_trigger']
        self.assertEqual([row['local_trigger_count'] for row in periodics], [1, 2, 3])
        self.assertNotIn('periodic_id', periodics[0])
        marker_at_10 = periodics[1]
        self.assertLess(marker_at_10['sequence'], data[0]['sequence'])
        self.assertIn(data[0]['sequence'], output[0]['columns']['ObsSequence'])
        self.assertTrue(any(row['kind'] == 'counter_reset' for row in truth))
        self.assertNotIn('counter_reset', {row['kind'] for row in observations})
        self.assertGreater(response.summary['cross_tf_contributions'], 0)
        self.assertEqual(response.summary['partial_windows'], 2)
        self.assertEqual(response.summary['partial_signals'], 2)

        copied = [hit for hit in output[0]['hits']['SiMAPSHits'] if hit['duplicate']]
        self.assertEqual([hit['truth_ps'] for hit in copied], [10])
        self.assertEqual(copied[0]['owner_tf'], 1)
        mc = output[0]['particles'][copied[0]['mc']]
        self.assertEqual((mc['injection'], mc['truth_ps']), (2, 9))

    def test_canonical_results_match_when_changes_to_tf_grouping(self):
        runs = [self.run_fixture(width) for width in (5, 10, 30)]
        compared = [canonical(output, response.sources) for response, output, _ in runs]
        self.assertTrue(all(result == compared[0] for result in compared))

    def test_export_uses_public_columns_and_sorts_the_inversion(self):
        response, output, _ = self.run_fixture()
        observed, _ = canonical(output, response.sources)
        acquisition = response.plan.acquisition_config()
        columns = [root_columns(frame) for frame in output]
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / 'public'
            counts = export_observations(columns, acquisition, destination)
            for source in ('board', 'layer0', 'layer1'):
                expected = sorted((row for row in observed if row['source_id'] == source),
                                  key=lambda row: row['sequence'])
                actual = [json.loads(line) for line in (destination / 'observed' / (source + '.jsonl'))
                          .read_text().splitlines()]
                self.assertEqual(actual, expected)
                self.assertEqual(counts[source], len(expected))
            manifest = json.loads((destination / 'manifest.json').read_text())
            self.assertEqual(manifest['acquisition'], acquisition)
            manifest_text = json.dumps(manifest)
            for forbidden in ('time_ps', 'reset', 'seed', 'phase', 'drift', 'SimTF'):
                self.assertNotIn(forbidden, manifest_text)
            with self.assertRaisesRegex(ValueError, 'public settings'):
                bad = copy.deepcopy(acquisition)
                bad['sources'][0]['phase_ps'] = 0
                export_observations(columns, bad, Path(temporary) / 'bad_config')
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                export_observations(columns + columns, acquisition, Path(temporary) / 'duplicate')
            with self.assertRaisesRegex(ValueError, 'same length'):
                columns[0]['ObsClockCounter'] = []
                export_observations(columns, acquisition, Path(temporary) / 'bad_columns')

    def test_rejects_unsupported_response_and_malformed_frame(self):
        config = {'schema': 'simulation-svt-window-response-v1', 'assumed_configuration': True,
                  'detector': 'SiMAPS', 'threshold_ev': 0, 'sources': [],
                  'effects': {'noise': True, 'background': False, 'dead_time': False}}
        with self.assertRaisesRegex(ValueError, 'disabled'):
            load_adapter(Path('not-used.xml'), config, ('layer0',))
        plan = make_plan()
        response = WindowResponse(plan, SyntheticPixels(), plan.stop_ps, 10, 500, merge_truth,
                                  lambda row: None)
        frames = fixture(10)
        frames[0]['hits']['SiMAPSHits'][0]['truth_ps'] = 10
        with self.assertRaisesRegex(ValueError, 'hit true ps'):
            list(response.apply(frames))

    @unittest.skipUnless(importlib.util.find_spec('ROOT') and importlib.util.find_spec('podio'),
                         'Requires ROOT and podio in the pinned environment')
    def test_root_readback_keeps_cross_entry_truth_and_public_only_reader(self):
        response, output, _ = self.run_fixture()
        width = 10
        metadata = {'schema': 'simulation-digitized-timeframes-v1', 'hit_collections': ['SiMAPSHits'],
                    'columns': COLUMNS, 'tf_duration_ps': width, 'run_duration_ps': 30, 'tf_count': 3}
        with tempfile.TemporaryDirectory() as temporary:
            filename = Path(temporary) / 'digitized.root'
            write_timeframes(filename, metadata, iter(output))
            expected = canonical(output, response.sources)
            del output
            saved, frames = read_timeframes(filename)
            self.assertEqual(saved, metadata)
            observed = list(frames)
            self.assertEqual(canonical(observed, response.sources), expected)
            copied = next(hit for hit in observed[0]['hits']['SiMAPSHits'] if hit['duplicate'])
            self.assertEqual(copied['truth_ps'], 10)
            self.assertAlmostEqual(copied['time_ns'], .01, places=8)
            self.assertEqual(observed[0]['particles'][copied['mc']]['injection'], 2)
            public = list(read_columns(filename, OBSERVATION_COLUMNS))
            self.assertEqual(public, [root_columns(frame) for frame in observed])
            # A new witness file with the same public columns, and unrelated
            # offline metadata, has exactly the same public result.
            stripped = Path(temporary) / 'public-only.root'
            from podio import root_io
            from podio.frame import Frame
            from simulation.timeframe_root import _finish, _put
            writer = root_io.Writer(str(stripped))
            for columns in public:
                frame = Frame()
                for name, kind in OBSERVATION_COLUMNS.items():
                    _put(frame, name, kind, columns[name])
                writer.write_frame(frame, 'events')
            _finish(writer)
            acquisition = response.plan.acquisition_config()
            for name, candidate in [('gold', filename), ('stripped', stripped)]:
                export_observations(read_columns(candidate, OBSERVATION_COLUMNS), acquisition,
                                    Path(temporary) / name)
            for relative in ('manifest.json', 'observed/board.jsonl', 'observed/layer0.jsonl',
                             'observed/layer1.jsonl'):
                self.assertEqual((Path(temporary) / 'gold' / relative).read_bytes(),
                                 (Path(temporary) / 'stripped' / relative).read_bytes())


if __name__ == '__main__':
    unittest.main()

"""Deterministic checks of the Composer watermark and checked integer times."""
from collections import Counter
import unittest

from simulation.timeframe_composer import compose, load_config, quantize_ns, schedule
from simulation.timeframe_root import INT64_MAX


def arrival_config(times):
    return {'schema': 'simulation-timeframe-arrival-v1', 'tf_duration_ps': 1000,
            'tf_count': 6, 'arrival': {'model': 'explicit', 'times_ps': times}}


class ComposerTests(unittest.TestCase):
    def test_hits_cross_boundary_and_reused_event_relations_stay_distinct(self):
        config = arrival_config([900, 900, 1050])
        config['allow_reuse'] = True
        config['arrival']['entries'] = [0, 0, 1]

        def events(entry):
            particles = [{'time_ns': 0., 'parents': [], 'daughters': [1]},
                         {'time_ns': .05, 'parents': [0], 'daughters': []}]
            hits = [] if entry else [{'time_ns': time, 'mc': 1} for time in (.099, .1, .101)]
            return particles, {'First': hits, 'Second': [], 'Outside': [{'time_ns': 9., 'mc': None}] if not entry else []}

        ledger = []
        counts = Counter()
        frames = list(compose(config, events, 2, ['First', 'Second', 'Outside'], ledger.append, counts))
        self.assertEqual([len(frame['hits']['First']) for frame in frames], [2, 4, 0, 0, 0, 0])
        self.assertEqual([row['truth_ps'] for row in frames[1]['hits']['First']], [1000, 1000, 1001, 1001])
        self.assertEqual([row['injection'] for row in frames[0]['arrivals']], [0, 1])
        self.assertEqual([row['injection'] for row in frames[1]['arrivals']], [2])
        self.assertEqual([row['injection'] for row in ledger if row['kind'] == 'arrival'], [0, 1, 2])
        for frame in frames[:2]:
            for hit in frame['hits']['First']:
                secondary = frame['particles'][hit['mc']]
                parent = frame['particles'][secondary['parents'][0]]
                self.assertEqual(secondary['injection'], hit['injection'])
                self.assertEqual(parent['injection'], hit['injection'])
                self.assertEqual(secondary['truth_ps'], 950)
                self.assertEqual(parent['truth_ps'], 900)
                self.assertEqual(parent['duplicate'], frame['id'] == 1)
        self.assertEqual(counts['empty_tfs'], 4)
        self.assertEqual(counts['arrivals_without_hits'], 1)
        self.assertEqual(counts['outside_run'], 2)
        self.assertTrue(all(not f['hits']['Second'] for f in frames))

    def test_sequential_source_exhaustion_records_reason(self):
        ledger = []
        with self.assertRaisesRegex(ValueError, 'source exhausted'):
            list(compose(arrival_config([0, 1]), lambda index: ([], {}), 1, ['First'],
                         ledger.append, Counter()))
        self.assertEqual(ledger[-1]['reason'], 'source_exhausted')

    def test_bad_hit_time_is_reported_before_failing(self):
        ledger = []
        with self.assertRaisesRegex(ValueError, 'Non-finite'):
            list(compose(arrival_config([0]), lambda index: ([], {'First': [{'time_ns': float('nan')}]}),
                         1, ['First'], ledger.append, Counter()))
        self.assertEqual((ledger[-1]['kind'], ledger[-1]['collection'], ledger[-1]['index']),
                         ('invalid_hit', 'First', 0))

    def test_poisson_is_reproducible_and_keeps_quantized_ties(self):
        config = arrival_config([])
        config.update(tf_duration_ps=2, tf_count=2,
                      arrival={'model': 'poisson', 'rate_hz': 8e12, 'seed': 123})
        stop = load_config(config)[2]
        first = list(schedule(config, stop))
        self.assertEqual(first, list(schedule(config, stop)))
        times = [time for time, _ in first]
        self.assertGreater(len(times), len(set(times)))
        self.assertTrue(all(0 <= time < stop for time in times))
        self.assertEqual([entry for _, entry in first], list(range(len(first))))
        config['arrival']['seed'] += 1
        self.assertNotEqual(first, list(schedule(config, stop)))

    def test_fixed_multiplicity_counts_bounds_and_repeatability(self):
        for n in (0, 1, 2, 5, 10, 100):
            with self.subTest(n=n):
                config = arrival_config([])
                config['arrival'] = dict(model='fixed_multiplicity', particles_per_tf=n, seed=12345)
                duration, frames, stop = load_config(config)
                observed = list(schedule(config, stop))
                self.assertEqual(observed, list(schedule(config, stop)))
                times = [stamp for stamp, _ in observed]
                self.assertEqual(times, sorted(times))
                self.assertTrue(all(0 <= stamp < stop for stamp in times))
                counts = Counter(stamp // duration for stamp in times)
                self.assertEqual([counts[i] for i in range(frames)], [n] * frames)
                self.assertEqual([entry for _, entry in observed], list(range(n * frames)))

    def test_distribution_and_uniform_arrival_statistics(self):
        config = arrival_config([])
        probabilities = {'0': .1, '1': .5, '2': .3, '3': .1, '4': 0}
        config.update(tf_count=40_000, arrival=dict(model='multiplicity_distribution',
                                                     probabilities=probabilities, seed=12345))
        duration, frames, stop = load_config(config)
        observed = list(schedule(config, stop))
        config['arrival']['probabilities'] = dict(reversed(list(probabilities.items())))
        self.assertEqual(observed, list(schedule(config, stop)))
        arrivals_by_frame = Counter(stamp // duration for stamp, _ in observed)
        multiplicities = Counter(arrivals_by_frame.values())
        multiplicities[0] = frames - len(arrivals_by_frame)
        for count, probability in probabilities.items():
            limit = 5 * (frames * probability * (1 - probability)) ** .5
            self.assertLessEqual(abs(multiplicities[int(count)] - frames * probability), limit)
        offsets = Counter((stamp % duration) // 100 for stamp, _ in observed)
        for bucket in range(10):
            self.assertLess(abs(offsets[bucket] - len(observed) / 10), 5 * (len(observed) * .09) ** .5)

    def test_invalid_multiplicity_settings(self):
        fixed = dict(model='fixed_multiplicity', particles_per_tf=2, seed=0)
        random_count = dict(model='multiplicity_distribution', probabilities={'0': 1}, seed=0)
        invalid = [fixed | {'particles_per_tf': n} for n in (-1, True, 2.0, 2**64)]
        invalid += [fixed | {'seed': -1}, fixed | {'entries': [0]}]
        invalid += [random_count | {'probabilities': probs} for probs in (
            {}, [], {0: 1}, {'01': 1}, {'-1': 1}, {'١': 1}, {str(2**64): 1},
            {'0': True}, {'0': -0.1, '1': 1.1}, {'1': float('nan')}, {'1': float('inf')},
            {'0': .4, '1': .5}, {'0': .6, '1': .5}, {'0': 0})]
        for arrival in invalid:
            with self.subTest(arrival=arrival), self.assertRaises(ValueError):
                load_config(arrival_config([]) | {'arrival': arrival})

    def test_multiplicity_compose_reuse_truth_and_empty_frames(self):
        for arrival in (dict(model='fixed_multiplicity', particles_per_tf=2, seed=12345),
                        dict(model='multiplicity_distribution', probabilities={'2': 1}, seed=12345)):
            config = arrival_config([]) | {'arrival': arrival}

            def event_at(entry):
                particles = [{'time_ns': 0., 'parents': [], 'daughters': [1]},
                             {'time_ns': .01, 'parents': [0], 'daughters': []}]
                return particles, {'First': [{'time_ns': 1., 'mc': 1}]}

            with self.subTest(model=arrival['model']):
                with self.assertRaisesRegex(ValueError, 'source exhausted'):
                    list(compose(config, event_at, 1, ['First'], lambda row: None, Counter()))
                config['allow_reuse'] = True
                frames = list(compose(config, event_at, 1, ['First'], lambda row: None, Counter()))
                self.assertEqual(len(frames), 6)
                self.assertEqual([len(frame['arrivals']) for frame in frames], [2] * 6)
                self.assertEqual([len(frame['hits']['First']) for frame in frames], [0, 2, 2, 2, 2, 2])
                for frame in frames:
                    self.assertTrue(all(row['entry'] == 0 for row in frame['arrivals']))
                    for hit in frame['hits']['First']:
                        child = frame['particles'][hit['mc']]
                        parent = frame['particles'][child['parents'][0]]
                        self.assertEqual(hit['injection'], child['injection'])
                        self.assertEqual(child['injection'], parent['injection'])
                        self.assertEqual(hit['truth_ps'], parent['truth_ps'] + 1000)
                        self.assertTrue(parent['duplicate'])
        config = arrival_config([]) | {'arrival': dict(model='fixed_multiplicity', particles_per_tf=0, seed=0)}
        counters = Counter()
        frames = list(compose(config, event_at, 0, ['First'], lambda row: None, counters))
        self.assertEqual(len(frames), 6)
        self.assertTrue(all(not any((f['arrivals'], f['particles'], f['hits']['First'])) for f in frames))
        self.assertEqual(counters['empty_tfs'], 6)

    def test_schema_range_and_half_even_quantization(self):
        for changes in ({'tf_duration_ps': INT64_MAX}, {'run_duration_ps': 1}, {'background': False},
                        {'arrival': {'model': 'spill'}}, {'allow_reuse': 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                load_config(arrival_config([]) | changes)
        self.assertEqual(quantize_ns(.0625), 62)
        self.assertEqual(quantize_ns(.1875), 188)
        self.assertEqual(quantize_ns(-.0625), -62)
        for value in (float('inf'), float('nan'), 1e20):
            with self.subTest(value=value), self.assertRaises(ValueError):
                quantize_ns(value)

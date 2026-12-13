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

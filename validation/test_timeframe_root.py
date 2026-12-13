"""Exercise typed PODIO persistence through a fresh ROOT reader."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from simulation.timeframe_root import (INT64_MAX, INT64_MIN, checked_integer, empty_frame,
                                       _parallel_read, _put, read_timeframes, write_timeframes)


@unittest.skipUnless(find_spec('ROOT') and find_spec('podio'), 'requires pinned ROOT and podio')
class TimeframeRootTests(unittest.TestCase):
    def test_parallel_time_requires_exact_type_and_length(self):
        from podio.frame import Frame

        schema = {'TruthTimePs': ('truth_ps', 'i64')}
        wrong_type = Frame()
        _put(wrong_type, 'HitsTruthTimePs', 'u64', [0])
        with self.assertRaisesRegex(ValueError, 'not the declared i64'):
            _parallel_read(wrong_type, 'Hits', schema, [{}])
        wrong_length = Frame()
        _put(wrong_length, 'HitsTruthTimePs', 'i64', [0, 1])
        with self.assertRaisesRegex(ValueError, 'parallel collection lengths'):
            _parallel_read(wrong_length, 'Hits', schema, [{}])

    def test_integer_precision_and_relation_roundtrip(self):
        start = 12_000_000_000_000_000
        frame = empty_frame(0, 0, start, ['SiMAPSHits'])
        vector = (0., 0., 0.)
        identity = dict(relative_ps=0, entry=0, injection=0, owner_tf=0, duplicate=False)
        frame['particles'] = [
            dict(identity, index=index, truth_ps=time, pdg=11, generator_status=1,
                 simulator_status=0, charge=-1., mass=.000511, helicity=0, vertex=vector,
                 endpoint=vector, momentum=vector, momentum_at_endpoint=vector,
                 parents=[0] if index else [], daughters=[] if index else [1])
            for index, time in [(0, -17), (1, 0)]
        ]
        frame['hits']['SiMAPSHits'] = [
            dict(identity, index=index, truth_ps=time, cell_id=(1 << 63) + 7, position=vector,
                 momentum=vector, path_length=0., quality=0, energy_gev=.001, mc=1)
            for index, time in enumerate((start - 2, start - 1))
        ]
        frame['columns'] = {'I64Limits': [INT64_MIN, INT64_MAX], 'U64Limits': [0, (1 << 64) - 1]}
        metadata = {'hit_collections': ['SiMAPSHits'], 'tf_duration_ps': start,
                    'run_duration_ps': start, 'tf_count': 1,
                    'columns': {'I64Limits': 'i64', 'U64Limits': 'u64'}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'roundtrip.root'
            write_timeframes(path, metadata, iter([frame]))
            del frame
            stored, reader = read_timeframes(path)
            [result] = list(reader)
        self.assertEqual(stored, metadata)
        self.assertEqual(result['columns']['I64Limits'], [INT64_MIN, INT64_MAX])
        self.assertEqual(result['columns']['U64Limits'], [0, (1 << 64) - 1])
        self.assertLess(result['particles'][0]['time_ns'], 0.)
        self.assertEqual(result['particles'][0]['daughters'], [1])
        self.assertEqual(result['particles'][1]['parents'], [0])
        hits = result['hits']['SiMAPSHits']
        self.assertEqual([hit['truth_ps'] for hit in hits], [start - 2, start - 1])
        self.assertEqual([hit['mc'] for hit in hits], [1, 1])


class IntegerRangeTests(unittest.TestCase):
    def test_outside_int64_and_uint64_fail(self):
        for value, kind in [(INT64_MIN - 1, 'i64'), (INT64_MAX + 1, 'i64'), (-1, 'u64'),
                            (1 << 64, 'u64'), (True, 'i64')]:
            with self.subTest(value=value, kind=kind), self.assertRaises(ValueError):
                checked_integer(value, kind)

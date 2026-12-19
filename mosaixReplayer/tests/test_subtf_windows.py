import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mosaixReplayer.hit_buffer import Batch, Progress, Watermark
from mosaixReplayer.hit_pipeline import project as hit_project
from mosaixReplayer.hit_tf import FixedTFBuilder
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.mxcr import MixedStreamDecoder
from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy
from mosaixReplayer.mxtf import project
from mosaixReplayer.subtf_windows import record
from mosaixReplayer.tests.test_mxcr_tf import HEADER, packet, read, trigger
from visualization.mosaix.subtf_monitor import WindowMonitor


def periodic(active):
    builder = DirectTFBuilder(Policy(), [range(12)]*len(active), lambda event: None, active_layers=active)
    decoder = MixedStreamDecoder()
    list(decoder.feed(HEADER))
    for i in active:
        builder.header(i, decoder.header)
        builder.observe(i, read(trigger(1, 65534)), 0)
        if i == 1:
            builder.observe(i, read(packet(65535, ())), 0)
        elif i == 2:
            builder.observe(i, read(packet(65535)), 0)
        builder.observe(i, read(trigger(2, 65534 + (0 if i == 0 else 10+i))), 0)
    (parent, _), = builder.ready(0, eos=True)
    return parent


class BuilderWindowTests(unittest.TestCase):
    def test_periodic_wrap_sparse_and_empty(self):
        for active in (tuple(range(6)), (0,1,2,4,5)):
            parent = periodic(active)
            before = project(parent, 50000000)
            result = record(parent, active, 42, 'test')
            self.assertEqual([c['n_window'] for c in result['layers']], [0 if i == 0 else 10+i for i in active])
            self.assertIn('unchanged_boundary', result['layers'][0]['quality']['issues'])
            self.assertEqual(result['active_layer_mask'], sum(1<<i for i in active))
            self.assertEqual(len(before['hits']), 1)
            self.assertEqual(project(parent, 50000000), before)

    def test_hit_coverage_with_and_without_zero_suppression(self):
        for active in (tuple(range(6)), tuple(range(5))):
            for suppressed in (False, True):
                cfg = CalibrationConfig(layers=active, phase_tolerance=.25)
                mapping = dict.fromkeys(active, (0,))
                builder = FixedTFBuilder(cfg, mapping, suppressed=suppressed)
                marks = tuple(Watermark(i, 0, 0, 15 if i==2 else 24) for i in active)
                frames = builder.consume(Batch(True, (), progress=Progress(1, 1, marks, True)))
                self.assertEqual(len(frames), 2)
                for frame in frames:
                    parent, wire = hit_project(frame, mapping)
                    self.assertEqual(wire['hits'], [])
                    result = record(parent, active, 42, 'hit')
                    self.assertEqual(result['sync']['partial'], frame.tf_id == 1)
                    for layer in result['layers']:
                        expected = 3 if frame.tf_id == 1 and layer['layer_id'] == 2 else 12
                        self.assertEqual(layer['n_window'], expected)
                        self.assertEqual(layer['quality']['missing_pairs'], 0 if suppressed else expected)
                        self.assertEqual(layer['quality']['suppressed_or_unknown_pairs'], expected if suppressed else 0)

    def test_missing_and_reversed_boundaries(self):
        parent = periodic(range(6))
        del parent['frame']['layers']['layer1']['window_end']
        parent['frame']['layers']['layer2']['window_end'] = 1
        layers = record(parent, range(6), 42, 'test')['layers']
        self.assertEqual([v['n_window'] for v in layers[:3]], [0,None,None])


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'journal'
        self.monitor = WindowMonitor(self.path, history=2)
        self.row = record(periodic(range(5)), range(5), 42, 'test')

    def append(self, seq):
        with self.path.open('a') as out:
            print(json.dumps(dict(self.row, timeframe_id=seq)), file=out)

    def test_unknown_zero_and_inactive_are_distinct(self):
        self.row['layers'][1]['n_window'] = None
        self.row['layers'][2]['window_end'] += 1
        self.append(0)
        data = self.monitor.snapshot()
        self.assertEqual(data['distribution'][0], [(0,1)])
        self.assertEqual(data['unknown'], [0,1,1,0,0,0])
        self.assertEqual(data['distribution'][5], [])
        self.assertEqual(data['active_layer_mask'],31)

    def test_incremental_no_double_count_and_retention(self):
        for i in range(4):
            self.append(i)
            self.assertEqual(self.monitor.snapshot()['timeframes'], i+1)
        data = self.monitor.snapshot()
        self.assertEqual(data['distribution'][1], [(11,4)])
        self.assertEqual([r[0] for r in data['history']], [2,3])

    def test_partial_tail_and_replacement(self):
        self.assertIsNone(self.monitor.snapshot())
        self.path.write_text(json.dumps(self.row))
        self.assertIsNone(self.monitor.snapshot())
        with self.path.open('a') as out:
            out.write('\n')
        self.assertEqual(self.monitor.snapshot()['timeframes'], 1)
        replacement = self.path.with_suffix('.new')
        replacement.write_text(json.dumps(dict(self.row,run_id='replacement'))+'\n')
        replacement.replace(self.path)
        self.assertEqual(self.monitor.snapshot()['run_id'], 'replacement')

    def test_duplicate_tf(self):
        self.append(0)
        self.append(0)
        with self.assertRaises(ValueError):
            self.monitor.snapshot()

    def test_mixed_identity(self):
        self.append(0)
        self.row['run_id'] = 'other'
        self.append(1)
        with self.assertRaises(ValueError):
            self.monitor.snapshot()

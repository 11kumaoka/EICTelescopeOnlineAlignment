import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mosaixReplayer.five_layer_config import make


class FiveLayerConfigTest(unittest.TestCase):
    def test_preserve_endpoints_and_paths(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            rows = [dict(layer=i, endpoint=f'tcp://127.0.0.1:{5500+i}',
                         gta_to_logical_tile=list(range(12))) for i in range(6)]
            source = base/'input.json'
            source.write_text(json.dumps(dict(layers=rows)))
            send = base/'send.json'
            send.write_text(json.dumps(dict(sources=[dict(row, method='connect', file=f'p{i}.mxcr',
                                                         index=f'p{i}.jsonl') for i, row in enumerate(rows)])))
            out = base/'five'
            make(source, out, send)
            self.assertEqual(json.loads((out/'input.json').read_text()), dict(active_layers=list(range(5)), layers=rows[:5]))
            sources = json.loads((out/'send.json').read_text())['sources']
            self.assertEqual([s['layer'] for s in sources], list(range(5)))
            self.assertEqual(sources[0]['file'], str((base/'p0.mxcr').resolve()))
            self.assertEqual(len(json.loads(source.read_text())['layers']), 6)
            with self.assertRaises(FileExistsError):
                make(source, out, send)
            source.write_text(json.dumps(dict(layers=rows[1:])))
            with self.assertRaises(ValueError):
                make(source, base/'bad')

    def test_swap_planes_preserves_hardware_settings_and_sources(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            rows = [dict(layer=i, endpoint=f'tcp://127.0.0.1:{5500+i}',
                         active_gta=[i], zero_suppression=(i != 0),
                         gta_to_logical_tile=list(range(i, 12)) + list(range(i)),
                         calibration_offset_ps=0) for i in range(6)]
            source, send = base/'input.json', base/'send.json'
            source.write_text(json.dumps(dict(layers=rows)))
            send.write_text(json.dumps(dict(sources=[dict(layer=i, endpoint=row['endpoint'],
                chip=f'plane{i:02}', method='connect', file=f'p{i}.mxcr') for i, row in enumerate(rows)])))
            out = base/'swap'
            make(source, out, send, swap_planes_0_1=True)
            config = json.loads((out/'input.json').read_text())
            self.assertEqual(config['active_layers'], list(range(5)))
            self.assertEqual(config['plane_to_layer'], {'0':1,'1':0,'2':2,'3':3,'4':4})
            for logical, physical in enumerate([1, 0, 2, 3, 4]):
                self.assertEqual(config['layers'][logical], dict(rows[physical], layer=logical, source_plane=physical))
            sources = json.loads((out/'send.json').read_text())['sources']
            self.assertEqual([s['layer'] for s in sources], list(range(5)))
            self.assertEqual([s['endpoint'] for s in sources], [r['endpoint'] for r in rows[:5]])
            self.assertEqual([s['chip'] for s in sources], [f'plane{i:02}' for i in range(5)])
            self.assertEqual([Path(s['file']).name for s in sources], [f'p{i}.mxcr' for i in range(5)])
            self.assertEqual(json.loads(source.read_text())['layers'], rows)
            with self.assertRaisesRegex(ValueError, 'do not apply mapping twice'):
                make(out/'input.json', base/'double', swap_planes_0_1=True)
            self.assertFalse((base/'double').exists())

    def test_swap_live_receiver_without_replayer(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            rows = [dict(layer=i, endpoint=f'tcp://127.0.0.1:{5500+i}',
                         gta_to_logical_tile=list(range(12))) for i in range(5)]
            source = base/'input.json'
            source.write_text(json.dumps(dict(active_layers=list(range(5)), layers=rows)))
            out = base/'swap'
            make(source, out, swap_planes_0_1=True)
            config = json.loads((out/'input.json').read_text())
            self.assertEqual(config['layers'][0]['endpoint'], rows[1]['endpoint'])
            self.assertEqual(config['layers'][1]['endpoint'], rows[0]['endpoint'])
            self.assertFalse((out/'send.json').exists())

    def test_mapped_mxcr_pixels_in_both_sync_modes(self):
        import random
        import time
        from mosaixReplayer.hit_pipeline import HitPipeline
        from mosaixReplayer.mxcr import MixedStreamDecoder
        from mosaixReplayer.mxcr_export import header
        from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy
        from mosaixReplayer.mxtf import project
        from mosaixReplayer.tests.test_mxcr_tf import HEADER, heartbeat, packet, read, trigger

        with TemporaryDirectory() as d:
            base = Path(d)
            source = base/'input.json'
            rows = [dict(layer=i, endpoint=f'tcp://127.0.0.1:{5500+i}', active_gta=[0],
                         zero_suppression=True, gta_to_logical_tile=list(range(i, 12)) + list(range(i)))
                    for i in range(6)]
            source.write_text(json.dumps(dict(layers=rows)))
            out = base/'swap'
            make(source, out, swap_planes_0_1=True)
            config = json.loads((out/'input.json').read_text())
            inputs = config['layers']
            physical_sources = {row['endpoint']: row['layer'] for row in rows}
            expected = [(logical, physical, 20+physical, 5) for logical, physical in enumerate([1,0,2,3,4])]

            # Periodic Trigger: each socket carries a distinctive original pixel.
            periodic = DirectTFBuilder(Policy(), [r['gta_to_logical_tile'] for r in inputs],
                                       lambda _: None, active_layers=config['active_layers'])
            decoder = MixedStreamDecoder()
            list(decoder.feed(HEADER))
            for row in inputs:
                layer, physical = row['layer'], physical_sources[row['endpoint']]
                periodic.header(layer, decoder.header)
                for payload in (trigger(1, 100), packet(101, ((20+physical, 5),)), trigger(2, 102)):
                    periodic.observe(layer, read(payload), 0)
            (parent, _), = periodic.ready(0, eos=True)
            wire = project(parent, 50_000_000)
            self.assertEqual(wire['active_layer_mask'], 31)
            self.assertEqual([tuple(h[:4]) for h in wire['hits']], expected)

            # Hit-based: same physical stream assignment, no periodic triggers.
            sent = []
            pipeline = HitPipeline(inputs, 50_000_000, lambda _: None,
                                   dict(width=600, calibration=dict(radius=12, calibration_ms=25), buffer={}))
            rng = random.Random(812)
            times = sorted(t for a, b in pipeline.cfg.intervals(0) for t in rng.sample(range(a, b), 90))
            raw_header = header(dict(tiles=['UTA[0,0,0]'], acquisition=dict(
                clock_hz=40000000, sync_interval_cycles=2000, zero_suppression=True)))
            publish = lambda doc, wire, now: sent.append(wire)
            for row in inputs:
                layer, physical = row['layer'], physical_sources[row['endpoint']]
                raw = raw_header + b''.join(packet(t, ((20+physical, 5),)) for t in times) + heartbeat(1500)
                pipeline.feed(time.monotonic_ns(), layer, raw, publish)
                pipeline.feed(time.monotonic_ns(), layer, b'', publish)
            pipeline.finish(time.monotonic_ns(), publish)
            self.assertTrue(sent)
            self.assertTrue(all(w['active_layer_mask'] == 31 for w in sent))
            self.assertEqual(sorted(tuple(h[:4]) for w in sent for h in w['hits']),
                             sorted(expected * len(times)))

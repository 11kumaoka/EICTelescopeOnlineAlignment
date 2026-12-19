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

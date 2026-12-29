from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import zmq

from mosaixReplayer.mxcr_export import header
from mosaixReplayer.mxcr_filesink import ENVELOPE, chunks, restore, send
from mosaixReplayer.tests.test_mxcr import GOLDEN


class FileSinkAdapterTests(unittest.TestCase):
    def test_independent_sources_wait_for_clean_builder_receipt(self):
        with TemporaryDirectory() as tmp, zmq.Context() as ctx, ThreadPoolExecutor() as pool:
            root = Path(tmp)
            summary = root / 'summary.json'
            config = root / 'sources.json'
            rows, peers = [], []
            for layer in (0, 2):
                peer = ctx.socket(zmq.PULL)
                peer.rcvtimeo = 5000
                port = peer.bind_to_random_port('tcp://127.0.0.1')
                path = root / f'{layer}.mxcr'
                path.write_bytes(header({'source': {'chip_name': 'example'}}) + GOLDEN * (1 + layer))
                peers.append(peer)
                rows.append(dict(layer=layer, chip='example', file=path.name, method='connect',
                                 endpoint=f'tcp://127.0.0.1:{port}'))
            config.write_text(json.dumps({'sources': rows}))

            def replay(end=True):
                return send(config, 37, 5000, 2, False, end_marker=end, builder_summary=summary)

            try:
                with self.assertRaisesRegex(ValueError, 'end markers'):
                    replay(False)
                for clean in (False, True):
                    job = pool.submit(replay)
                    for peer, row in zip(peers, rows):
                        data = b''.join(iter(peer.recv, b''))
                        self.assertEqual(data, (root / row['file']).read_bytes())
                    self.assertFalse(job.done())
                    summary.write_text(json.dumps({'clean_input': clean}))
                    if clean:
                        self.assertEqual(job.result()['completion'], 'builder_clean_input')
                    else:
                        with self.assertRaisesRegex(ValueError, 'incomplete MXCR'):
                            job.result()
                        summary.unlink()
                with self.assertRaisesRegex(ValueError, 'fresh builder'):
                    replay()
            finally:
                for peer in peers:
                    peer.close()

    def test_source_fanout_and_envelope_restore(self):
        data = header({'source': {'chip_name': 'example'}}) + GOLDEN
        with TemporaryDirectory() as tmp, zmq.Context() as ctx, ThreadPoolExecutor(max_workers=6) as pool:
            root = Path(tmp)
            original = root / 'original.mxcr'
            original.write_bytes(data)
            rows = []
            jobs = []

            def pull(socket):
                with socket:
                    data_received = bytearray()
                    while len(data_received) < len(data):
                        data_received.extend(socket.recv())
                    return bytes(data_received)

            for i in range(6):
                socket = ctx.socket(zmq.PULL)
                socket.rcvtimeo = 5000
                port = socket.bind_to_random_port('tcp://127.0.0.1')
                jobs.append(pool.submit(pull, socket))
                rows.append(dict(layer=i, chip='example', file=original.name, method='connect',
                                 endpoint=f'tcp://127.0.0.1:{port}'))
            config = root / 'sources.json'
            config.write_text(json.dumps({'sources': rows}))
            receipt = send(config, 17, 5000, 2, True)
            self.assertEqual([item['records'] for item in receipt['sources']], [1] * 6)
            self.assertEqual([job.result() for job in jobs], [data] * 6)
            sink = root / 'sink.dat'
            restored = root / 'restored.mxcr'
            head = ENVELOPE.pack(b'FILESNK\0', 304, 304, 0, 99, 1, 42, 0, b'')
            tail = ENVELOPE.pack(b'FILETRL\0', 304, 304, 0, 99, 1, 42, 45, b'')
            sink.write_bytes(head + data)
            with self.assertRaisesRegex(ValueError, 'size'):
                restore(sink, original, restored)
            sink.write_bytes(head + data + tail)
            receipt = restore(sink, original, restored)
            self.assertEqual(receipt['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(restored.read_bytes(), data)

    def test_schedule_chunks_and_missing_receiver(self):
        with TemporaryDirectory() as tmp, zmq.Context() as ctx:
            root = Path(tmp)
            index = root / 'index.jsonl'
            rows = [{'offset': 0, 'length': 4, 'scheduled_ps': 0},
                    {'offset': 4, 'length': 2, 'scheduled_ps': 7},
                    {'offset': 6, 'length': 2, 'scheduled_ps': 7}]
            index.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            self.assertEqual(list(chunks(io.BytesIO(b'abcdefgh'), {'index': index, 'layer': 0}, 8, 3)),
                             [(0, b'abc'), (0, b'd'), (7, b'efg'), (7, b'h')])
            with self.assertRaisesRegex(ValueError, 'trailing bytes'):
                list(chunks(io.BytesIO(b'abcdefghi'), {'index': index, 'layer': 0}, 8, 3))
            original = root / 'original.mxcr'
            original.write_bytes(header({'source': {'chip_name': 'example'}}) + GOLDEN)
            with ctx.socket(zmq.PULL) as peer:
                port = peer.bind_to_random_port('tcp://127.0.0.1')
            cfg = root / 'sources.json'
            cfg.write_text(json.dumps({'sources': [
                dict(layer=0, chip='example', file=original.name, method='connect',
                     endpoint=f'tcp://127.0.0.1:{port}')]}))
            with self.assertRaisesRegex(TimeoutError, 'no writable FileSink peer'):
                send(cfg, 4096, 100, 2, True)

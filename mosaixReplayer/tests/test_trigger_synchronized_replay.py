"""Regression tests for byte-preserving Trigger-ID replay scheduling."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import zmq
except ImportError:
    zmq = None

from mosaixReplayer.mxcr import DATA_HEADER, FormatError
from mosaixReplayer.mxcr_export import header
from mosaixReplayer.mxcr_filesink import (_wait_for_builder, send, send_trigger_synchronized,
                                          trigger_boundaries, trigger_rounds)
from mosaixReplayer.tests.test_mxcr_tf import packet, trigger


class TriggerReplayTests(unittest.TestCase):
    def test_ranges_cover_original_and_keep_duplicates(self):
        prefix = header({}) + packet(0) + trigger(1, 1)
        second = packet(1) + trigger(1, 1) + packet(2) + trigger(3, 3)
        tail = packet(3)
        stream = io.BytesIO(prefix + second + tail)
        self.assertEqual(list(trigger_boundaries(stream, 0)),
                         [(1, len(prefix)), (3, len(prefix + second))])
        self.assertEqual(stream.tell(), len(prefix + second + tail))
        with self.assertRaisesRegex(ValueError, 'Trigger ID regression'):
            list(trigger_boundaries(io.BytesIO(header({}) + trigger(3, 3) + trigger(2, 4)), 2))

    def test_boundary_scan_rejects_truncated_data_and_invalid_status(self):
        prefix = header({}) + trigger(1, 1) + packet(1, pixels=())
        status = DATA_HEADER.pack(4, 2, 1, 0, 0, 0, 0, 0) + bytes(4)
        for bad in (packet(2)[:10], packet(2)[:-1], status, trigger(2, 2)[:-1]):
            stream = io.BytesIO(prefix + bad)
            with self.assertRaises(FormatError) as err:
                list(trigger_boundaries(stream, 0))
            self.assertEqual(err.exception.offset, len(prefix))

    def test_local_receipt_requires_fresh_clean_builder_output(self):
        with TemporaryDirectory() as tmp:
            receipt = Path(tmp) / 'summary.json'
            with self.assertRaises(TimeoutError):
                _wait_for_builder(receipt, 0)
            receipt.write_text('{"clean_input": false}')
            with self.assertRaisesRegex(ValueError, 'incomplete MXCR'):
                _wait_for_builder(receipt, 0)
            with patch.dict(sys.modules, {'zmq': SimpleNamespace()}):
                with self.assertRaisesRegex(ValueError, 'fresh builder'):
                    send_trigger_synchronized([], [], 32, 10, 1, end_marker=True,
                                              builder_summary=receipt)
            receipt.write_text('{"clean_')
            with patch('mosaixReplayer.mxcr_filesink.time.sleep',
                       side_effect=lambda _: receipt.write_text('{"clean_input": true}')):
                _wait_for_builder(receipt, 1000)

    def test_missing_trigger_waits_without_inventing_data(self):
        self.assertEqual(list(trigger_rounds({0: [(1, 10), (2, 20), (4, 40)],
                                             1: [(1, 30), (3, 60), (4, 90)]})),
                         [(1, {0: 10, 1: 30}), (2, {0: 20}),
                          (3, {1: 60}), (4, {0: 40, 1: 90})])
        with self.assertRaisesRegex(ValueError, 'No Periodic Trigger'):
            list(trigger_rounds({0: [(1, 10)], 1: []}))

    def test_send_order_bytes_and_eos_with_fake_transport(self):
        journal = []

        class Socket:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def connect(self, endpoint):
                self.endpoint = endpoint
            def poll(self, timeout, event):
                return event
            def send(self, data):
                journal.append((self.endpoint, data))

        class Context:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def socket(self, mode):
                return Socket()

        fake_zmq = SimpleNamespace(Context=Context, PUSH=1, POLLOUT=2)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            expected = []
            groups = []
            for layer in range(5):
                head = header({'source': {'chip_name': f'chip{layer}'}})
                a = head + packet(0) * (layer + 1) + trigger(1, 1)
                b = packet(1) * (layer + 1) + trigger(2, 2)
                c = packet(2)
                groups.append((a, b, c))
                expected.append(a + b + c)
                path = root / f'{layer}.mxcr'
                path.write_bytes(expected[-1])
                rows.append(dict(layer=layer, endpoint=f'tcp://127.0.0.1:{5600+layer}',
                                 method='connect', file=path.name, chip=f'chip{layer}'))
            config = root / 'planes.json'
            config.write_text(json.dumps({'sources': rows}))
            with patch.dict(sys.modules, {'zmq': fake_zmq}):
                result = send(config, 29, 100, 1, False, end_marker=True,
                              trigger_synchronized=True)
            self.assertEqual(result['common_trigger_rounds'], 2)
            self.assertEqual(result['incomplete_trigger_rounds'], 0)
            self.assertEqual([row['trigger_count'] for row in result['sources']], [2]*5)
            self.assertEqual([data for _, data in journal[-5:]], [b'']*5)
            self.assertTrue(all(data for _, data in journal[:-5]))
            for row, wanted in zip(rows, expected):
                self.assertEqual(b''.join(data for endpoint, data in journal if endpoint == row['endpoint']), wanted)
            # Ensure every first-trigger range finishes before ANY second range starts.
            first_count = sum((len(a) + 28)//29 for a, _, _ in groups)
            for row, (a, _, _) in zip(rows, groups):
                self.assertEqual(b''.join(data for endpoint, data in journal[:first_count]
                                          if endpoint == row['endpoint']), a)


    @unittest.skipIf(zmq is None, 'pyzmq is not installed')
    def test_real_tcp_roundtrip(self):
        with TemporaryDirectory() as tmp, zmq.Context() as ctx, ThreadPoolExecutor(max_workers=5) as pool:
            root = Path(tmp)
            rows, wanted, futures = [], [], []

            def receive(socket):
                try:
                    chunks = []
                    while True:
                        data = socket.recv()
                        if not data:
                            return b''.join(chunks)
                        chunks.append(data)
                finally:
                    socket.close(0)

            for layer in range(5):
                data = (header({'source': {'chip_name': str(layer)}})
                        + packet(0) * (layer + 1) + trigger(1, 1)
                        + packet(1) * (layer + 1) + trigger(2, 2) + packet(2))
                path = root / f'{layer}.mxcr'
                path.write_bytes(data)
                wanted.append(data)
                socket = ctx.socket(zmq.PULL)
                socket.rcvtimeo = 5000
                port = socket.bind_to_random_port('tcp://127.0.0.1')
                futures.append(pool.submit(receive, socket))
                rows.append(dict(layer=layer, endpoint=f'tcp://127.0.0.1:{port}', method='connect',
                                 chip=str(layer), file=path.name))
            config = root / 'planes.json'
            config.write_text(json.dumps({'sources': rows}))
            result = send(config, 37, 5000, 1, False, end_marker=True, trigger_synchronized=True)
            self.assertEqual(result['common_trigger_rounds'], 2)
            self.assertEqual([job.result() for job in futures], wanted)


if __name__ == '__main__':
    unittest.main()

import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import zmq

from mosaixReplayer import opaque_replay
from mosaixReplayer.opaque_replay import SOURCES, _indices, prepare, receive, replay
from mosaixReplayer.timing_model import simulate, write_run


def available_ports():
    for base in range(31000, 50000, 7):
        sockets = []
        try:
            for port in range(base, base + 7):
                sock = socket.socket()
                sockets.append(sock)
                sock.bind(("127.0.0.1", port))
            return base
        except OSError:
            continue
        finally:
            for sock in sockets:
                sock.close()
    raise RuntimeError("No available port range")


class OpaqueReplayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        source_dir = self.root / "source"
        source_dir.mkdir()
        self.payloads = {source: (bytes(range(256)) + source.encode()) * (i + 1)
                         for i, source in enumerate(SOURCES)}
        self.payloads["layer1"] = b""
        for source, data in self.payloads.items():
            (source_dir / (source + ".raw")).write_bytes(data)
        self.prepared = self.root / "prepared"
        prepare(source_dir, self.prepared, 97, 1000)

    def test_roundtrip_and_speed_preserve_bytes(self):
        for speed in (0.5, 5):
            output = self.root / str(speed)
            failures = []
            port = available_ports()

            def sink():
                try:
                    receive(output, port, 5000)
                except Exception as error:
                    failures.append(error)

            thread = threading.Thread(target=sink)
            thread.start()
            replay(self.prepared, port, speed, 5000, 2)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(failures, [])
            receipt = json.loads((output / "receipt.json").read_text())
            for source, data in self.payloads.items():
                self.assertEqual((output / (source + ".raw")).read_bytes(), data)
                self.assertEqual(receipt["entries"][source]["bytes"], len(data))

    def test_missing_receiver_fails(self):
        with self.assertRaises((RuntimeError, TimeoutError)):
            replay(self.prepared, available_ports(), 1, 200, 1)

    def test_truncated_index_is_rejected(self):
        config = json.loads((self.prepared / "run.json").read_text())
        path = self.prepared / "layer0.index.jsonl"
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[:-1]) + "\n")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            list(_indices(self.prepared, "layer0", config["entries"]["layer0"]))

    def test_source_roster_is_required(self):
        with tempfile.TemporaryDirectory() as source:
            with self.assertRaises(FileNotFoundError):
                prepare(Path(source), self.root / "missing", 10, 0)

    def test_timing_export_is_validated_without_copying_truth(self):
        config = json.loads(Path("mosaixReplayer/configs/timing_assumed.json").read_text())
        fixture = self.root / "timing"
        write_run(simulate(config), fixture)
        output = self.root / "observations"
        prepare(fixture, output, 53, 0, observations=True)
        for source in SOURCES:
            self.assertEqual((fixture / "observed" / (source + ".jsonl")).read_bytes(),
                             (output / (source + ".raw")).read_bytes())
        self.assertFalse((output / "truth.jsonl").exists())
        row = json.loads((fixture / "observed/layer0.jsonl").read_text().splitlines()[0])
        row["truth_time_ps"] = 0
        path = fixture / "observed/layer0.jsonl"
        lines = path.read_text().splitlines()
        lines[0] = json.dumps(row)
        path.write_text("\n".join(lines) + "\n")
        with self.assertRaisesRegex(ValueError, "fields or sequence"):
            prepare(fixture, self.root / "bad-observations", 53, 0, observations=True)

    def test_corrupt_source_fails_without_complete_receipt(self):
        path = self.prepared / "layer0.raw"
        data = bytearray(path.read_bytes())
        data[0] ^= 1
        path.write_bytes(data)
        output = self.root / "corrupt"
        port = available_ports()
        failures = []

        def sink():
            try:
                receive(output, port, 500)
            except Exception as error:
                failures.append(error)

        thread = threading.Thread(target=sink)
        thread.start()
        with self.assertRaises(RuntimeError):
            replay(self.prepared, port, 1, 500, 2)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures)
        self.assertFalse((output / "receipt.json").exists())

    def test_slow_worker_backpressure_fails_without_dropping(self):
        output = self.root / "slow"
        port = available_ports()
        failures = []
        original_send = opaque_replay._send

        def slow_send(sock, header, payload=b""):
            if header.get("kind") == "data":
                time.sleep(0.8)
            return original_send(sock, header, payload)

        def sink():
            try:
                receive(output, port, 500)
            except Exception as error:
                failures.append(error)

        thread = threading.Thread(target=sink)
        thread.start()
        with patch.object(opaque_replay, "_send", slow_send):
            with self.assertRaises((RuntimeError, TimeoutError)):
                replay(self.prepared, port, 1, 500, 1)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures)
        self.assertFalse((output / "receipt.json").exists())

    def test_disconnect_after_data_fails_without_receipt_or_metrics(self):
        output = self.root / "disconnected"
        port = available_ports()
        original_receive = opaque_replay._receive
        disconnected = threading.Event()
        failures = []

        def disconnect(sock):
            header, payload = original_receive(sock)
            if header.get("kind") == "data" and header["source"] == "layer0":
                disconnected.set()
                raise OSError("Close this receiver socket after the first DATA")
            return header, payload

        def sink():
            try:
                receive(output, port, 1000)
            except Exception as error:
                failures.append(error)

        metrics = {}
        with patch.object(opaque_replay, "_receive", disconnect):
            thread = threading.Thread(target=sink)
            thread.start()
            with self.assertRaises((RuntimeError, TimeoutError)):
                replay(self.prepared, port, 1, 1000, 2, metrics=metrics)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(disconnected.is_set())
        self.assertTrue(failures)
        self.assertEqual(metrics, {})
        self.assertFalse((output / "receipt.json").exists())

    def test_receiver_rejects_duplicate_sequence(self):
        output = self.root / "duplicate"
        port = available_ports()
        context = zmq.Context()
        failures = []

        def fake_sender(source, index):
            sock = opaque_replay._socket(context, 3000)
            try:
                sock.bind(f"tcp://127.0.0.1:{port + index}")
                opaque_replay._receive(sock)
                session = "a" * 32
                if source == "layer0":
                    header = opaque_replay._header(source, session, "data", 0, 1)
                    opaque_replay._send(sock, header, b"x")
                    opaque_replay._send(sock, header, b"x")
                else:
                    opaque_replay._send(sock, opaque_replay._header(source, session, "eos", 0, 0))
                    opaque_replay._receive(sock)
            except Exception as error:
                failures.append(error)
            finally:
                sock.close()

        threads = [threading.Thread(target=fake_sender, args=(source, index))
                   for index, source in enumerate(SOURCES)]
        for thread in threads:
            thread.start()
        with self.assertRaises(RuntimeError):
            receive(output, port, 3000)
        for thread in threads:
            thread.join(5)
        context.term()
        self.assertEqual(failures, [])
        self.assertFalse((output / "receipt.json").exists())


if __name__ == "__main__":
    unittest.main()

"""Feed the real periodic-trigger builder via in-memory sockets and a stand-in sender."""
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mosaixReplayer.tests.test_mxcr_tf import HEADER, heartbeat, packet, trigger
from calibration.mosaix_stream import check_intervals
from research_common import digest
from validation.mosaix_stream import receiver_capture, wire_lines, wire_digest
from validation.test_mosaix_wire_segments import SegmentedWire
from visualization.mosaix.subtf_monitor import WindowMonitor


def receive_fixture(output, compact):
    # Keep pyzmq and a running reconstruction service optional for the host test.
    sockets = []
    for i in range(6):
        raw = (HEADER + heartbeat(99) + trigger(1, 100) + packet(100)
               + trigger(2, 104) + packet(106) + (packet(105) if i == 3 else b'')
               + trigger(3, 108) + packet(109) + trigger(4, 112))
        socket = Mock()
        socket.recv.side_effect = [raw, b'']
        sockets.append(socket)
    context = Mock()
    context.socket.side_effect = [nullcontext(s) for s in sockets]
    zmq = Mock()
    zmq.Context.return_value = nullcontext(context)
    zmq.Poller.return_value.poll.return_value = [(s, 1) for s in sockets]
    spec = importlib.util.find_spec("mosaixReplayer.direct_mxcr_zmq")
    builder = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, zmq=zmq):
        spec.loader.exec_module(builder)

    ready = output.parent / 'ready.json'
    ready.write_text(json.dumps(dict(schema='telescope-zmq-source-ready-v1', protocol='ack-v3',
                                     payload_encoding='mxtf-flatbuffers', flatbuffer_identifier='MXTF',
                                     advertised_endpoint='fixture', run_number=93, run_id='run93',
                                     integration_window_ps=50_000_000)))
    sent = []
    def send(data):
        sent.append(data)
        if not data.startswith(b'EOS'):
            # The absolute window offset must remain available before publication.
            row = json.loads((output / 'acquisition.jsonl').read_bytes().splitlines()[-1])
            if row['timeframe_id'] != json.loads(data)['timeframe_id']:
                raise AssertionError("Unflushed acquisition timing")
    process = Mock()
    process.stdin.write.side_effect = send
    process.wait.return_value = 0
    with patch.object(builder.subprocess, 'Popen', return_value=process) as launch:
        result = builder.receive(list(range(6)), [list(range(12))] * 6, output,
                                 sender='test', downstream='fixture', run=93, mxtf_ready=ready,
                                 compact_stream=compact, skip_reversed_stf=True)
        expected = ['test', 'fixture', '93'] + ([] if compact else [str(output / 'acks.txt')])
        if launch.call_args.args[0] != expected:
            raise AssertionError("Unexpected sender diagnostics")
    return result, sent


class CompactStreamTest(unittest.TestCase):
    def test_validation_reads_receiver_segments_without_reusing_old_builder_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = [json.dumps(dict(timeframe_id=i, hits=[])) + '\n' for i in range(5)]
            old = root/'builder/wire.jsonl'
            old.parent.mkdir()
            old.write_text(''.join(lines))
            expected = digest(old)
            self.assertEqual(wire_digest(root), expected)
            options = receiver_capture(root, 'test')
            self.assertTrue((root/'admission/test/admission.lock').is_file())
            self.assertIn(f'-Ptelescope_zmq_source:replay_directory={root}/received', options)
            (root/'eos.json').write_text(json.dumps(dict(data_messages_emitted=len(lines))))
            (root/'received').mkdir()
            with SegmentedWire(root/'received', 2) as captures:
                for line in lines:
                    captures.write(line)
            old.write_text('stale\n')
            self.assertEqual(list(wire_lines(root)), [line.encode() for line in lines])
            self.assertEqual(wire_digest(root), expected)
            extra = root/'received/wire/000000000003.jsonl'
            extra.write_text(lines[0])
            with self.assertRaisesRegex(ValueError, 'disagree with EOS'):
                wire_digest(root)
            extra.unlink()
            seal = root/'received/wire/sealed.u64'
            offsets = seal.read_bytes()
            seal.write_bytes(offsets[:-8])
            with self.assertRaisesRegex(ValueError, 'disagree with EOS'):
                wire_digest(root)
            seal.write_bytes(offsets)
            (root/'received/wire/000000000002.jsonl').write_bytes(b'')
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                wire_digest(root)

    def test_compact_and_full_publish_identical_data_and_keep_exclusion_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            full, compact = Path(tmp) / 'full', Path(tmp) / 'compact'
            reference, before = receive_fixture(full, False)
            summary, after = receive_fixture(compact, True)
            self.assertEqual(before, after)
            self.assertEqual(after[-1], b'EOS 2\n')
            self.assertEqual(summary['counters'], reference['counters'])
            self.assertEqual(check_intervals(compact, 3, summary['frames'], summary['skipped_reversed_stf']), [2])
            self.assertTrue(summary['compact_stream'])
            for folder in (full, compact):
                self.assertFalse((folder / 'wire.jsonl').exists())
                self.assertFalse((folder / 'wire').exists())
            for name in ('acquisition.jsonl', 'subtf-windows.jsonl'):
                self.assertEqual((full / name).read_bytes(), (compact / name).read_bytes())
            self.assertTrue(WindowMonitor(compact / 'subtf-windows.jsonl').snapshot())
            for name in ('parents.jsonl', 'latencies.jsonl'):
                self.assertTrue((full / name).stat().st_size)
                self.assertFalse((compact / name).exists())
            def kinds(root):
                return {json.loads(line)['kind'] for line in (root / 'audit.jsonl').read_text().splitlines()}
            self.assertEqual(kinds(full) - kinds(compact), {'trigger', 'heartbeat'})
            self.assertIn('window_counter_regression_or_ambiguous_gap', kinds(compact))

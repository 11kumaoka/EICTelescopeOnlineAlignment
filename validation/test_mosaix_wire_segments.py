"""Exercise live wire rotation, byte-addressed Set replay and verified-prefix release."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from calibration.alignment.set_intervals import extract, intervals
from calibration.alignment.wire_segments import WireBuffer, _END, _part, _publish


class SegmentedWire:
    """Line-buffered writer. Never seal an interrupted tail on exit."""

    def __init__(self, builder, segment_tfs):
        if type(segment_tfs) is not int or segment_tfs <= 0:
            raise ValueError("Expected a positive MXTF segment length")
        if (builder/"wire.jsonl").exists():
            raise FileExistsError("Legacy MXTF journal already exists")
        self.root = builder/"wire"
        self.root.mkdir()
        self.limit = segment_tfs
        self.stream = None
        self.frames = self.total = 0
        self.index = (self.root/"sealed.u64").open("xb")
        try:
            _publish(self.root/"manifest.json", dict(segment_tfs=self.limit))
        except Exception:
            self.index.close()
            raise

    def __enter__(self):
        return self

    def write(self, line):
        if self.index.closed or not line.endswith("\n") or line.count("\n") != 1:
            raise ValueError("Expected one complete MXTF record in an open journal")
        if self.stream is None:
            self.stream = _part(self.root, self.frames//self.limit).open("x", buffering=1, encoding="utf-8")
        self.stream.write(line)
        self.frames += 1
        if self.frames % self.limit == 0:
            self._seal()

    def _seal(self):
        if self.stream is not None:
            self.total += self.stream.tell()
            self.stream.close()
            self.stream = None
            self.index.write(_END.pack(self.total))
            self.index.flush()

    def finish(self):
        """Publish the last short segment before sending EOS."""
        self._seal()
        self.index.close()

    def __exit__(self, kind, value, traceback):
        try:
            if kind is None:
                self.finish()
        finally:
            if self.stream is not None:
                self.stream.close()
            self.index.close()


class WireSegments(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.builder = self.run/"builder"
        self.builder.mkdir()
        self.parts = self.builder/"wire"
        self.buffer = WireBuffer(self.builder)

    def journals(self, count):
        def write(path, rows):
            (self.run/path).write_text("".join(json.dumps(row)+"\n" for row in rows))
        (self.run/"mille").mkdir()
        write("manifest.json", [dict(config=dict(run_number=124), run_id="demo")])
        write("boundary.json", [dict(accepted=count, run_id="demo")])
        write("parents.jsonl", [dict(run=124, tfID=i, inputSequence=i, children=1, hits=i,
                                      alignmentVersion=0) for i in reversed(range(count))])
        write("mille/events.jsonl", [dict(run=124, run_id="demo", tf=i, sequence=i, event=0,
                                          version=0, tracks=[{}]) for i in range(count)])
        write("builder/acquisition.jsonl", [dict(run_number=124, run_id="demo", timeframe_id=i,
                                                offset=i*12, end_offset=(i+1)*12) for i in range(count)])
        return [json.dumps(dict(timeframe_id=i, hits=[[0]*5]*i))+"\n" for i in range(count)]

    def test_exact_offsets_across_segments_after_releasing_verified_prefix(self):
        lines = self.journals(11)
        legacy = self.builder/"wire.jsonl"
        legacy.write_text("".join(lines))
        expected = list(intervals(self.run, tracks=5))
        self.buffer.release_through(10**6)
        self.assertEqual(self.buffer.snapshot(), dict(retention="retained",
                         buffered_bytes=legacy.stat().st_size, released_bytes=0))
        legacy.unlink()
        with SegmentedWire(self.builder, 2) as wire:
            for line in lines:
                wire.write(line)
            rows = iter(intervals(self.run, tracks=5))
            for i in range(3):
                row = next(rows)
                self.assertEqual(row, expected[i])
                output = self.run/f"copy-{i}"
                extract(self.run, row, output)
                self.assertEqual(output.read_text(), "".join(lines[i*5:(i+1)*5]))
                self.buffer.release_through(row["byte_end"])
                # The 5th TF shares a file with the next Set. The 11th is still live.
                released = len("".join(lines[:4 if i == 0 else 10]))
                self.assertEqual(self.buffer.snapshot(), dict(retention="segmented",
                                 released_bytes=released, buffered_bytes=sum(map(len, lines))-released))
                self.assertEqual(WireBuffer(self.builder).snapshot(), self.buffer.snapshot())
            self.assertEqual(list(rows), [])
        self.buffer.release_through(expected[-1]["byte_end"])
        self.assertEqual(self.buffer.snapshot()["buffered_bytes"], 0)
        self.assertFalse(list(self.parts.glob("*.jsonl")))

    def test_live_rotation_and_torn_line_retry(self):
        first, second = self.journals(2)
        with SegmentedWire(self.builder, 1) as wire:
            wire.write(first)
            rows = intervals(self.run, 1, finished=lambda: False)
            row = next(rows)
            self.buffer.release_through(row["byte_end"])
            self.assertEqual(self.buffer.snapshot()["buffered_bytes"], 0)
            wire.write(second)
            path, = self.parts.glob("*.jsonl")
            path.write_text(second[:-1])
            with patch("calibration.alignment.set_intervals.time.sleep",
                       side_effect=lambda _: path.write_text(second)) as retry:
                tail = next(rows)
            retry.assert_called_once()
            self.assertEqual(tail["byte_start"], row["byte_end"])
            self.assertEqual(tail["byte_end"], len(first)+len(second))
            rows.close()

    def test_interruption_preserves_unsealed_tail(self):
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with SegmentedWire(self.builder, 2) as wire:
                for line in ("aaa\n", "bb\n", "c\n"):
                    wire.write(line)
                raise RuntimeError("interrupted")
        self.buffer.release_through(9)
        self.assertEqual(self.buffer.snapshot(), dict(retention="segmented", buffered_bytes=2,
                                                      released_bytes=7))
        path, = self.parts.glob("*.jsonl")
        self.assertEqual(path.read_bytes(), b"c\n")

    def test_changed_payload_detected_and_invalid_length_never_unlinked(self):
        with SegmentedWire(self.builder, 1) as wire:
            for line in self.journals(2):
                wire.write(line)
        row, = intervals(self.run, 2)
        path = sorted(self.parts.glob("*.jsonl"))[0]
        path.write_bytes(path.read_bytes().replace(b'"hits"', b'"Hits"'))
        with self.assertRaisesRegex(ValueError, "changed"):
            extract(self.run, row, self.run/"copy")
        path.write_text("bad\n")
        with self.assertRaisesRegex(ValueError, "Invalid sealed"):
            self.buffer.release_through(row["byte_end"])
        self.assertEqual(len(list(self.parts.glob("*.jsonl"))), 2)

    def test_symlink_is_not_reclaimed_and_keeps_completed_prefix_accounting(self):
        with SegmentedWire(self.builder, 1) as wire:
            wire.write("abc\n")
            wire.write("de\n")
        _, path = sorted(self.parts.glob("*.jsonl"))
        target = self.run/"original"
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Invalid sealed"):
            self.buffer.release_through(7)
        self.assertEqual(target.read_text(), "de\n")
        self.assertTrue(path.is_symlink())
        self.assertEqual(WireBuffer(self.builder).snapshot()["released_bytes"], 4)

    def test_invalid_limit_and_empty_input(self):
        for limit in (True, 0, -1, 1.5):
            with self.assertRaises(ValueError):
                SegmentedWire(self.builder, limit)
        self.journals(0)
        with SegmentedWire(self.builder, 2):
            pass
        self.assertEqual(list(intervals(self.run)), [])
        self.assertEqual(self.buffer.snapshot()["buffered_bytes"], 0)

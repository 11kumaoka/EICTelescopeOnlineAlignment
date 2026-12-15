"""Protocol and synchronization checks for bounded online input batches."""
import sqlite3
import unittest

from mosaixReplayer.mxcr import FormatError
from mosaixReplayer.mxcr_export import SYNC_SCHEMA, data_record, header
from mosaixReplayer.mxcr_sync import MXCRStreamDecoder, SyncDecoder
from mosaixReplayer.online_replay import _next_anchor
from mosaixReplayer.online_tf_zmq import _batches, _unpack
from mosaixReplayer.opaque_replay import MAX_CHUNK, SOURCES
from validation.benchmark_tf_builder import acquisition, marker_rows


class OnlineBatchTest(unittest.TestCase):
    def test_cursor_matches_full_scan_with_crossing_and_missing_boundaries(self):
        anchors = [(10*i, i, {}) for i in range(12) if i not in (3, 6)]
        position = 0
        for boundary, end in enumerate([45, 0, 25, 90, 0, 110, 200, 0, 97, 110, 110, 0], 1):
            expected = next((a for a in anchors if a[1] >= boundary and a[0] >= end), None)
            position, actual = _next_anchor(anchors, position, boundary, end)
            self.assertEqual(actual, expected)

    def test_roundtrip_and_limits(self):
        events = [("sync", "layer1", b"{}")] * 300
        events += [("mxcr", "layer2", b"x" * MAX_CHUNK),
                   ("mxcr", "layer2", b"x" * (MAX_CHUNK - 6)),
                   ("watermark", SOURCES[-1], b'{"frame":1}')]
        reconstructed = []
        for kind, source, data in _batches(events):
            self.assertLessEqual(len(data), MAX_CHUNK)
            if kind == "batch":
                group = list(_unpack(data))
                self.assertLessEqual(len(group), 256)
                reconstructed.extend(group)
            else:
                reconstructed.append((kind, source, data))
        self.assertEqual(reconstructed, events)

    def test_flush_before_requesting_next_frame(self):
        def events():
            yield "watermark", SOURCES[-1], b'{"frame":0}'
            self.fail("requested more input before sending the watermark")
        self.assertEqual(next(_batches(events()))[0], "batch")

    def test_invalid_framing(self):
        _, _, data = next(_batches([("sync", "layer1", b"{}")]))
        for invalid in (b"", data[:5], data[:-1], b"\xff" + data[1:],
                        data[:1] + b"\xff" + data[2:], data * 257):
            with self.assertRaises(ValueError):
                list(_unpack(invalid))

    def test_fragmented_empty_data_preserves_ordinal_and_checks_wrapper(self):
        sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition(3),
                "logical_tile_to_gta": {source: list(range(12)) for source in SOURCES[:-1]}}
        decoder = SyncDecoder(sync)
        parser = MXCRStreamDecoder(0, "chip")
        parser.feed(header({"source": {"chip_index": 0, "chip_name": "chip"}}), sink=decoder)
        profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)
        empty = data_record(2, 1, 0, [], profile)
        pixel = data_record(3, 1, 1, [(1, 2)], profile)
        parser.feed(empty[:-1], sink=decoder)
        parser.feed(empty[-1:] + pixel, sink=decoder)
        parser.finish()
        self.assertEqual(decoder.packets, {("layer0", 1, 0): (3, 1, 1, 2)})
        with self.assertRaises(FormatError):
            parser.feed(empty[:-2] + b"\x02\xe0", sink=decoder)
        self.assertEqual(decoder.ordinals["layer0"], 2)

    def test_pending_pixel_spill_is_bounded_and_links_are_single_use(self):
        sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition(3),
                "logical_tile_to_gta": {source: list(range(12)) for source in SOURCES[:-1]}}
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        decoder = SyncDecoder(sync, packet_db=db)
        decoder.decoded_packet("layer0", dict(gta=2, window16=0, pixels=[(0, 1, 3)] * 300))
        self.assertEqual(len(decoder.packets), 256)
        self.assertEqual(db.execute("SELECT count(*) FROM pixels").fetchone(), (44,))
        row = list(marker_rows(0))[2]
        row.update(kind="pixel_data", packet=0)
        for sequence, pixel in enumerate(reversed(range(300))):
            hit = decoder.observation(dict(row, sequence=sequence, pixel=pixel))
            self.assertEqual((hit["tile"], hit["pixel_x"], hit["pixel_z"]), (2, 1, 3))
        decoder.finish()
        with self.assertRaisesRegex(ValueError, "missing or repeated"):
            decoder.observation(dict(row, sequence=300, pixel=299))

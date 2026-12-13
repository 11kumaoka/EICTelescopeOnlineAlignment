import io
import unittest

from mosaixReplayer.mxcr import decode, decode_payload, records
from mosaixReplayer.mxcr_export import data_record, hit_body


class MxcrExportTests(unittest.TestCase):
    profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)

    def test_empty_window_wrap(self):
        for window in (255, 256, 65535, 65536):
            raw = data_record(11, window, window, [], self.profile)
            record = next(records(io.BytesIO(raw)))
            packet = decode(record)
            self.assertEqual((packet['kind'], packet['gta']), ('empty', 11))
            self.assertEqual((packet['window8'], packet['window16'], record.seq_raw),
                             (window % 256, window % 65536, window % 256))
            self.assertEqual(len(raw), 30)

    def test_multi_region_body_and_checksum_gate(self):
        hits = [(155, 443), (75, 12), (76, 1), (37, 168), (38, 0)]
        body = hit_body(5, 8, hits)
        self.assertEqual(body, [0xa00c, 0xac08, 0x2a25, 0xad08, 0,
                                (12 << 6) | 37, 0xae08, 64, 0xaf08, (443 << 6) | 39])
        with self.assertRaisesRegex(ValueError, 'No verified Packet Checksum'):
            data_record(5, 8, 0, hits, self.profile)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            hit_body(5, 8, [(1, 1), (1, 1)])

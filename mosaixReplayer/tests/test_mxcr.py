import io
import unittest
import zlib

from mosaixReplayer.mxcr import (FILE_HEADER, FormatError, decode, decode_payload,
                                  gta_to_uta, packet_checksum, read_header, records, uta_to_gta)

# Reconstructed from the handoff's fixed example. No measured bytes are tracked.
GOLDEN = bytes.fromhex(
    '01 00 04 00 08 00 01 00 51 00 00 00 05 00 00 00 '
    '01 00 00 00 3d 00 00 00 00 00 00 00 0c a0 08 ac 25 2a 75 b0')


class MeasuredProfileTests(unittest.TestCase):
    def test_fixed_record(self):
        record, = records(io.BytesIO(GOLDEN))
        self.assertEqual(record.raw, GOLDEN)
        self.assertEqual((record.info_raw, record.tag_raw, record.field_raw,
                          record.seq_raw, record.flags_raw), (0x10008, 0x51, 1, 61, 0))
        hit = decode(record)
        self.assertEqual((hit['gta'], hit['uta'], hit['window16'], hit['window8']),
                         (5, (1, 2, 0), 8, 8))
        self.assertEqual(hit['pixels'], [(0, 37, 168)])
        self.assertEqual((hit['checksum'], hit['checksum_status']), (0x75, 'not_checked'))
        multi = decode_payload((0xa00c, 0xac7d, 0x30a0, 0x30e0, 0xb001))
        self.assertEqual(multi['pixels'], [(0, 32, 194), (0, 32, 195)])
        self.assertEqual(decode_payload((0xe008,))['window8'], 8)

    def test_run540_packet_checksum(self):
        hit, = records(io.BytesIO(GOLDEN))
        self.assertEqual(decode(hit, verify_checksum=True)['checksum_status'], 'verified')
        self.assertEqual(packet_checksum((0xa00c, 0xac7d, 0x30a0, 0x30e0)), 0x01)
        for mask, error in ((1, 'Packet Checksum mismatch'), (0x100, 'TRU status zero')):
            mutated = bytearray(GOLDEN)
            index = len(mutated) - 2 + bool(mask >> 8)
            mutated[index] ^= mask & 255 or mask >> 8
            record, = records(io.BytesIO(mutated))
            with self.assertRaisesRegex(FormatError, error):
                decode(record, verify_checksum=True)

    def test_address_boundaries(self):
        for gta in range(12):
            self.assertEqual(uta_to_gta(*gta_to_uta(gta)), gta)
        for region, (lo, hi) in enumerate(((0, 38), (38, 76), (76, 116), (116, 156))):
            header = 0xac00 | (region << 8)
            packet = decode_payload((0xa000, header, 0, (443 << 6) | (hi - lo - 1), 0xb000))
            self.assertEqual(packet['pixels'], [(region, lo, 0), (region, hi - 1, 443)])
            for bad in (hi - lo, 444 << 6):
                with self.assertRaisesRegex(ValueError, 'bounds'):
                    decode_payload((0xa000, header, bad, 0xb000))
        with self.assertRaises(ValueError):
            gta_to_uta(12)

    def test_exact_json_and_extension(self):
        body = b'{ "a": 1 }'
        fixed = FILE_HEADER.pack(b'MXCRAW01', 2, 49+len(body), 1, len(body),
                                 zlib.crc32(body), 42, bytes(range(16)))
        header = read_header(io.BytesIO(fixed + body + b'x'))
        self.assertEqual(header.raw, fixed + body + b'x')
        self.assertEqual((header.json_bytes, header.extension), (body, b'x'))
        for data, reason in ((fixed[:47], 'truncated_file_header'),
                             (fixed + body[:-1], 'truncated_json'),
                             (fixed + body, 'truncated_header_extension'),
                             (fixed + b' ' * len(body) + b'x', 'json_crc32_mismatch')):
            with self.assertRaisesRegex(FormatError, reason):
                read_header(io.BytesIO(data))

    def test_structural_stop_and_wrapper_mismatch(self):
        for tail, reason in ((b'\x02', 'truncated_record_kind'),
                             (b'\x02\x00', 'unknown_record_kind'),
                             (GOLDEN[:25], 'truncated_data_header'),
                             (GOLDEN[:-1], 'truncated_data_payload')):
            scan = records(io.BytesIO(GOLDEN + tail))
            self.assertEqual(next(scan).raw, GOLDEN)
            with self.assertRaisesRegex(FormatError, reason) as error:
                next(scan)
            self.assertEqual(error.exception.offset, len(GOLDEN))
        data = bytearray(GOLDEN)
        data[4] = 9
        with self.assertRaisesRegex(FormatError, 'wrapper and payload'):
            decode(next(records(io.BytesIO(data))))

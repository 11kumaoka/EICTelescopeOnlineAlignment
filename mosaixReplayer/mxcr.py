"""Read the observed MXCRAW01 v2 DATA subset without changing its bytes."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import struct
from uuid import UUID
import zlib

FILE_HEADER = struct.Struct('<8sHHIIIQ16s')
DATA_HEADER = struct.Struct('<HHIIIIII')
REGION_BOUNDS = (0, 38, 76, 116, 156)


class FormatError(ValueError):
    def __init__(self, offset, reason, *, kind=None):
        self.offset = offset
        self.reason = reason
        self.kind = kind
        super().__init__(f'{reason} at offset {offset:#x}' + ('' if kind is None else f' (kind {kind})'))


@dataclass(frozen=True)
class Header:
    raw: bytes
    json_bytes: bytes
    extension: bytes
    metadata: dict
    flags_raw: int
    timestamp_raw: int
    uuid_raw: bytes


@dataclass(frozen=True)
class Record:
    offset: int
    raw: bytes
    words: tuple
    info_raw: int
    tag_raw: int
    tile_raw: int
    field_raw: int
    seq_raw: int
    flags_raw: int


def read_header(stream):
    fixed = stream.read(FILE_HEADER.size)
    if len(fixed) != FILE_HEADER.size:
        raise FormatError(0, 'truncated_file_header')
    magic, version, total, flags, size, crc, timestamp, uid = FILE_HEADER.unpack(fixed)
    if (magic, version) != (b'MXCRAW01', 2):
        raise FormatError(0, 'unsupported_magic_or_version')
    if total < FILE_HEADER.size + size:
        raise FormatError(0, 'invalid_header_lengths')
    raw_json = stream.read(size)
    if len(raw_json) != size:
        raise FormatError(FILE_HEADER.size, 'truncated_json')
    if zlib.crc32(raw_json) != crc:
        raise FormatError(FILE_HEADER.size, 'json_crc32_mismatch')
    try:
        metadata = json.loads(raw_json.decode('utf-8'))
    except (ValueError, UnicodeError) as error:
        raise FormatError(FILE_HEADER.size, 'invalid_metadata_json') from error
    if not isinstance(metadata, dict):
        raise FormatError(FILE_HEADER.size, 'metadata_is_not_an_object')
    remaining = total - FILE_HEADER.size - size
    extension = stream.read(remaining)
    if len(extension) != remaining:
        raise FormatError(FILE_HEADER.size + size, 'truncated_header_extension')
    return Header(fixed + raw_json + extension, raw_json, extension, metadata, flags, timestamp, uid)


def records(stream):
    while True:
        offset = stream.tell()
        kind_bytes = stream.read(2)
        if not kind_bytes:
            return
        if len(kind_bytes) != 2:
            raise FormatError(offset, 'truncated_record_kind')
        kind = int.from_bytes(kind_bytes, 'little')
        if kind != 1:
            raise FormatError(offset, 'unknown_record_kind', kind=kind)
        wrapper = kind_bytes + stream.read(DATA_HEADER.size - 2)
        if len(wrapper) != DATA_HEADER.size:
            raise FormatError(offset, 'truncated_data_header')
        _, count, *fields = DATA_HEADER.unpack(wrapper)
        payload = stream.read(2 * count)
        if len(payload) != 2 * count:
            raise FormatError(offset, 'truncated_data_payload')
        yield Record(offset, wrapper + payload, struct.unpack(f'<{count}H', payload), *fields)


def gta_to_uta(gta):
    if type(gta) is not int or not 0 <= gta < 12:
        raise ValueError('GTA outside 0–11')
    side, slot = divmod(gta, 6)
    unit, tile = divmod(slot, 3)
    return unit, tile, side


def uta_to_gta(unit, tile, side):
    if not (0 <= unit < 2 and 0 <= tile < 3 and 0 <= side < 2):
        raise ValueError('UTA outside the twelve-tile profile')
    return 6 * side + 3 * unit + tile


def packet_checksum(body_words):
    """Compute the Run 540 hit checksum for a packet with TRU status zero."""
    combined = 0
    for word in body_words:
        combined ^= word
    pairs = combined ^ (combined >> 1)
    return sum(((pairs >> (2 * bit)) & 1) << bit for bit in range(8))


def decode_payload(words):
    if len(words) == 1 and words[0] & 0xf000 == 0xe000:
        return dict(kind='empty', window8=words[0] & 255, tru_status=(words[0] >> 8) & 15,
                    pixels=[])
    if (len(words) < 4 or words[0] & 0xff00 != 0xa000
            or words[-1] & 0xf000 != 0xb000):
        raise ValueError('unsupported chip word sequence')
    addr = words[0] & 255
    uta = (addr >> 3, (addr >> 1) & 3, addr & 1)
    gta = uta_to_gta(*uta)
    pixels = []
    region = window = None
    region_has_hit = False
    for word in words[1:-1]:
        if word & 0xfc00 == 0xac00:
            if region is not None and not region_has_hit:
                raise ValueError('region without DATA')
            region = (word >> 8) & 3
            stamp = word & 255
            if window is not None and window != stamp:
                raise ValueError('region window mismatch')
            window = stamp
            region_has_hit = False
        elif word < 0x8000 and region is not None:
            row, local = divmod(word, 64)
            lo, hi = REGION_BOUNDS[region:region + 2]
            if row >= 444 or local >= hi - lo:
                raise ValueError('pixel outside region bounds')
            pixels.append((region, lo + local, row))
            region_has_hit = True
        else:
            raise ValueError('unexpected chip word')
    if not region_has_hit:
        raise ValueError('region without DATA')
    return dict(kind='hit', gta=gta, uta=uta, window8=window, pixels=pixels,
                tru_status=(words[-1] >> 8) & 15, checksum=words[-1] & 255,
                checksum_status='not_checked')


def decode(record, *, verify_checksum=False):
    try:
        data = decode_payload(record.words)
        window = record.info_raw & 0xffff
        if (record.tag_raw != 16 * record.tile_raw + 1
                or not 0 <= record.tile_raw < 12
                or data.get('gta', record.tile_raw) != record.tile_raw
                or data['window8'] != (window & 255)):
            raise ValueError('wrapper and payload disagree')
        if verify_checksum and data['kind'] == 'hit':
            if data['tru_status'] != 0:
                raise ValueError('Packet Checksum verification requires TRU status zero')
            if data['checksum'] != packet_checksum(record.words[:-1]):
                raise ValueError('Packet Checksum mismatch')
            data['checksum_status'] = 'verified'
    except ValueError as error:
        raise FormatError(record.offset, str(error), kind=1) from error
    return dict(data, gta=record.tile_raw, uta=gta_to_uta(record.tile_raw), window16=window)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--pixel-limit', type=int, default=100)
    parser.add_argument('--verify-checksum', action='store_true')
    args = parser.parse_args()
    if args.pixel_limit < 0:
        parser.error('--pixel-limit must be nonnegative')
    try:
        with args.input.open('rb') as stream:
            header = read_header(stream)
            count = empty = pixel_count = 0
            pixels = []
            for record in records(stream):
                packet = decode(record, verify_checksum=args.verify_checksum)
                count += 1
                empty += packet['kind'] == 'empty'
                hits = packet['pixels']
                pixel_count += len(hits)
                remaining = args.pixel_limit - len(pixels)
                pixels.extend((packet['window16'], packet['gta'], *hit) for hit in hits[:remaining])
            print(json.dumps(dict(metadata=header.metadata, header_bytes=len(header.raw),
                                  json_bytes=len(header.json_bytes), extension_bytes=len(header.extension),
                                  json_crc32=zlib.crc32(header.json_bytes), uuid=str(UUID(bytes=header.uuid_raw)),
                                  timestamp_raw=header.timestamp_raw, records=count, empty=empty,
                                  hit_packets=count-empty, pixel_count=pixel_count, pixels=pixels,
                                  checksum_status=('verified' if count > empty else 'not_applicable')
                                  if args.verify_checksum else 'not_checked',
                                  stop_offset=stream.tell(), stop_reason='eof_at_record_boundary',
                                  hardware_readout_complete='unknown'), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

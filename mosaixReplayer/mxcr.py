"""Decode the observed MXCRAW01 v2 record formats without changing their bytes."""
import argparse
from collections import Counter
from dataclasses import dataclass, replace
from io import BytesIO
import json
from pathlib import Path
import re
from statistics import mean, median
import struct
from uuid import UUID
import zlib

FILE_HEADER = struct.Struct('<8sHHIIIQ16s')
DATA_HEADER = struct.Struct('<HHIIIIII')
TRIGGER_HEADER = struct.Struct('<HHIQI')
HEARTBEAT_HEADER = struct.Struct('<HHIQ')
TILE_TAG_OFFSETS = {'run540': 1, 'plane0-20261217': 0}
WINDOW_MASK = 0xffff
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

    @property
    def configured_tiles(self):
        """Return configured GTA addresses, or None if the metadata omits them."""
        tiles = self.metadata.get('tiles')
        if tiles is None and 'tiles' not in self.metadata:
            return None
        if not isinstance(tiles, list):
            raise FormatError(FILE_HEADER.size, 'invalid tiles metadata')
        result = []
        for value in tiles:
            match = re.fullmatch(r'UTA\[([01]),([012]),([01])\]', value) if isinstance(value, str) else None
            if match is None:
                raise FormatError(FILE_HEADER.size, 'invalid tile address in metadata')
            gta = uta_to_gta(*(int(part) for part in match.groups()))
            if gta in result:
                raise FormatError(FILE_HEADER.size, 'duplicate tile address in metadata')
            result.append(gta)
        return tuple(result)

    def _acquisition_int(self, name):
        acquisition = self.metadata.get('acquisition', {})
        if not isinstance(acquisition, dict):
            raise FormatError(FILE_HEADER.size, 'invalid acquisition metadata')
        value = acquisition.get(name)
        if name in acquisition and (type(value) is not int or value <= 0):
            raise FormatError(FILE_HEADER.size, f'invalid acquisition {name}')
        return value

    @property
    def clock_hz(self):
        return self._acquisition_int('clock_hz')

    @property
    def sync_interval_cycles(self):
        return self._acquisition_int('sync_interval_cycles')

    @property
    def tick_seconds(self):
        clock = self.clock_hz
        return 1 / clock if clock is not None else None

    @property
    def window_seconds(self):
        clock, cycles = self.clock_hz, self.sync_interval_cycles
        return cycles / clock if clock is not None and cycles is not None else None


@dataclass(frozen=True)
class _WrappedRecord:
    offset: int
    raw: bytes
    words: tuple
    info_raw: int
    tag_raw: int
    tile_raw: int
    field_raw: int
    seq_raw: int
    flags_raw: int

    @property
    def window16(self):
        return self.info_raw & WINDOW_MASK


@dataclass(frozen=True)
class Record(_WrappedRecord):
    """DATA wrapper and its undecoded chip words."""
    kind = 1


@dataclass(frozen=True)
class TriggerRecord:
    offset: int
    raw: bytes
    window16: int
    trigger_id: int
    sync_index: int
    sub_window_tick: int
    kind = 2

    @property
    def local_absolute_window(self):
        return self.sync_index - 1


@dataclass(frozen=True)
class HeartbeatRecord:
    offset: int
    raw: bytes
    field16_raw: int
    counter32_raw: int
    sync64_raw: int
    kind = 3


@dataclass(frozen=True)
class ReadoutStatusRecord(_WrappedRecord):
    kind = 4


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
    """Yield DATA records only, with the legacy strict DATA-only contract."""
    yield from _records(stream, data_only=True)


def iter_records(stream):
    """Yield typed records in file order, starting after read_header()."""
    yield from _records(stream, data_only=False)


def iter_triggers(stream):
    """Validate the mixed stream, omitting DATA construction during the sender's boundary scan."""
    for record in _records(stream, data_only=False, skip_data=True):
        if record.kind == 2:
            yield record


def _read_record_bytes(stream, prefix, layout, offset, name, kind):
    raw = prefix + stream.read(layout.size - len(prefix))
    if len(raw) != layout.size:
        raise FormatError(offset, f'truncated_{name}_header', kind=kind)
    return raw


def _records(stream, *, data_only, skip_data=False):
    while True:
        offset = stream.tell()
        kind_bytes = stream.read(2)
        if not kind_bytes:
            return
        if len(kind_bytes) != 2:
            raise FormatError(offset, 'truncated_record_kind')
        kind = int.from_bytes(kind_bytes, 'little')
        if kind not in (1, 2, 3, 4) or (data_only and kind != 1):
            raise FormatError(offset, 'unknown_record_kind', kind=kind)
        if kind == 2:
            raw = _read_record_bytes(stream, kind_bytes, TRIGGER_HEADER, offset, 'trigger', kind)
            record = TriggerRecord(offset, raw, *TRIGGER_HEADER.unpack(raw)[1:])
            if record.sync_index == 0 or record.window16 != record.local_absolute_window & WINDOW_MASK:
                raise FormatError(offset, 'trigger_window_mismatch', kind=kind)
            yield record
            continue
        if kind == 3:
            raw = _read_record_bytes(stream, kind_bytes, HEARTBEAT_HEADER, offset, 'heartbeat', kind)
            yield HeartbeatRecord(offset, raw, *HEARTBEAT_HEADER.unpack(raw)[1:])
            continue

        name = 'data' if kind == 1 else 'readout_status'
        wrapper = _read_record_bytes(stream, kind_bytes, DATA_HEADER, offset, name, kind)
        _, count, *fields = DATA_HEADER.unpack(wrapper)
        payload = stream.read(2 * count)
        if len(payload) != 2 * count:
            raise FormatError(offset, f'truncated_{name}_payload', kind=kind)
        if skip_data and kind == 1:
            continue
        words = struct.unpack(f'<{count}H', payload)
        if kind == 1:
            yield Record(offset, wrapper + payload, words, *fields)
        else:
            record = ReadoutStatusRecord(offset, wrapper + payload, words, *fields)
            if count < 2:
                raise FormatError(offset, 'readout_status_requires_two_window_words', kind=kind)
            payload_window = ((words[0] & 255) << 8) | (words[1] & 255)
            if record.window16 != payload_window:
                raise FormatError(offset, 'readout_status_window_mismatch', kind=kind)
            yield record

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


def decode(record, *, verify_checksum=False, profile='run540'):
    """Decode DATA using the selected tile-tag convention."""
    if not isinstance(record, Record):
        raise TypeError('decode requires a DATA Record')
    if profile not in TILE_TAG_OFFSETS:
        raise ValueError(f'unknown DATA profile: {profile}')
    try:
        data = decode_payload(record.words)
        window = record.window16
        if (record.tag_raw != 16 * record.tile_raw + TILE_TAG_OFFSETS[profile]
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


def _trigger_summary(triggers, header):
    ids = {record.trigger_id for record in triggers}
    windows = Counter(record.local_absolute_window for record in triggers)
    cycles, clock = header.sync_interval_cycles, header.clock_hz
    summary = dict(first_id=min(ids), last_id=max(ids),
                   missing_ids=max(ids) - min(ids) + 1 - len(ids),
                   duplicate_ids=len(triggers) - len(ids),
                   windows_with_multiple_triggers=sum(count > 1 for count in windows.values()),
                   window16_wraps=(max(windows) >> 16) - (min(windows) >> 16),
                   sub_window_tick_min=min(record.sub_window_tick for record in triggers),
                   sub_window_tick_max=max(record.sub_window_tick for record in triggers))
    if cycles is not None and clock is not None and len(triggers) > 1:
        ticks = [record.local_absolute_window * cycles + record.sub_window_tick for record in triggers]
        intervals = [current - previous for previous, current in zip(ticks, ticks[1:])]
        summary.update(interval_mean_us=mean(intervals) * 1e6 / clock,
                       interval_median_us=median(intervals) * 1e6 / clock)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--pixel-limit', type=int, default=100)
    parser.add_argument('--verify-checksum', action='store_true')
    parser.add_argument('--profile', choices=TILE_TAG_OFFSETS, default='run540',
                        help='DATA tile-tag convention (default: run540)')
    args = parser.parse_args()
    if args.pixel_limit < 0:
        parser.error('--pixel-limit must be nonnegative')
    try:
        with args.input.open('rb') as stream:
            header = read_header(stream)
            counts = dict(data=0, trigger=0, heartbeat=0, readout_status=0)
            empty = pixel_count = late_data = 0
            pixels, triggers, heartbeats = [], [], []
            for record in iter_records(stream):
                if isinstance(record, TriggerRecord):
                    counts['trigger'] += 1
                    triggers.append(record)
                    continue
                if isinstance(record, HeartbeatRecord):
                    counts['heartbeat'] += 1
                    heartbeats.append(record.sync64_raw)
                    continue
                if isinstance(record, ReadoutStatusRecord):
                    counts['readout_status'] += 1
                    continue
                packet = decode(record, verify_checksum=args.verify_checksum, profile=args.profile)
                counts['data'] += 1
                if triggers and record.window16 == (triggers[-1].window16 - 1) & WINDOW_MASK:
                    late_data += 1
                empty += packet['kind'] == 'empty'
                hits = packet['pixels']
                pixel_count += len(hits)
                remaining = args.pixel_limit - len(pixels)
                pixels.extend((packet['window16'], packet['gta'], *hit) for hit in hits[:remaining])
            hit_packets = counts['data'] - empty
            print(json.dumps(dict(metadata=header.metadata, header_bytes=len(header.raw),
                                  json_bytes=len(header.json_bytes), extension_bytes=len(header.extension),
                                  json_crc32=zlib.crc32(header.json_bytes), uuid=str(UUID(bytes=header.uuid_raw)),
                                  timestamp_raw=header.timestamp_raw, records=sum(counts.values()),
                                  record_counts=counts, profile=args.profile,
                                  tick_seconds=header.tick_seconds, window_seconds=header.window_seconds,
                                  empty=empty, hit_packets=hit_packets, pixel_count=pixel_count, pixels=pixels,
                                  verified_hit_packets=hit_packets if args.verify_checksum else 0,
                                  triggers=_trigger_summary(triggers, header) if triggers else None,
                                  heartbeat_sync_index_deltas=Counter(
                                      current - previous for previous, current in zip(heartbeats, heartbeats[1:])),
                                  data_one_window_before_latest_trigger=late_data,
                                  checksum_status=('verified' if hit_packets else 'not_applicable')
                                  if args.verify_checksum else 'not_checked',
                                  stop_offset=stream.tell(), stop_reason='eof_at_record_boundary',
                                  hardware_readout_complete='unknown'), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


class MixedStreamDecoder:
    """Incremental v2 Decoder for concatenated bytes from one source."""

    def __init__(self):
        self.buffer = bytearray()
        self.header = None
        self.offset = 0

    def feed(self, data):
        self.buffer.extend(data)
        pos = 0
        if self.header is None:
            if len(self.buffer) < FILE_HEADER.size:
                return
            _, _, size, _, _, _, _, _ = FILE_HEADER.unpack_from(self.buffer)
            if size < FILE_HEADER.size:
                raise FormatError(0, 'invalid_header_lengths')
            if len(self.buffer) < size:
                return
            self.header = read_header(BytesIO(self.buffer[:size]))
            pos = size
        try:
            while len(self.buffer) - pos >= 2:
                kind = struct.unpack_from('<H', self.buffer, pos)[0]
                available = len(self.buffer) - pos
                if kind in (1, 4):
                    if available < DATA_HEADER.size:
                        break
                    _, count = struct.unpack_from('<HH', self.buffer, pos)
                    size = DATA_HEADER.size + 2 * count
                elif kind == 2:
                    size = TRIGGER_HEADER.size
                elif kind == 3:
                    size = HEARTBEAT_HEADER.size
                else:
                    raise FormatError(self.offset + pos, 'unknown_record_kind', kind=kind)
                if available < size:
                    break
                if kind == 1:
                    # DATA has no additional framing checks. Keep the exact bytes
                    # and global offset without re-reading through a temporary stream.
                    raw = bytes(self.buffer[pos:pos + size])
                    fields = DATA_HEADER.unpack_from(raw)[2:]
                    words = struct.unpack_from(f'<{count}H', raw, DATA_HEADER.size)
                    record = Record(self.offset + pos, raw, words, *fields)
                    pos += size
                    yield record
                    continue
                try:
                    record = next(iter_records(BytesIO(self.buffer[pos:pos + size])))
                except FormatError as error:
                    raise FormatError(self.offset + pos, error.reason, kind=kind) from error
                offset = self.offset + pos
                pos += size
                yield replace(record, offset=offset)
        finally:
            del self.buffer[:pos]
            self.offset += pos

    def finish(self):
        if self.header is None or self.buffer:
            raise FormatError(self.offset, 'truncated_mxcr_stream')


if __name__ == '__main__':
    main()

"""Reconstruct TempTF public observations from MXCR and its sync sidecar."""
import argparse
import io
import json
import struct
from pathlib import Path

from research_common import digest, write_json
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA, validate_acquisition

from .mxcr import DATA_HEADER, FILE_HEADER, Record, decode, read_header, records
from .mxcr_export import SYNC_SCHEMA


class MXCRStreamDecoder:
    """Split an arbitrarily chunked MXCR byte stream into validated DATA records."""

    def __init__(self, layer, chip):
        if type(layer) is not int or not 0 <= layer < 6 or not isinstance(chip, str) or not chip:
            raise ValueError('Invalid MXCR source identity')
        self.layer = layer
        self.chip = chip
        self.buffer = bytearray()
        self.header = None

    def feed(self, data, *, decoded=False, sink=None):
        if not isinstance(data, bytes):
            raise TypeError('Expected MXCR bytes')
        self.buffer.extend(data)
        if self.header is None:
            if len(self.buffer) < FILE_HEADER.size:
                return []
            _, _, size, _, _, _, _, _ = FILE_HEADER.unpack_from(self.buffer)
            if size < FILE_HEADER.size:
                raise ValueError('Invalid MXCR header length')
            if len(self.buffer) < size:
                return []
            self.header = read_header(io.BytesIO(self.buffer[:size]))
            source = self.header.metadata.get('source', {})
            if source.get('chip_index') != self.layer or source.get('chip_name') != self.chip:
                raise ValueError(f'layer{self.layer}: MXCR source metadata mismatch')
            del self.buffer[:size]
        result = []
        source = f"layer{self.layer}"
        while len(self.buffer) >= DATA_HEADER.size:
            kind, count, info, tag, tile, field, seq, flags = DATA_HEADER.unpack_from(self.buffer)
            if kind != 1:
                raise ValueError(f'Unsupported MXCR record kind: {kind}')
            size = DATA_HEADER.size + 2 * count
            if len(self.buffer) < size:
                break
            # Empty DATA has no pixel links or hit checksum. Check the same
            # wrapper and low window bits as decode before advancing its ordinal.
            if sink is not None and count == 1:
                word, = struct.unpack_from("<H", self.buffer, DATA_HEADER.size)
                if (word & 0xf000 == 0xe000 and tile < 12 and tag == 16 * tile + 1
                        and word & 255 == info & 255):
                    sink.ordinals[source] += 1
                    del self.buffer[:size]
                    continue
            words = struct.unpack_from(f'<{count}H', self.buffer, DATA_HEADER.size)
            record = Record(0, bytes(self.buffer[:size]), words, info, tag, tile, field, seq, flags)
            packet = decode(record, verify_checksum=True)
            if sink is None:
                result.append(packet if decoded else record)
            else:
                sink.decoded_packet(source, packet)
            del self.buffer[:size]
        return result

    def finish(self):
        if self.header is None or self.buffer:
            raise ValueError(f'layer{self.layer}: truncated MXCR stream')


class SyncDecoder:
    """Join verified MXCR packets with ordered synchronization observations."""

    def __init__(self, sync, *, packet_db=None):
        if sync['schema'] != SYNC_SCHEMA:
            raise ValueError('Unsupported MXCR synchronization sidecar')
        self.settings = {s['source_id']: s for s in validate_acquisition(sync['acquisition'])}
        layers = {f'layer{i}' for i in range(6)}
        if set(self.settings) != layers | {'trigger-board'}:
            raise ValueError('Expected six layers and the trigger board')
        self.inverse = {}
        for name in layers:
            gtas = sync['logical_tile_to_gta'][name]
            if any(type(gta) is not int for gta in gtas) or sorted(gtas) != list(range(12)):
                raise ValueError(f'{name}: invalid tile mapping')
            self.inverse[name] = {gta: tile for tile, gta in enumerate(gtas)}
        self.offsets = dict.fromkeys(self.settings, 0)
        self.sequences = dict.fromkeys(self.settings, 0)
        self.resets = dict.fromkeys(self.settings, 0)
        self.ordinals = dict.fromkeys(layers, 0)
        self.packets = {}
        self.packet_db = packet_db
        if packet_db is not None:
            packet_db.execute("""CREATE TABLE pixels(source, ordinal, pixel, gta, window, x, z,
                                  PRIMARY KEY(source,ordinal,pixel)) WITHOUT ROWID""")

    def packet(self, source, record):
        """Accept the next MXCR DATA record from a layer."""
        self.decoded_packet(source, decode(record, verify_checksum=True))

    def decoded_packet(self, source, decoded):
        """Consume an already verified packet from MXCRStreamDecoder."""
        if source not in self.ordinals:
            raise ValueError(f'Invalid MXCR source: {source}')
        ordinal = self.ordinals[source]
        self.ordinals[source] += 1
        for index, (_, column, row) in enumerate(decoded['pixels']):
            value = decoded['gta'], decoded['window16'], column, row
            # Most links follow their packet immediately. Keep a fixed number
            # of pixels in memory and spill additional pending links to disk.
            if self.packet_db is None or len(self.packets) < 256:
                self.packets[source, ordinal, index] = value
            else:
                self.packet_db.execute("INSERT INTO pixels VALUES (?,?,?,?,?,?,?)",
                                       (source, ordinal, index, *value))

    def observation(self, observation):
        """Normalize one sidecar row; referenced packets must have arrived first."""
        row = observation.copy()
        source = row['source_id']
        if source not in self.settings:
            raise ValueError(f'Invalid synchronization source: {source}')
        counter = row['clock_counter']
        modulus = 2 ** self.settings[source]['timestamp_counter_bits']
        if (row['sequence'] != self.sequences[source] or row['schema'] != MOSAIX_OBSERVATION_SCHEMA
                or type(counter) is not int or not 0 <= counter < modulus):
            raise ValueError(f'{source}: invalid synchronization observation')
        self.sequences[source] += 1
        if row['kind'] == 'counter_reset':
            before = row['previous_clock_counter']
            if type(before) is not int or not 0 <= before < modulus:
                raise ValueError(f'{source}: invalid pre-reset counter')
            self.offsets[source] += before - counter
            self.resets[source] += 1
            return None
        row['clock_counter'] = (counter + self.offsets[source]) % modulus
        row['sequence'] -= self.resets[source]
        if row['kind'] == 'pixel_data':
            key = source, row.pop('packet'), row.pop('pixel')
            value = self.packets.pop(key, None)
            if value is None and self.packet_db is not None:
                value = self.packet_db.execute(
                    "SELECT gta,window,x,z FROM pixels WHERE source=? AND ordinal=? AND pixel=?", key).fetchone()
                self.packet_db.execute("DELETE FROM pixels WHERE source=? AND ordinal=? AND pixel=?", key)
            if value is None:
                raise ValueError(f'{source}: missing or repeated MXCR pixel link')
            gta, window, column, pixel_row = value
            mask = (1 << min(16, self.settings[source]['window_counter_bits'])) - 1
            if (window & mask) != (row['local_sync_count'] & mask):
                raise ValueError(f'{source}: MXCR window counter mismatch')
            row.update(tile=self.inverse[source][gta], pixel_x=column, pixel_z=pixel_row)
        return row

    def finish(self):
        if self.packets or (self.packet_db is not None and
                            self.packet_db.execute("SELECT 1 FROM pixels LIMIT 1").fetchone()):
            raise ValueError('MXCR pixels without synchronization observations')


def builder_rows(directory):
    manifest = json.loads((directory / 'manifest.json').read_text())
    sync = manifest['sync']
    if sync['schema'] != SYNC_SCHEMA or sync['file'] != 'sync-observations.jsonl':
        raise ValueError('Unsupported MXCR synchronization sidecar')
    decoder = SyncDecoder(sync)
    path = directory / sync['file']
    if digest(path) != sync['sha256']:
        raise ValueError('Synchronization sidecar digest mismatch')
    if [item['layer'] for item in manifest['sources']] != list(range(6)):
        raise ValueError('Invalid MXCR source roster')
    for item in manifest['sources']:
        name = f"layer{item['layer']}"
        file = directory / f'{name}.mxcr'
        if item['file'] != file.name or digest(file) != item['sha256']:
            raise ValueError(f'{name}: MXCR digest or filename mismatch')
        with file.open('rb') as stream:
            meta = read_header(stream).metadata['source']
            if meta['chip_index'] != item['layer'] or meta['chip_name'] != item['chip']:
                raise ValueError(f'{name}: MXCR source metadata mismatch')
            for record in records(stream):
                decoder.packet(name, record)
    with path.open() as stream:
        for line in stream:
            row = decoder.observation(json.loads(line))
            if row is not None:
                yield row
    decoder.finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    with (args.output / 'observations.jsonl').open('x') as stream:
        for row in builder_rows(args.input):
            print(json.dumps(row), file=stream)
    manifest = json.loads((args.input / 'manifest.json').read_text())
    write_json(args.output / 'acquisition.json', manifest['sync']['acquisition'])


if __name__ == '__main__':
    main()

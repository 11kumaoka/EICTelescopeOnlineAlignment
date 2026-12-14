"""Reconstruct TempTF public observations from MXCR and its sync sidecar."""
import argparse
import json
from pathlib import Path

from research_common import digest, write_json
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA, validate_acquisition

from .mxcr import decode, read_header, records
from .mxcr_export import SYNC_SCHEMA


def builder_rows(directory):
    manifest = json.loads((directory / 'manifest.json').read_text())
    sync = manifest['sync']
    if sync['schema'] != SYNC_SCHEMA or sync['file'] != 'sync-observations.jsonl':
        raise ValueError('Unsupported MXCR synchronization sidecar')
    settings = {s['source_id']: s for s in validate_acquisition(sync['acquisition'])}
    layers = {f'layer{i}' for i in range(6)}
    if set(settings) != layers | {'trigger-board'}:
        raise ValueError('Expected six layers and the trigger board')
    path = directory / sync['file']
    if digest(path) != sync['sha256']:
        raise ValueError('Synchronization sidecar digest mismatch')
    packets = {}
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
            for ordinal, record in enumerate(records(stream)):
                decoded = decode(record, verify_checksum=True)
                for index, (_, column, row) in enumerate(decoded['pixels']):
                    packets[name, ordinal, index] = decoded['gta'], decoded['window16'], column, row

    mapping = manifest['sync']['logical_tile_to_gta']
    inverse = {}
    for name in layers:
        gtas = mapping[name]
        if sorted(gtas) != list(range(12)):
            raise ValueError(f'{name}: invalid tile mapping')
        inverse[name] = {gta: tile for tile, gta in enumerate(gtas)}
    offsets = dict.fromkeys(settings, 0)
    sequences = dict.fromkeys(settings, 0)
    resets = dict.fromkeys(settings, 0)
    with path.open() as stream:
        for line in stream:
            row = json.loads(line)
            source = row['source_id']
            counter = row['clock_counter']
            modulus = 2 ** settings[source]['timestamp_counter_bits']
            if (row['sequence'] != sequences[source] or row['schema'] != MOSAIX_OBSERVATION_SCHEMA
                    or type(counter) is not int or not 0 <= counter < modulus):
                raise ValueError(f'{source}: invalid synchronization observation')
            sequences[source] += 1
            if row['kind'] == 'counter_reset':
                before = row['previous_clock_counter']
                if type(before) is not int or not 0 <= before < modulus:
                    raise ValueError(f'{source}: invalid pre-reset counter')
                offsets[source] += before - counter
                resets[source] += 1
                continue
            row['clock_counter'] = (counter + offsets[source]) % modulus
            row['sequence'] -= resets[source]
            if row['kind'] == 'pixel_data':
                key = source, row.pop('packet'), row.pop('pixel')
                if key not in packets:
                    raise ValueError(f'{source}: missing or repeated MXCR pixel link')
                gta, window, column, pixel_row = packets.pop(key)
                mask = (1 << min(16, settings[source]['window_counter_bits'])) - 1
                if (window & mask) != (row['local_sync_count'] & mask):
                    raise ValueError(f'{source}: MXCR window counter mismatch')
                row.update(tile=inverse[source][gta], pixel_x=column, pixel_z=pixel_row)
            yield row
    if packets:
        raise ValueError('MXCR pixels without synchronization observations')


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

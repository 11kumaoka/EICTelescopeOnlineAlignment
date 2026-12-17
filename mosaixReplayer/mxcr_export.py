"""Export closed response windows as six simulation MXCR DATA streams."""
from contextlib import closing
import argparse
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import time
from uuid import uuid4
import zlib

from geometry.mosaix import decode as decode_cell
from research_common import digest, write_json
from simulation.timeframe_export import (MOSAIX_OBSERVATION_COLUMNS, MOSAIX_OBSERVATION_SCHEMA,
                                         OBSERVATION_COLUMNS, observation_rows)
from simulation.timeframe_response import EMITTED, SIGNAL_COLUMNS, WINDOW_COLUMNS
from simulation.timeframe_root import read_columns, read_timeframes
from simulation.timeframe_timing import TimingPlan

from .mxcr import DATA_HEADER, FILE_HEADER, REGION_BOUNDS, gta_to_uta, packet_checksum

SYNC_SCHEMA = 'mosaix-mxcr-sync-v1'
PROFILE = 'mosaix-mxcr-simulation-v1'


def hit_body(gta, window, pixels):
    unit, tile, side = gta_to_uta(gta)
    body = [0xa000 | (unit << 3) | (tile << 1) | side]
    last = previous_region = None
    for column, row in sorted(pixels):
        if not 0 <= column < 156 or not 0 <= row < 444:
            raise ValueError('Pixel address outside chip bounds')
        if last == (column, row):
            raise ValueError('Duplicate integrated pixel')
        last = column, row
        region = next(i for i, high in enumerate(REGION_BOUNDS[1:]) if column < high)
        if region != previous_region:
            body.append(0xac00 | (region << 8) | (window & 255))
            previous_region = region
        body.append((row << 6) | (column - REGION_BOUNDS[region]))
    return body


def data_record(gta, window, seq, pixels, profile, *, tag_offset=1):
    gta_to_uta(gta)
    if pixels:
        body = hit_body(gta, window, pixels)
        if len(body) >= 65535:
            raise ValueError('Hit packet exceeds the DATA word-count field')
        words = [*body, 0xb000 | packet_checksum(body)]
    else:
        words = [0xe000 | (window & 255)]
    return wrapped_record(1, gta, window, seq, words, profile, tag_offset=tag_offset)


def wrapped_record(kind, gta, window, seq, words, profile, *, tag_offset):
    return DATA_HEADER.pack(kind, len(words), (profile['info_high'] << 16) | (window & 65535),
                            16 * gta + tag_offset, gta, profile['field'],
                            seq % profile['sequence_modulus'], profile['flags']
                            ) + struct.pack(f'<{len(words)}H', *words)


def header(metadata):
    uid = uuid4()
    data = json.dumps(dict(metadata, stream_id=str(uid)), sort_keys=True, separators=(',', ':')).encode()
    size = FILE_HEADER.size + len(data)
    if size >= 65536:
        raise ValueError('Metadata exceeds header length field')
    return FILE_HEADER.pack(b'MXCRAW01', 2, size, 1, len(data), zlib.crc32(data),
                            time.time_ns(), uid.bytes) + data


def read_profile(path, *, schema=PROFILE):
    profile = json.loads(path.read_text())
    if profile['schema'] != schema or profile['assumed_configuration'] is not True:
        raise ValueError('Expected explicit simulated MXCR profile')
    for key, lower, upper in (('info_high', 0, 65535), ('field', 0, 2**32-1),
                              ('flags', 0, 2**32-1), ('sequence_modulus', 1, 2**32)):
        if type(profile[key]) is not int or not lower <= profile[key] <= upper:
            raise ValueError(f'Invalid wrapper setting {key}')
    layers = profile['layers']
    if [row['layer'] for row in layers] != list(range(6)):
        raise ValueError('Expected layers 0–5 in order')
    chips = set()
    for row in layers:
        chip, mapping = row['chip'], row['logical_tile_to_gta']
        if (not isinstance(chip, str) or not chip or chip in chips
                or any(type(gta) is not int for gta in mapping) or sorted(mapping) != list(range(12))):
            raise ValueError('Expected unique simulated chips and a twelve-tile permutation')
        chips.add(chip)
    return profile


def collect_hits(database, columns, slots):
    for frame in columns:
        windows = zip(*(frame[key] for key in WINDOW_COLUMNS))
        windows = list(windows)
        for index, cell, _, disposition, sequence in zip(*(frame[key] for key in SIGNAL_COLUMNS)):
            if disposition != EMITTED:
                continue
            slot, window, start, end, flags = windows[index]
            layer, tile, column, row = decode_cell(cell)
            if flags or slots[slot]['source_id'] != f'layer{layer}':
                raise ValueError('Emitted signal disagrees with its physical window')
            database.execute('INSERT INTO hits VALUES (?,?,?,?,?,?,?,?)',
                             (layer, window, start, end, tile, column, row, f'{sequence:020d}'))



def write_sync(database, input_path, acquisition, path, reset_counts):
    sources = acquisition['sources']
    # The public decoder requires the schedule column in its shape. Supply zeros
    # locally so this export never reads actual sender times.
    declared = OBSERVATION_COLUMNS | {'ObsTile': MOSAIX_OBSERVATION_COLUMNS['ObsTile']}
    for frame in read_columns(input_path, declared):
        frame['ObsScheduledPs'] = [0] * len(frame['ObsKind'])
        for slot, row, _ in observation_rows(frame, sources):
            key = f"{row['sequence']:020d}"
            if row['kind'] == 'counter_reset':
                reset_counts[row['source_id']] -= 1
            if row['kind'] == 'pixel_data':
                link = database.execute(
                    'SELECT packet,pixel,tile,col,row FROM links WHERE layer=? AND sequence=?',
                    (int(row['source_id'][5:]), key)).fetchone()
                expected = tuple(row.pop(k) for k in ('tile', 'pixel_x', 'pixel_z'))
                if link is None or link[2:] != expected:
                    raise ValueError('MXCR pixel link disagrees with response observation')
                row['packet'], row['pixel'] = link[:2]
                database.execute('DELETE FROM links WHERE layer=? AND sequence=?',
                                 (int(row['source_id'][5:]), key))
            database.execute('INSERT INTO observations VALUES (?,?,?)', (slot, key, json.dumps(row)))
    if any(reset_counts.values()):
        raise ValueError('ROOT lacks the configured reset observations; rerun the MOSAIX response')
    if database.execute('SELECT 1 FROM links LIMIT 1').fetchone():
        raise ValueError('An MXCR pixel had no response observation')
    with path.open('x') as stream:
        previous_slot = None
        for slot, key, row in database.execute('SELECT * FROM observations ORDER BY slot,sequence'):
            sequence = 0 if slot != previous_slot else sequence + 1
            if int(key) != sequence:
                raise ValueError('Invalid response observation sequence')
            previous_slot = slot
            print(row, file=stream)


def response_plan(input_path, timing_path):
    metadata, _ = read_timeframes(input_path)
    response = metadata['response']
    if (response.get('profile') != MOSAIX_OBSERVATION_SCHEMA
            or response['timing_configuration_sha256'] != digest(timing_path)):
        raise ValueError('Expected a MOSAIX response ROOT bound to this timing configuration')
    timing = json.loads(timing_path.read_text())
    plan = TimingPlan(timing, stop_ps=metadata['run_duration_ps'])
    if set(plan.sensor_ids) != {f'layer{i}' for i in range(6)}:
        raise ValueError('Expected six MOSAIX sensor clocks')
    return metadata, timing, plan


def load_hits(db, input_path, plan):
    db.execute('CREATE TABLE hits (layer, window, start, end, tile, col, row, sequence, '
               'PRIMARY KEY(layer,window,tile,col,row)) WITHOUT ROWID')
    collect_hits(db, read_columns(input_path, WINDOW_COLUMNS | SIGNAL_COLUMNS),
                 plan.acquisition_config()['sources'])


def window_hits(db, layer, window):
    pixels = {}
    for start, end, tile, col, row, obs_sequence in db.execute(
            'SELECT start,end,tile,col,row,sequence FROM hits WHERE layer=? AND window=?',
            (layer, window.index)):
        if (start, end) != (window.start_ps, window.end_ps):
            raise ValueError('Signal window does not match timing profile')
        pixels.setdefault(tile, []).append((col, row, obs_sequence))
    return pixels


def export(input_path, timing_path, profile_path, output):
    profile = read_profile(profile_path)
    metadata, timing, plan = response_plan(input_path, timing_path)
    output.mkdir(parents=True)
    schedule = output / 'sender-schedule'
    schedule.mkdir()
    entries = []
    completed = []
    with TemporaryDirectory(dir=output) as work, closing(sqlite3.connect(Path(work) / 'hits.db')) as db:
        load_hits(db, input_path, plan)
        db.execute('CREATE TABLE links (layer,sequence,packet,pixel,tile,col,row, PRIMARY KEY(layer,sequence))')
        db.execute('CREATE TABLE observations (slot,sequence,record, PRIMARY KEY(slot,sequence))')
        expected_pixels, = db.execute('SELECT COUNT(*) FROM hits').fetchone()
        written_pixels = 0
        for layer, spec in enumerate(profile['layers']):
            source = f'layer{layer}'
            clock = next(item for item in timing['sensors'] if item['source_id'] == source)
            temp_file = output / f'{source}.mxcr.part'
            index = schedule / f'{source}.jsonl'
            with temp_file.open('xb') as stream, index.open('x') as index_stream:
                def put(payload, when):
                    print(json.dumps(dict(offset=stream.tell(), length=len(payload),
                                          scheduled_ps=when)), file=index_stream)
                    stream.write(payload)

                put(header(dict(schema='mxcr-metadata-v1', data_record_flags_version=1,
                                software={'simulation_encoder': PROFILE},
                                source={'chip_name': spec['chip'], 'chip_index': layer},
                                acquisition={'clock_hz': clock['nominal_hz'], 'mode': 'payload',
                                             'trigger_mode': 'CONTINUOUS',
                                             'sync_interval_cycles': clock['sync_period_ticks']},
                                tiles=[f'UTA[{u},{t},{s}]' for u, t, s in map(gta_to_uta, range(12))])), 0)
                when = sequence = 0
                while when < plan.stop_ps:
                    window = plan.window_for(source, when)
                    when = window.end_ps
                    if window.partial_at_start or window.partial_at_end:
                        continue
                    pixels = window_hits(db, layer, window)
                    for logical, gta in enumerate(spec['logical_tile_to_gta']):
                        tile_pixels = sorted(pixels.get(logical, ()))
                        put(data_record(gta, window.index, sequence,
                                        [(col, row) for col, row, _ in tile_pixels], profile), when)
                        for pixel, (col, row, obs_sequence) in enumerate(tile_pixels):
                            db.execute('INSERT INTO links VALUES (?,?,?,?,?,?,?)',
                                       (layer, obs_sequence, sequence, pixel, logical, col, row))
                        written_pixels += len(tile_pixels)
                        sequence += 1
                size = stream.tell()
            target = output / f'{source}.mxcr'
            completed.append((temp_file, target))
            entries.append(dict(layer=layer, chip=spec['chip'], file=target.name, bytes=size,
                                records=sequence, sha256=digest(temp_file),
                                index=str(index.relative_to(output)), index_sha256=digest(index)))
        if written_pixels != expected_pixels:
            raise ValueError('Some emitted pixels were outside the exported complete windows')
        sync = output / 'sync-observations.jsonl'
        acquisition = plan.acquisition_config()
        write_sync(db, input_path, acquisition, sync, {
            item['source_id']: len(item.get('counter_resets', ()))
            for item in [timing['board'], *timing['sensors']]
        })
    for temp_file, target in completed:
        temp_file.rename(target)
    write_json(output / 'manifest.json', dict(schema=PROFILE, sources=entries,
                   sync={'schema': SYNC_SCHEMA, 'file': sync.name, 'sha256': digest(sync),
                         'acquisition': acquisition,
                         'logical_tile_to_gta': {f"layer{row['layer']}": row['logical_tile_to_gta']
                                                 for row in profile['layers']}},
                   duration_ps=plan.stop_ps, geometry_sha256=metadata['geometry']['sha256'],
                   timing_sha256=digest(timing_path), profile_sha256=digest(profile_path),
                   input_sha256=digest(input_path), hardware_compatibility='unverified'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('input', 'timing', 'profile', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    args = parser.parse_args()
    try:
        export(args.input, args.timing, args.profile, args.output)
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

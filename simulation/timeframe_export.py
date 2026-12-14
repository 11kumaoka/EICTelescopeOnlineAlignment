"""Export model observations in source sequence order, using only public columns."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from research_common import REPO, digest, write_json
from geometry.mosaix.cellid import TILES, COLUMNS, ROWS


ACQUISITION_SCHEMA = 'simulation-timing-acquisition-v1'
OBSERVATION_SCHEMA = 'simulation-timeframe-observation-v1'
EXPORT_SCHEMA = 'simulation-timeframe-observation-export-v1'
MOSAIX_OBSERVATION_SCHEMA = 'simulation-mosaix-observation-v1'
MOSAIX_EXPORT_SCHEMA = 'simulation-mosaix-observation-export-v1'
MOSAIX_OBSERVATION_COLUMNS = {'ObsTile': 'u32', 'ObsScheduledPs': 'i64'}


# Discriminant meanings are fixed by this schema. Unused payload columns are zero
# on disk and omitted from JSON. A counter whose actual value is zero is valid.
BASE = {'ObsSource': 'u32', 'ObsSequence': 'u64', 'ObsKind': 'u32',
        'ObsClockCounter': 'u64'}
PAYLOAD = {
    'ObsPeriodicId': ('periodic_id', 'u64', 'periodic_counter_bits'),
    'ObsLocalTriggerCount': ('local_trigger_count', 'u64', 'trigger_counter_bits'),
    'ObsLocalSyncCount': ('local_sync_count', 'u64', 'window_counter_bits'),
    'ObsPhysicsCount': ('physics_count', 'u64', 'physics_counter_bits'),
    'ObsPattern': ('pattern', 'u64', None),
    'ObsPixelX': ('pixel_x', 'i32', None),
    'ObsPixelZ': ('pixel_z', 'i32', None),
    'ObsSignal': ('signal', 'u64', None),
}
OBSERVATION_COLUMNS = BASE | {column: type_code for column, (_, type_code, _) in PAYLOAD.items()}
KINDS = {
    1: ('board', 'periodic_trigger', ('ObsPeriodicId',)),
    2: ('sensor', 'periodic_trigger', ('ObsLocalTriggerCount',)),
    3: ('sensor', 'sync_boundary', ('ObsLocalSyncCount',)),
    4: ('board', 'physics_trigger', ('ObsPhysicsCount', 'ObsPattern')),
    5: ('sensor', 'pixel_data', ('ObsLocalSyncCount', 'ObsLocalTriggerCount',
                                 'ObsPixelX', 'ObsPixelZ', 'ObsSignal')),
    6: ('board', 'counter_reset', ('ObsPattern',)),
    7: ('sensor', 'counter_reset', ('ObsPattern',)),
}
KIND_IDS = {(scope, kind): code for code, (scope, kind, _) in KINDS.items()}


def integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'{name} must be an integer in [{minimum}, {maximum}]')
    return value


def validate_acquisition(config):
    """Validate exact public config, rejecting extra keys even under sources."""
    if (not isinstance(config, dict) or config.keys() != {'schema', 'sources'}
            or config['schema'] != ACQUISITION_SCHEMA or not isinstance(config['sources'], list)
            or len(config['sources']) < 2):
        raise ValueError('Expected public acquisition schema with a board and at least one sensor')
    common = {'source_id', 'kind', 'nominal_hz', 'timestamp_counter_bits'}
    source_ids = set()
    for index, source in enumerate(config['sources']):
        expected_kind = 'board' if index == 0 else 'sensor'
        extra = ({'period_ticks', 'periodic_counter_bits', 'physics_counter_bits'} if index == 0
                 else {'sync_period_ticks', 'window_counter_bits', 'trigger_counter_bits'})
        if (not isinstance(source, dict) or source.keys() != common | extra
                or source['kind'] != expected_kind):
            raise ValueError(f'Invalid public settings for {expected_kind} source {index}')
        name = source['source_id']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', name) or name in source_ids:
            raise ValueError(f'Invalid or duplicate public source ID {name!r}')
        source_ids.add(name)
        for key in (common | extra) - {'source_id', 'kind'}:
            integer(source[key], key, 1, 64 if key.endswith('_bits') else 2**64 - 1)
    return config['sources']


def _payload_value(value, column, source):
    _, type_code, width_key = PAYLOAD[column]
    if width_key is None and type_code == 'i32':
        return integer(value, column, -2**31, 2**31 - 1)
    return integer(value, column, 0, 2**(source[width_key] if width_key is not None else 64) - 1)


def append_observation(columns, sources, slots, record, scheduled_ps=None):
    """Encode a timing or pixel observation to the exact ROOT column allowlist."""
    slot = slots[record['source_id']]
    source = sources[slot]
    kind_id = KIND_IDS[(source['kind'], record['kind'])]
    fields = KINDS[kind_id][2]
    values = {'ObsSource': slot,
              'ObsSequence': integer(record['sequence'], 'sequence', 0, 2**64 - 1),
              'ObsKind': kind_id,
              'ObsClockCounter': integer(record['clock_counter'], 'clock_counter', 0,
                                         2**source['timestamp_counter_bits'] - 1)}
    for column in fields:
        if record['kind'] == 'counter_reset':
            if 'ObsTile' not in columns:
                raise ValueError('Reset observations require MOSAIX columns')
            values[column] = integer(record['previous_clock_counter'], column, 0,
                                     2**source['timestamp_counter_bits'] - 1)
        else:
            values[column] = _payload_value(record[PAYLOAD[column][0]], column, source)
    for column in OBSERVATION_COLUMNS:
        columns[column].append(values.get(column, 0))
    if 'ObsTile' in columns:
        tile = integer(record['tile'], 'tile', 0, TILES - 1) if kind_id == 5 else 0
        columns['ObsTile'].append(tile)
        columns['ObsScheduledPs'].append(integer(scheduled_ps, 'scheduled_ps', 0, 2**63 - 1))


def observation_rows(columns, sources):
    """Decode validated public rows only. This function receives no ROOT metadata."""
    mosaix = 'ObsTile' in columns
    declared = OBSERVATION_COLUMNS | (MOSAIX_OBSERVATION_COLUMNS if mosaix else {})
    if set(columns) != set(declared) or len({len(values) for values in columns.values()}) != 1:
        raise ValueError('Public observation columns must have the same length and exact schema')
    for values in zip(*(columns[column] for column in declared)):
        row = dict(zip(declared, values))
        slot = integer(row['ObsSource'], 'ObsSource', 0, len(sources) - 1)
        source = sources[slot]
        code = integer(row['ObsKind'], 'ObsKind', 1, len(KINDS))
        kind_scope, kind, active = KINDS[code]
        if kind_scope != source['kind'] or any(row[column] != 0 for column in PAYLOAD if column not in active):
            raise ValueError('Observation kind does not match source or has a nonzero unused field')
        record = {
            'schema': MOSAIX_OBSERVATION_SCHEMA if mosaix else OBSERVATION_SCHEMA, 'source_id': source['source_id'], 'kind': kind,
            'sequence': integer(row['ObsSequence'], 'sequence', 0, 2**64 - 1),
            'clock_counter': integer(row['ObsClockCounter'], 'clock_counter', 0,
                                     2**source['timestamp_counter_bits'] - 1),
        }
        for column in active:
            if kind == 'counter_reset':
                if not mosaix:
                    raise ValueError('Reset observations require MOSAIX columns')
                record['previous_clock_counter'] = integer(row[column], column, 0,
                                                           2**source['timestamp_counter_bits'] - 1)
            else:
                record[PAYLOAD[column][0]] = _payload_value(row[column], column, source)
        if mosaix:
            if code == 5:
                record['tile'] = integer(row['ObsTile'], 'tile', 0, TILES - 1)
                integer(record['pixel_x'], 'column', 0, COLUMNS - 1)
                integer(record['pixel_z'], 'row', 0, ROWS - 1)
            elif row['ObsTile'] != 0:
                raise ValueError('Timing observations cannot carry a tile')
            yield slot, record, integer(row['ObsScheduledPs'], 'scheduled_ps', 0, 2**63 - 1)
        else:
            yield slot, record


def export_observations(frames, acquisition, output, *, mosaix=None):
    """Produce one JSONL per source, with unrestricted reordering on disk."""
    sources = validate_acquisition(acquisition)
    output.mkdir(parents=True)
    observed = output / 'observed'
    observed.mkdir()
    files = {source['source_id']: f'observed/{source["source_id"]}.jsonl' for source in sources}
    counts = {}
    if mosaix is not None:
        if set(files) != {'trigger-board', *(f'layer{i}' for i in range(6))}:
            raise ValueError('Expected the MOSAIX six-layer source roster')
        schedule_dir = output / 'sender-schedule'
        schedule_dir.mkdir()
        duration = integer(mosaix['duration_ps'], 'duration_ps', 1, 2**63 - 1)
    schedules = {}
    # SQLite keeps the reorder buffer on disk even for very long runs. A 20-digit
    # key sorts the full uint64 domain without SQLite's signed integer conversion.
    with TemporaryDirectory(dir=output, prefix='.sequence-') as temporary:
        with closing(sqlite3.connect(Path(temporary) / 'records.sqlite')) as connection:
            connection.execute('CREATE TABLE records (source INTEGER, sequence TEXT, record TEXT, '
                               'scheduled_ps INTEGER, PRIMARY KEY(source, sequence)) WITHOUT ROWID')
            for columns in frames:
                if ('ObsTile' in columns) != (mosaix is not None):
                    raise ValueError('Observation columns disagree with export profile')
                rows = observation_rows(columns, sources)
                try:
                    connection.executemany('INSERT INTO records VALUES (?, ?, ?, ?)', (
                        (slot, f'{record["sequence"]:020d}', json.dumps(record, sort_keys=True),
                         schedule[0] if schedule else None)
                        for slot, record, *schedule in rows))
                except sqlite3.IntegrityError as error:
                    raise ValueError('Duplicate observation source sequence') from error
            connection.commit()
            for slot, source in enumerate(sources):
                name = source['source_id']
                count = 0
                with ExitStack() as stack:
                    stream = stack.enter_context((output / files[name]).open('x'))
                    if mosaix is not None:
                        schedule_path = schedule_dir / f'{name}.jsonl'
                        sender = stack.enter_context(schedule_path.open('x'))
                    last = 0
                    for sequence, record, when in connection.execute(
                            'SELECT sequence, record, scheduled_ps FROM records '
                            'WHERE source = ? ORDER BY sequence', (slot,)):
                        if int(sequence) != count:
                            raise ValueError(f'Noncontiguous observation sequence for {name} at {count}')
                        stream.write(record + '\n')
                        if mosaix is not None:
                            if not last <= when <= duration:
                                raise ValueError(f'Invalid sender time for {name} at {count}')
                            sender.write(json.dumps({'sequence': count, 'scheduled_ps': when}) + '\n')
                            last = when
                        count += 1
                if mosaix is not None:
                    schedules[name] = {'schedule_sha256': digest(schedule_path),
                                       'observation_sha256': digest(output / files[name])}
                counts[name] = count
    manifest = {'schema': EXPORT_SCHEMA, 'acquisition': acquisition,
                'observation_files': files, 'observation_counts': counts,
                'pixel_signal_unit': 'integer eV equivalent of deposited-energy sum'}
    if mosaix is not None:
        write_json(schedule_dir / 'manifest.json', {'duration_ps': duration, 'sources': schedules})
        manifest.update(schema=MOSAIX_EXPORT_SCHEMA, geometry_sha256=mosaix['geometry_sha256'],
                        pixel_address='source=layer, tile, pixel_x=column, pixel_z=row',
                        sender_schedule_sha256=digest(schedule_dir / 'manifest.json'))
    write_json(output / 'manifest.json', manifest)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path, help='Digitized timeframe ROOT')
    parser.add_argument('--acquisition', required=True, type=Path, help='Public acquisition.json')
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--mosaix', action='store_true', help='Export MOSAIX and its sender-only schedule')
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output == REPO / 'result' or not output.is_relative_to(REPO / 'result'):
        parser.error('--output-dir must be a fresh child of result/')
    from simulation.timeframe_root import read_columns
    try:
        acquisition = json.loads(args.acquisition.read_text())
        declared = OBSERVATION_COLUMNS
        mosaix = None
        if args.mosaix:
            from simulation.timeframe_root import read_timeframes
            metadata, _ = read_timeframes(args.input)
            if (metadata.get('response', {}).get('profile') != MOSAIX_OBSERVATION_SCHEMA
                    or metadata['response']['acquisition_sha256'] != digest(args.acquisition)):
                raise ValueError('Expected MOSAIX response ROOT and its bound acquisition file')
            declared = declared | MOSAIX_OBSERVATION_COLUMNS
            mosaix = {'duration_ps': metadata['run_duration_ps'],
                      'geometry_sha256': metadata['geometry']['sha256']}
        counts = export_observations(read_columns(args.input, declared), acquisition, output, mosaix=mosaix)
    except (ValueError, OSError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Exported observation counts: {counts}')


if __name__ == '__main__':
    main()

"""Generate six simulation MXCR streams with in-band synchronization records."""

import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from heapq import heappop, heappush, merge
from itertools import count
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory

from research_common import digest, write_json

from .mxcr import HEARTBEAT_HEADER, TILE_TAG_OFFSETS, TRIGGER_HEADER, WINDOW_MASK, gta_to_uta
from .mxcr_export import (data_record, header, load_hits, read_profile, response_plan,
                          window_hits, wrapped_record)

PROFILE = 'mosaix-mxcr-mixed-simulation-v1'
DECODER_PROFILE = 'plane0-20261217'
TAG_OFFSET = TILE_TAG_OFFSETS[DECODER_PROFILE]
KIND_NAMES = ('data', 'trigger', 'heartbeat', 'readout_status')


def _integers(values, size, lower, upper, name):
    if (not isinstance(values, list) or len(values) != size
            or any(type(value) is not int or not lower <= value <= upper for value in values)):
        raise ValueError(f'Expected {name} to contain {size} integers in {lower}..{upper}')


def read_mixed_profile(path):
    profile = read_profile(path, schema=PROFILE)
    _integers(profile['data_delay_ps_by_gta'], 12, 0, 2**63 - 1, 'data delays by GTA')
    _integers(profile['readout_status_word_high_bytes'], 2, 0, 255, 'status upper bytes')
    _integers([profile['heartbeat_field16']], 1, 0, 65535, 'heartbeat raw field')
    _integers([profile['heartbeat_interval_ps'], profile['readout_status_interval_windows']],
              2, 1, 2**63 - 1, 'heartbeat and readout status intervals')
    _integers([layer['initial_window'] for layer in profile['layers']],
              6, 0, 2**64 - 2, 'initial local windows')
    if type(profile['emit_empty']) is not bool:
        raise ValueError('emit_empty must be boolean')
    return profile


def trigger_times(plan, setting):
    if setting == {'mode': 'periodic'}:
        times = tuple(time for time in plan.periodic_times() if time < plan.stop_ps)
    elif set(setting) == {'mode', 'times_ps'} and setting['mode'] == 'explicit':
        values = setting['times_ps']
        if (not isinstance(values, list)
                or any(type(time) is not int or not 0 <= time < plan.stop_ps for time in values)
                or any(a > b for a, b in zip(values, values[1:]))):
            raise ValueError('Expected ordered explicit trigger times in [0, run end)')
        times = tuple(values)
    else:
        raise ValueError('Expected periodic or explicit trigger configuration')
    if len(times) >= 2**32:
        raise ValueError('Trigger IDs exceed the uint32 field')
    return times


def _window_packets(db, layer, plan, profile, spec, shift):
    source = f'layer{layer}'
    pending = []
    ordinal = count()
    now = 0
    while now < plan.stop_ps:
        window = plan.window_for(source, now)
        now = window.end_ps
        if not (window.partial_at_start or window.partial_at_end):
            wire_window = window.index + shift
            pixels = window_hits(db, layer, window)
            status = (wire_window + 1) % profile['readout_status_interval_windows'] == 0
            for logical, gta in enumerate(spec['logical_tile_to_gta']):
                hits = [(col, row) for col, row, _ in pixels.get(logical, ())]
                if hits or profile['emit_empty']:
                    arrival = now + profile['data_delay_ps_by_gta'][gta]
                    heappush(pending, (arrival, 2, next(ordinal), gta, wire_window, hits))
                if status:
                    heappush(pending, (now, 3, next(ordinal), gta, wire_window, ()))
        while pending and pending[0][0] <= now:
            yield heappop(pending)
    while pending:
        yield heappop(pending)


def layer_packets(db, layer, plan, profile, times):
    """Yield (sender time in ps, kind, bytes, pixel count) in wire order."""
    spec = profile['layers'][layer]
    source = f'layer{layer}'
    shift = spec['initial_window'] - plan.window_for(source, 0).index
    last_window = plan.window_for(source, plan.stop_ps - 1).index + shift
    if last_window >= 2**64 - 1:
        raise ValueError('Local SYNC index exceeds the uint64 field')
    if plan.stop_ps + max(profile['data_delay_ps_by_gta']) >= 2**63:
        raise ValueError('Delayed DATA exceeds the sender schedule range')

    def triggers():
        for trigger_id, when in enumerate(times, 1):
            window, sub_tick = plan.window_position(source, when)
            if sub_tick >= 2**32:
                raise ValueError('Sub-window tick exceeds the uint32 field')
            absolute = window.index + shift
            yield when, 0, TRIGGER_HEADER.pack(2, absolute & WINDOW_MASK, trigger_id,
                                               absolute + 1, sub_tick)

    def heartbeats():
        interval = profile['heartbeat_interval_ps']
        for when in range(interval, plan.stop_ps, interval):
            absolute = plan.window_for(source, when).index + shift
            yield when, 1, HEARTBEAT_HEADER.pack(
                3, profile['heartbeat_field16'], bisect_right(times, when), absolute + 1)

    high0, high1 = profile['readout_status_word_high_bytes']
    sequence = 0
    events = merge(triggers(), heartbeats(), _window_packets(db, layer, plan, profile, spec, shift),
                   key=lambda event: event[:2])
    for when, priority, *fields in events:
        if priority < 2:
            yield when, priority + 2, fields[0], 0
            continue
        _, gta, window, hits = fields
        if priority == 2:
            packet = data_record(gta, window, sequence, hits, profile, tag_offset=TAG_OFFSET)
            yield when, 1, packet, len(hits)
        else:
            words = [(high0 << 8) | ((window >> 8) & 255), (high1 << 8) | (window & 255)]
            yield when, 4, wrapped_record(4, gta, window, sequence, words, profile,
                                          tag_offset=TAG_OFFSET), 0
        sequence += 1


def _write_layer(db, layer, plan, profile, clock, times, output):
    spec = profile['layers'][layer]
    name = f'layer{layer}.mxcr'
    path = output / f'{name}.part'
    index = output / 'sender-schedule' / f'layer{layer}.jsonl'
    counts = Counter(dict.fromkeys(KIND_NAMES, 0))
    pixels = 0
    with path.open('xb') as stream, index.open('x') as schedule:
        def put(when, raw):
            print(json.dumps(dict(offset=stream.tell(), length=len(raw), scheduled_ps=when)),
                  file=schedule)
            stream.write(raw)

        put(0, header(dict(schema='mxcr-metadata-v1', data_record_flags_version=1,
                           software={'simulation_encoder': PROFILE},
                           source={'chip_name': spec['chip'], 'chip_index': layer},
                           acquisition=dict(clock_hz=clock['nominal_hz'], mode='payload',
                                            trigger_mode='CONTINUOUS',
                                            sync_interval_cycles=clock['sync_period_ticks'],
                                            readout_status_interval_windows=profile[
                                                'readout_status_interval_windows']),
                           tiles=[f'UTA[{u},{t},{s}]' for u, t, s in map(gta_to_uta, range(12))])))
        for when, kind, raw, hit_count in layer_packets(db, layer, plan, profile, times):
            put(when, raw)
            counts[KIND_NAMES[kind - 1]] += 1
            pixels += hit_count
        size = stream.tell()
    return dict(layer=layer, chip=spec['chip'], file=name, bytes=size,
                records=sum(counts.values()), record_counts=dict(counts), pixels=pixels,
                sha256=digest(path), index=str(index.relative_to(output)), index_sha256=digest(index))


def export(input_path, timing_path, profile_path, output):
    profile = read_mixed_profile(profile_path)
    metadata, timing, plan = response_plan(input_path, timing_path)
    times = trigger_times(plan, profile['triggers'])
    clocks = {clock['source_id']: clock for clock in timing['sensors']}
    output.mkdir(parents=True)
    (output / 'sender-schedule').mkdir()
    with TemporaryDirectory(dir=output) as work, closing(sqlite3.connect(Path(work) / 'hits.db')) as db:
        load_hits(db, input_path, plan)
        entries = [_write_layer(db, layer, plan, profile, clocks[f'layer{layer}'], times, output)
                   for layer in range(6)]
        expected, = db.execute('SELECT COUNT(*) FROM hits').fetchone()
        if sum(entry['pixels'] for entry in entries) != expected:
            raise ValueError('Some emitted ROOT pixels are outside the exported complete windows')
    for entry in entries:
        target = output / entry['file']
        target.with_suffix('.mxcr.part').rename(target)
    write_json(output / 'manifest.json', dict(
        schema=PROFILE, decoder_profile=DECODER_PROFILE, sources=entries,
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
    except (ValueError, OSError, KeyError, sqlite3.Error, struct.error) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

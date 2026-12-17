"""Compare decoded mixed MXCR streams with the originating MOSAIX response ROOT."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from itertools import zip_longest
import json
from pathlib import Path

from geometry.mosaix import decode as decode_cell
from mosaixReplayer.mxcr import decode, iter_records, read_header
from mosaixReplayer.mxcr_filesink import scheduled_ranges
from mosaixReplayer.mxcr_mixed import DECODER_PROFILE, KIND_NAMES, PROFILE, read_mixed_profile, trigger_times
from mosaixReplayer.mxcr_export import response_plan
from mosaixReplayer.timing_model import ClockDomain
from research_common import digest
from simulation.timeframe_response import EMITTED, SIGNAL_COLUMNS, WINDOW_COLUMNS
from simulation.timeframe_root import read_columns
from validation.check_mxcr_root_export import require


def root_pixels(source, plan, profile):
    slots = plan.acquisition_config()['sources']
    expected = defaultdict(set)
    for frame in read_columns(source, WINDOW_COLUMNS | SIGNAL_COLUMNS):
        windows = list(zip(*(frame[name] for name in WINDOW_COLUMNS)))
        for index, cell, _, disposition, _ in zip(*(frame[name] for name in SIGNAL_COLUMNS)):
            if disposition != EMITTED:
                continue
            layer, tile, col, row = decode_cell(cell)
            slot, window, start, end, flags = windows[index]
            source_id = f'layer{layer}'
            require(slots[slot]['source_id'] == source_id and not flags, 'Invalid ROOT signal window')
            check = plan.window_for(source_id, start)
            require((window, start, end) == (check.index, check.start_ps, check.end_ps),
                    'ROOT window differs from timing plan')
            gta = profile['layers'][layer]['logical_tile_to_gta'][tile]
            key = layer, window, gta
            require((col, row) not in expected[key], f'Duplicate ROOT pixel at {key}')
            expected[key].add((col, row))
    return expected


def check_layer(path, entry, layer, plan, clock_config, profile, times, expected):
    source_id = f'layer{layer}'
    shift = profile['layers'][layer]['initial_window'] - plan.window_for(source_id, 0).index
    clock = ClockDomain.from_config(clock_config)
    period = clock_config['sync_period_ticks']
    phase = clock_config['sync_phase_ticks']
    status_interval = profile['readout_status_interval_windows']
    heartbeat_interval = profile['heartbeat_interval_ps']
    counts = Counter(dict.fromkeys(KIND_NAMES, 0))
    seen_data, seen_status = set(), set()
    pixels = empty = late = 0
    latest_trigger = first_trigger = None
    schedule = scheduled_ranges(dict(layer=layer, index=path.parent / entry['index']), entry['bytes'])
    with path.open('rb') as stream:
        header = read_header(stream)
        require(header.clock_hz == clock.nominal_hz and header.sync_interval_cycles == period,
                f'{path}: wrong acquisition clock')
        require(header.metadata['source'] == dict(chip_index=layer, chip_name=entry['chip']),
                f'{path}: wrong source')
        require(next(schedule) == (0, len(header.raw)), f'{path}: wrong schedule header')

        for record, scheduled in zip_longest(iter_records(stream), schedule):
            require(record is not None and scheduled is not None, f'{path}: schedule length mismatch')
            when, size = scheduled
            require(size == len(record.raw), f'{path}: wrong schedule size at {record.offset}')
            name = KIND_NAMES[record.kind - 1]
            counts[name] += 1
            if record.kind in (2, 3):
                window = plan.window_for(source_id, when)
                absolute = window.index + shift
                if record.kind == 2:
                    index = counts[name] - 1
                    tick = clock.oscillator_ticks(when) - (phase + window.index * period)
                    require(index < len(times) and times[index] == when and record.trigger_id == index + 1
                            and record.local_absolute_window == absolute
                            and record.sub_window_tick == tick and 0 <= tick < period,
                            f'{path}: wrong Trigger at {record.offset}')
                    latest_trigger = absolute
                    if first_trigger is None:
                        first_trigger = dict(trigger_id=record.trigger_id, window16=record.window16,
                                             sync_index=record.sync_index, sub_window_tick=tick)
                else:
                    require(when == heartbeat_interval * counts[name] and record.sync64_raw == absolute + 1
                            and record.counter32_raw == bisect_right(times, when)
                            and record.field16_raw == profile['heartbeat_field16'],
                            f'{path}: wrong Heartbeat at {record.offset}')
                continue

            gta = record.tile_raw
            require(0 <= gta < 12, f'{path}: wrong tile at {record.offset}')
            delay = profile['data_delay_ps_by_gta'][gta] if record.kind == 1 else 0
            window = plan.window_for(source_id, when - delay - 1)
            absolute = window.index + shift
            require(not (window.partial_at_start or window.partial_at_end)
                    and window.end_ps + delay == when and record.window16 == (absolute & 65535),
                    f'{path}: wrong window or packet schedule at {record.offset}')
            key = layer, window.index, gta
            if record.kind == 1:
                require(key not in seen_data, f'{path}: duplicate DATA at {record.offset}')
                seen_data.add(key)
                packet = decode(record, verify_checksum=True, profile=DECODER_PROFILE)
                hits = packet['pixels']
                wanted = expected.pop(key, set())
                require({(col, row) for _, col, row in hits} == wanted and len(hits) == len(wanted)
                        and (bool(wanted) or profile['emit_empty']),
                        f'{path}: DATA differs from ROOT at {key}')
                require(packet['kind'] == ('hit' if wanted else 'empty'),
                        f'{path}: wrong DATA packet type at {key}')
                pixels += len(hits)
                empty += not wanted
                late += latest_trigger is not None and absolute < latest_trigger
            else:
                require(key not in seen_status and (absolute + 1) % status_interval == 0
                        and record.tag_raw == 16 * gta and len(record.words) == 2
                        and [word >> 8 for word in record.words] == profile['readout_status_word_high_bytes'],
                        f'{path}: wrong READOUT_STATUS at {record.offset}')
                seen_status.add(key)
        require(stream.tell() == entry['bytes'], f'{path}: wrong EOF')

    first = plan.window_for(source_id, 0)
    last = plan.window_for(source_id, plan.stop_ps - 1)
    start = first.index + first.partial_at_start + shift
    stop = last.index + (not last.partial_at_end) + shift
    complete = max(0, stop - start)
    expected_status = (stop // status_interval - start // status_interval) * 12 if complete else 0
    require(counts['readout_status'] == expected_status, f'{path}: missing READOUT_STATUS')
    require(counts['trigger'] == len(times), f'{path}: missing Trigger')
    require(counts['heartbeat'] == (plan.stop_ps - 1) // heartbeat_interval,
            f'{path}: missing Heartbeat')
    if profile['emit_empty']:
        require(counts['data'] == complete * 12, f'{path}: missing empty DATA')
    require(counts == entry['record_counts'] and sum(counts.values()) == entry['records']
            and pixels == entry['pixels'], f'{path}: counts differ from manifest')
    return dict(layer=layer, counts=dict(counts), pixels=pixels, empty_data=empty,
                data_older_than_latest_trigger=late, first_trigger=first_trigger)


def compare(source, timing, profile_path, output):
    _, timing_config, plan = response_plan(source, timing)
    profile = read_mixed_profile(profile_path)
    manifest = json.loads((output / 'manifest.json').read_text())
    require(manifest['schema'] == PROFILE and len(manifest['sources']) == 6, 'Expected six mixed MXCR sources')
    for key, path in (('input_sha256', source), ('timing_sha256', timing), ('profile_sha256', profile_path)):
        require(manifest[key] == digest(path), f'Manifest digest differs for {path}')
    expected = root_pixels(source, plan, profile)
    clocks = {clock['source_id']: clock for clock in timing_config['sensors']}
    times = trigger_times(plan, profile['triggers'])
    results = []
    for layer, entry in enumerate(manifest['sources']):
        path = output / entry['file']
        require(entry['layer'] == layer and digest(path) == entry['sha256']
                and digest(output / entry['index']) == entry['index_sha256'],
                f'{path}: wrong layer or digest')
        results.append(check_layer(path, entry, layer, plan, clocks[f'layer{layer}'], profile, times, expected))
    require(not expected, 'Some emitted ROOT pixels had no corresponding DATA')
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'timing', 'profile', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.source, args.timing, args.profile, args.output), indent=2))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

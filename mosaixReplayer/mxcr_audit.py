"""Audit one MXCR file without treating observations as readout completion."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct

from .mxcr import (FormatError, HeartbeatRecord, ReadoutStatusRecord, Record,
                   TILE_TAG_OFFSETS, TriggerRecord, decode, iter_records,
                   packet_checksum, read_header)


def audit(stream, anomalies, *, profile):
    header = read_header(stream)
    configured = header.configured_tiles
    if configured is None:
        raise FormatError(0, 'tiles metadata required for audit')
    configured_set = set(configured)
    counts = Counter(dict.fromkeys(('data', 'trigger', 'heartbeat', 'readout_status'), 0))
    problems = Counter()
    observed = Counter()
    statuses = Counter()
    previous_windows = {}
    previous_trigger = previous_heartbeat = None
    trigger_ids = set()
    trigger_hash = hashlib.sha256()
    trigger_first = trigger_last = None
    trigger_min = trigger_max = None
    trigger_intervals = Counter()
    heartbeat_deltas = Counter()
    empty = pixels = verified = unchecked = 0
    cycles, clock = header.sync_interval_cycles, header.clock_hz

    def report(category, record, **details):
        problems[category] += 1
        print(json.dumps(dict(type=category, offset=record.offset, **details), sort_keys=True),
              file=anomalies)

    for record in iter_records(stream):
        if isinstance(record, TriggerRecord):
            counts['trigger'] += 1
            trigger_hash.update(struct.pack('<I', record.trigger_id))
            if trigger_first is None:
                trigger_first = record.trigger_id
            trigger_last = record.trigger_id
            trigger_min = record.trigger_id if trigger_min is None else min(trigger_min, record.trigger_id)
            trigger_max = record.trigger_id if trigger_max is None else max(trigger_max, record.trigger_id)
            if record.trigger_id in trigger_ids:
                report('duplicate_trigger_id', record, trigger_id=record.trigger_id)
            trigger_ids.add(record.trigger_id)
            if cycles is not None and record.sub_window_tick >= cycles:
                report('trigger_tick_out_of_range', record, tick=record.sub_window_tick, cycles=cycles)
            if previous_trigger is not None:
                if record.trigger_id <= previous_trigger.trigger_id:
                    report('trigger_id_not_increasing', record, previous=previous_trigger.trigger_id,
                           current=record.trigger_id)
                elif record.trigger_id > previous_trigger.trigger_id + 1:
                    report('trigger_id_gap', record, previous=previous_trigger.trigger_id,
                           current=record.trigger_id)
                if record.sync_index < previous_trigger.sync_index:
                    report('trigger_sync_regression', record, previous=previous_trigger.sync_index,
                           current=record.sync_index)
                if cycles is not None:
                    ticks = ((record.local_absolute_window - previous_trigger.local_absolute_window) * cycles
                             + record.sub_window_tick - previous_trigger.sub_window_tick)
                    trigger_intervals[ticks] += 1
                    if ticks < 0:
                        report('trigger_time_regression', record, delta_ticks=ticks)
            previous_trigger = record
            continue
        if isinstance(record, HeartbeatRecord):
            counts['heartbeat'] += 1
            if previous_heartbeat is not None:
                delta = record.sync64_raw - previous_heartbeat.sync64_raw
                heartbeat_deltas[delta] += 1
                if delta < 0:
                    report('heartbeat_sync_regression', record, previous=previous_heartbeat.sync64_raw,
                           current=record.sync64_raw)
                if record.counter32_raw < previous_heartbeat.counter32_raw:
                    report('heartbeat_counter_regression', record, previous=previous_heartbeat.counter32_raw,
                           current=record.counter32_raw)
            previous_heartbeat = record
            continue

        kind = 'data' if isinstance(record, Record) else 'readout_status'
        counts[kind] += 1
        if record.tile_raw not in configured_set:
            report('unconfigured_tile', record, kind=kind, gta=record.tile_raw)
        key = (kind, record.tile_raw)
        previous = previous_windows.get(key)
        if previous is not None:
            delta = (record.window16 - previous) & 0xffff
            if delta >= 0x8000:
                report('window_counter_regression_or_ambiguous_gap', record, kind=kind,
                       gta=record.tile_raw, previous=previous, current=record.window16,
                       modular_delta=delta)
        previous_windows[key] = record.window16
        if isinstance(record, ReadoutStatusRecord):
            continue
        packet = decode(record, profile=profile)
        observed[record.tile_raw] += 1
        statuses[packet['tru_status']] += 1
        if packet['tru_status']:
            report('nonzero_tru_status', record, gta=record.tile_raw, window16=record.window16,
                   status=packet['tru_status'], packet_kind=packet['kind'])
        if packet['kind'] == 'empty':
            empty += 1
        else:
            pixels += len(packet['pixels'])
            if packet['tru_status']:
                unchecked += 1
            elif packet['checksum'] != packet_checksum(record.words[:-1]):
                report('checksum_mismatch', record, gta=record.tile_raw, window16=record.window16,
                       actual=packet['checksum'], expected=packet_checksum(record.words[:-1]))
            else:
                verified += 1

    return dict(configured_gta=list(configured), observed_data_by_gta=dict(sorted(observed.items())),
                clock_hz=clock, sync_interval_cycles=cycles, window_seconds=header.window_seconds,
                record_counts=dict(counts), empty_data=empty, hit_packets=counts['data'] - empty,
                pixels=pixels, tru_status_counts=dict(sorted(statuses.items())),
                checksum_verified_hits=verified, checksum_unchecked_nonzero_tru_hits=unchecked,
                triggers=dict(first_id=trigger_first, last_id=trigger_last, min_id=trigger_min,
                              max_id=trigger_max, unique_ids=len(trigger_ids),
                              missing_ids=(trigger_max - trigger_min + 1 - len(trigger_ids))
                              if trigger_ids else 0, ordered_id_sha256=trigger_hash.hexdigest(),
                              interval_ticks=dict(sorted(trigger_intervals.items()))),
                heartbeat_sync_deltas=dict(sorted(heartbeat_deltas.items())),
                quality='anomalies_detected' if problems else 'no_anomalies_detected',
                anomalies=dict(sorted(problems.items())), stop_offset=stream.tell(),
                stop_reason='eof_at_record_boundary', hardware_readout_complete='unknown')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--profile', choices=TILE_TAG_OFFSETS, required=True)
    parser.add_argument('--anomalies', type=Path, required=True,
                        help='new JSONL file; one entry per observed anomaly')
    args = parser.parse_args()
    try:
        with args.input.open('rb') as stream, args.anomalies.open('x') as anomalies:
            result = audit(stream, anomalies, profile=args.profile)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

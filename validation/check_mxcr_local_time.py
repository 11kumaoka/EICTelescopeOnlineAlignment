"""Audit local MXCR time without using periodic records for reconstruction."""
import argparse
from collections import Counter
import json
from pathlib import Path

from mosaixReplayer.mxcr import iter_records, read_header
from mosaixReplayer.mxcr_local_time import LocalClock


def scan(stream, layer, audit, *, heartbeats=None, dense=False):
    header = read_header(stream)
    clock = LocalClock(layer, audit)
    tiles = header.configured_tiles
    if dense and not tiles:
        raise ValueError('Dense check requires configured GTAs')
    intervals, status_deltas, fields = Counter(), Counter(), Counter()
    status = {}
    last = None
    coverage = set()
    expected = 0
    for record in iter_records(stream):
        if record.kind == 3:
            if last is not None:
                intervals[record.sync64_raw - last] += 1
            last = record.sync64_raw
            fields[record.field16_raw] += 1
        for item in clock.feed(record):
            r = item.record
            if r.kind == 4:
                if r.tile_raw in status:
                    status_deltas[item.window - status[r.tile_raw]] += 1
                status[r.tile_raw] = item.window
            elif dense:
                # Validation oracle only. The resolver never sees this count.
                if item.window != expected or r.tile_raw not in tiles or r.tile_raw in coverage:
                    raise ValueError(('dense mismatch', layer, r.offset, expected, item.window))
                coverage.add(r.tile_raw)
                if len(coverage) == len(tiles):
                    coverage.clear()
                    expected += 1
        if record.kind == 3 and clock.stats['heartbeat'] == heartbeats:
            break
    clock.finish()
    if heartbeats is not None and clock.stats['heartbeat'] != heartbeats:
        raise ValueError('Insufficient heartbeats')
    if dense and (coverage or clock.anchor != expected or clock.stats['unresolved']):
        raise ValueError(('incomplete dense input', expected, clock.anchor, clock.stats))
    if clock.stats['data'] + clock.stats['status'] != (
            clock.stats['resolved_data'] + clock.stats['resolved_status'] + clock.stats['unresolved']):
        raise ValueError('Record accounting mismatch')
    return dict(layer=layer, clock_hz=header.clock_hz, cycles=header.sync_interval_cycles,
                configured_gta=tiles, heartbeat_delta=intervals, heartbeat_field16=fields,
                status_delta=status_deltas, last_anchor=clock.anchor, counts=clock.stats)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--layer', type=int, required=True)
    parser.add_argument('--heartbeats', type=int)
    parser.add_argument('--dense', action='store_true')
    parser.add_argument('--audit', type=Path, required=True)
    args = parser.parse_args()
    with args.source.open('rb') as stream, args.audit.open('x') as log:
        result = scan(stream, args.layer, lambda row: print(json.dumps(row), file=log),
                      heartbeats=args.heartbeats, dense=args.dense)
    print(json.dumps(result, indent=2))

"""Derive the finite four-plane readout profile without retaining any DATA payload."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from mosaixReplayer.mxcr import iter_records, read_header


def characterize(path, plane):
    with path.open('rb') as stream:
        header = read_header(stream)
        acquisition = header.metadata['acquisition']
        if (header.clock_hz, header.sync_interval_cycles) != (40000000, 2000):
            raise ValueError('Unexpected integration timing')
        tiles = list(header.configured_tiles)
        period = acquisition['readout_status_interval_windows']
        phase = {tile: [] for tile in tiles}
        count = Counter()
        exceptions = []
        ticks, beats = [], []
        orders = Counter()
        pending = []
        n = 0
        for r in iter_records(stream):
            w, slot = divmod(n, len(tiles))
            if r.kind in (1, 4):
                if (r.info_raw >> 16, r.tag_raw, r.field_raw, r.flags_raw) != (1, 16*r.tile_raw, 0, 0):
                    raise ValueError(('wrapper', plane, r.offset))
            if r.kind == 1:
                if r.window16 != w % 65536:
                    raise ValueError(('DATA order', plane, r.offset))
                pending.append(r.tile_raw)
                n += 1
                if len(pending) == len(tiles):
                    if sorted(pending) != tiles:
                        raise ValueError(('tile coverage', plane, w))
                    orders[tuple(pending)] += 1
                    pending.clear()
            elif r.kind == 4:
                g = r.tile_raw
                index = count[g]
                nominal = index * period + len(phase[g])
                delay = (r.window16 - nominal) % 65536
                if delay not in (0, 1) or (not index and delay):
                    raise ValueError(('status phase', plane, g, index))
                if delay:
                    phase[g].append(index)
                count[g] += 1
                displacement = n - (nominal + delay) * len(tiles)
                if displacement:
                    exceptions.append([g, index, displacement])
                if len(r.words) != 2 or r.words[0] >> 8 != 0x9c or r.words[1] >> 12 != 15:
                    raise ValueError(('status words', plane, r.offset))
            elif r.kind == 3:
                if slot or (r.field16_raw, r.counter32_raw, r.sync64_raw) != (0, 0, w + 1):
                    raise ValueError(('heartbeat', plane, w))
                beats.append(w)
            else:
                if not ticks:
                    first = w
                if (slot or w != r.local_absolute_window or w != first + 12 * len(ticks)
                        or r.trigger_id != len(ticks) + 1):
                    raise ValueError(('trigger', plane, w))
                ticks.append(r.sub_window_tick)
                if len(ticks) == 1001:
                    break
        if len(ticks) != 1001 or beats != list(range(20002, w, 20000)):
            raise ValueError('Incomplete capture')
        # Encode the observed tick differences without storing any hit pattern.
        steps = [b-a for a, b in zip(ticks, ticks[1:])]
        if min(steps) < -2 or max(steps) > 3:
            raise ValueError('Unexpected sub-tick drift')
        return dict(layer=plane, gtas=tiles, status_period=period, delayed_intervals=phase,
                    status_slot_offsets=exceptions, first_trigger_window=first,
                    first_tick=ticks[0], tick_steps_plus_two=''.join(str(d+2) for d in steps),
                    frequent_orders=orders.most_common(12))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    profile = dict(schema='mosaix-measured-simulation-v1', clock_hz=40000000,
                   sync_interval_cycles=2000, trigger_interval_windows=12,
                   heartbeat_first=20002, heartbeat_interval=20000,
                   info_high=1, field=0, flags=0, sequence_modulus=256,
                   assumptions=dict(seed=193254, track_probability=0.12, noise_probability=0.04),
                   layers=[])
    for i in (0, 1, 2, 4):
        spec = characterize(args.source / f'plane{i}_20261217_193254.mxcr', i)
        profile['layers'].append(spec)
        print(i, len(spec['status_slot_offsets']), flush=True)
    with args.output.open('x') as out:
        # Keep each plane's arrays compact.
        out.write(re.sub(r'\[\s*([\d,\s-]+)\s*\]', lambda m: '[' + re.sub(
            r'\s+', '', m[1]) + ']', json.dumps(profile, indent=2)) + '\n')

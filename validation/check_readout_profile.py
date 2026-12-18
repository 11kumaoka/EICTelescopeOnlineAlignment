"""Use one MXCR to RecHit path and independent packet/pixel checks for either input."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import json
from pathlib import Path

from geometry.mosaix import encode
from mosaixReplayer.mxcr import decode, iter_records, read_header
from mosaixReplayer.mxcr_measured import read_profile
from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy
from mosaixReplayer.mxtf import project
from validation.check_measured_mxtf import N, RUN, WIDTH, receive


def checked_records(stream, spec, stats, oracle, controls, count=N):
    """Independent count by DATA position, not by Builder anchor or wrap state."""
    plane, tiles = spec['layer'], spec['gtas']
    first = spec['first_trigger_window']
    order = []
    seen = set()
    trig = data_count = 0
    for r in iter_records(stream):
        w, slot = divmod(data_count, len(tiles))
        if r.kind in (1, 4):
            if (r.tile_raw not in tiles or r.tag_raw != 16 * r.tile_raw or
                    (r.info_raw >> 16, r.field_raw, r.flags_raw) != (1, 0, 0)):
                raise ValueError(('wrapper', plane, r.offset))
        if r.kind == 1:
            if r.window16 != w % 65536 or r.tile_raw in order:
                raise ValueError(('window or duplicate GTA', plane, w, r.offset))
            order.append(r.tile_raw)
            data_count += 1
            if len(order) == len(tiles):
                stats['ascending'] += order == tiles
                order.clear()
            decoded = decode(r, profile='plane0-20261217', verify_checksum=True)
            if decoded['tru_status']:
                raise ValueError(('TRU', plane, r.offset))
            stats['data'] += 1
            stats['empty'] += decoded['kind'] == 'empty'
            if not trig:
                stats['excluded'] += 1
            else:
                index, window = divmod(w-first, 12)
                if index != trig-1:
                    raise ValueError(('trigger order', plane, w))
                stats['assigned'] += 1
                stats['assigned_empty'] += decoded['kind'] == 'empty'
                for _, x, y in decoded['pixels']:
                    key = (window, encode(plane, r.tile_raw, x, y))
                    if key in seen:
                        raise ValueError(('duplicate integrated pixel', plane, index, key))
                    seen.add(key)
                    oracle[index][key] += 1
                    stats['hits'] += 1
        elif r.kind == 4:
            stats['status'] += 1
            controls['status'].append([data_count, r.tile_raw, r.window16])
        elif r.kind == 3:
            stats['heartbeat'] += 1
            controls['heartbeat'].append([data_count, r.field16_raw, r.counter32_raw, r.sync64_raw])
        else:
            trig += 1
            if slot or w != first + (trig-1)*12 or r.local_absolute_window != w or r.trigger_id != trig:
                raise ValueError(('boundary', plane, trig, w))
            stats['trigger'] += 1
            controls['trigger'].append([data_count, trig, w, r.sub_window_tick])
            seen.clear()
        yield r
        if trig == count+1:
            return
    raise EOFError((plane, trig))


def build(paths, output, profile, *, count=N, response_hits=None):
    output.mkdir()
    active = [s['layer'] for s in profile['layers']]
    stats = {i: Counter() for i in active}
    controls = {i: defaultdict(list) for i in active}
    oracle = defaultdict(Counter)
    with ExitStack() as stack:
        audit = stack.enter_context((output / 'audit.jsonl').open('x'))
        frames = stack.enter_context((output / 'frames.jsonl').open('x'))
        builder = DirectTFBuilder(Policy(wait_ms=0), [range(12)] * len(active),
                                  lambda row: print(json.dumps(row), file=audit),
                                  run=RUN, active_layers=active)
        sources = {}
        for spec in profile['layers']:
            i = spec['layer']
            stream = stack.enter_context(paths[i].open('rb'))
            header = read_header(stream)
            if (list(header.configured_tiles) != spec['gtas'] or header.flags_raw != 1
                    or header.extension or header.metadata['schema'] != 'mxcr-metadata-v1'
                    or header.metadata['acquisition'] != dict(clock_hz=40000000, mode='payload',
                        sync_interval_cycles=2000, trigger_mode='CONTINUOUS',
                        readout_status_interval_windows=spec['status_period'])):
                raise ValueError(('metadata', i))
            builder.header(i, header)
            sources[i] = checked_records(stream, spec, stats[i], oracle, controls[i], count)

        def publish(eos=False):
            for parent, _ in builder.ready(0, eos=eos):
                frame = parent['frame']
                index = frame['index']
                if frame['trigger_ids'] != [index+1, index+2]:
                    raise ValueError(('TF identity', index))
                assigned = Counter()
                for spec in profile['layers']:
                    i = spec['layer']
                    layer = frame['layers'][f'layer{i}']
                    start = spec['first_trigger_window'] + index*12
                    if (layer['issues'] or layer['window_begin'] != start or
                            layer['window_end'] != start+12 or len(layer['windows']) != 12):
                        raise ValueError(('layer', i, index, layer['issues']))
                    for j, win in enumerate(layer['windows']):
                        if (win['absolute_window'] != start+j or win['observed_tiles'] != spec['gtas']
                                or win['data_packets'] != len(spec['gtas'])):
                            raise ValueError(('DATA', i, index, j))
                        stats[i]['published'] += win['data_packets']
                        for hit in win['hits'] + win['late_hits']:
                            assigned[j, encode(i, hit['tile'], hit['pixel_x'], hit['pixel_z'])] += 1
                tf = project(parent, WIDTH)
                projected = Counter((w, encode(i, t, x, y)) for i, t, x, y, w in tf['hits'])
                if tf['timeframe_id'] != index or assigned != oracle.pop(index, Counter()) or projected != assigned:
                    raise ValueError(('pixel identity', index))
                if response_hits is not None:
                    if projected != response_hits.pop(index, Counter()) or frame['has_late_data']:
                        raise ValueError(('ROOT versus MXTF', index))
                    tf['run'] = RUN
                print(json.dumps(tf), file=frames)

        for _ in range(count+1):
            for i, records in sources.items():
                for record in records:
                    builder.observe(i, record, 0)
                    if record.kind == 2:
                        break
            publish()
        builder.finish_inputs()
        publish(eos=True)
        builder.finish()
        if builder.count != count or oracle or builder.buffered_packets:
            raise ValueError('Incomplete TF stream')
        if response_hits is not None:
            if response_hits:
                raise ValueError('Unassigned ROOT signals')
            print('EOS', count, file=frames)
        for i, counts in stats.items():
            if (counts['excluded'] != builder.stats[f'pre_trigger_data_layer{i}'] or
                    counts['assigned'] != counts['published']):
                raise ValueError(('packet balance', i))
            controls[i]['status'].sort()  # GTA tie order within the same slot may differ.
        result = dict(frames=count, active_layers=active, counters=dict(builder.stats),
                      layers=[dict(layer=i, input=dict(pixels=stats[i]['hits']), stats=stats[i]) for i in active])
        (output / 'controls.json').write_text(json.dumps(controls))
        (output / 'builder.json').write_text(json.dumps(result, indent=2) + '\n')
        print(result, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pattern', required=True, help='Input path containing {layer}')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--splitting', type=Path)
    args = parser.parse_args()
    profile = read_profile()
    paths = {s['layer']: Path(args.pattern.format(layer=s['layer'])) for s in profile['layers']}
    build(paths, args.output, profile)
    receive(args.output.resolve(), args.build.resolve(), (args.splitting or args.build).resolve())

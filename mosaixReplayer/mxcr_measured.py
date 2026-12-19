"""Measured readout simulation and periodic six-plane Response ROOT replay."""
import argparse
from contextlib import closing
from collections import defaultdict
import json
from pathlib import Path
import random
import sqlite3

from .mxcr import HEARTBEAT_HEADER, TRIGGER_HEADER, gta_to_uta
from .mxcr_export import data_record, header, load_hits, response_plan, window_hits, wrapped_record
from .mxcr_tf import layer_ids

PERIODIC = 'mosaix-six-periodic-v1'
PROFILE = Path(__file__).with_name('configs') / 'mxcr_193254.json'


def read_profile(path=PROFILE):
    profile = json.loads(path.read_text())
    if profile['schema'] == PERIODIC:
        tiles = profile['gtas']
        if (profile['layers'] != list(range(6)) or tiles != list(range(12)) or
                (profile['clock_hz'], profile['sync_interval_cycles'], profile['trigger_interval_windows'])
                != (40000000, 2000, 12)):
            raise ValueError('Expected six planes, twelve tiles and 600 us periodic readout')
        profile['layers'] = [dict(layer=i, gtas=tiles, first_trigger_window=0, first_tick=0,
                                  status_period=profile['status_period'], status_slot_offsets=[],
                                  delayed_intervals={str(g): [] for g in tiles},
                                  frequent_orders=[[tiles, 1]]) for i in profile['layers']]
    elif profile['schema'] != 'mosaix-measured-simulation-v1':
        raise ValueError('Expected measured simulation profile')
    layer_ids(s['layer'] for s in profile['layers'])
    for spec in profile['layers']:
        tiles = spec['gtas']
        if (not tiles or sorted(set(tiles)) != tiles or not set(tiles) <= set(range(12))
                or any(sorted(order) != tiles for order, _ in spec['frequent_orders'])
                or spec['status_period'] <= 0):
            raise ValueError('Invalid GTA configuration or status period')
    return profile


def status_schedule(spec, stop):
    # Slots count preceding DATA packets. A status can interrupt a tile batch.
    size = len(spec['gtas'])
    shifts = {(g, k): delta for g, k, delta in spec['status_slot_offsets']}
    schedule = defaultdict(list)
    for g in spec['gtas']:
        delayed = set(spec['delayed_intervals'][str(g)])
        w = index = 0
        while w < stop:
            slot = size * w + shifts.get((g, index), 0)
            schedule[slot].append((g, w))
            index += 1
            w += spec['status_period'] + int(index in delayed)
    return schedule


def fixture_pixels(profile, plane, relative):
    """Seeded straight-through pixel clusters plus uncorrelated noise, no measured hits."""
    model = profile['assumptions']
    common = random.Random((relative << 8) + model['seed'])
    local = random.Random((relative << 8) + model['seed'] + plane + 1)
    pixels = defaultdict(set)
    if common.random() < model['track_probability']:
        tile = common.randrange(12)
        col, row = common.randrange(3, 153), common.randrange(3, 441)
        col += local.randint(-1, 1)
        pixels[tile].add((col, row))
        if local.random() < 0.5:
            pixels[tile].add((col + 1, row))
    if local.random() < model['noise_probability']:
        pixels[local.randrange(12)].add((local.randrange(156), local.randrange(444)))
    return pixels


def records(profile, spec, frames, pixels_for_window):
    """Read integrated {GTA: {(col,row), ...}} by plane and signed start-relative Window."""
    # Constant trigger phase and deterministic GTA order for the periodic profile.
    periodic = profile['schema'] == PERIODIC
    steps = None if periodic else spec['tick_steps_plus_two']
    if frames < 1 or (not periodic and frames > len(steps)):
        raise ValueError('Requested TFs outside calibrated interval')
    first = spec['first_trigger_window']
    stride = profile['trigger_interval_windows']
    stop = first + frames * stride
    schedule = status_schedule(spec, stop)
    orders, weights = zip(*spec['frequent_orders'])
    # Preserve the measured probability mass outside the twelve modal orders.
    total = stop if periodic else first + len(steps) * stride
    residual = 0 if periodic else total - sum(weights)
    if residual < 0:
        raise ValueError('Order histogram exceeds calibrated window count')
    rng = random.Random(profile['assumptions']['seed'] + spec['layer'])
    tick = spec['first_tick']
    seq = slot = 0
    for w in range(stop + 1):
        relative = w - first
        if relative >= 0 and relative % stride == 0:
            index = relative // stride
            if index and not periodic:
                tick += int(steps[index - 1]) - 2
            yield TRIGGER_HEADER.pack(2, w & 65535, index + 1, w + 1, tick)
            if w == stop:
                break
        since = w - profile['heartbeat_first']
        if since >= 0 and since % profile['heartbeat_interval'] == 0:
            yield HEARTBEAT_HEADER.pack(3, 0, 0, w + 1)
        pixels = pixels_for_window(spec['layer'], relative)
        order = spec['gtas'] if periodic else rng.choices((*orders, None), (*weights, residual))[0]
        if order is None:
            order = rng.sample(spec['gtas'], len(spec['gtas']))
        for gta in order:
            for tile, stamp in schedule.get(slot, ()):
                words = [0x9c00 | ((stamp >> 8) & 255), 0xf000 | (stamp & 255)]
                yield wrapped_record(4, tile, stamp, seq, words, profile, tag_offset=0)
                seq += 1
            yield data_record(gta, w, seq, pixels.get(gta, ()), profile, tag_offset=0)
            seq += 1
            slot += 1


def export(profile, output, frames=1000, pixels_for_window=None, *, daq_planes=range(6)):
    if pixels_for_window is None and profile['schema'] == PERIODIC:
        raise ValueError('Six-plane replay requires Response ROOT and timing')
    output.mkdir()
    if pixels_for_window is None:
        def pixels_for_window(plane, relative):
            return fixture_pixels(profile, plane, relative)
    for spec in profile['layers']:
        plane = daq_planes[spec['layer']]
        acquisition = dict(clock_hz=profile['clock_hz'], sync_interval_cycles=profile['sync_interval_cycles'],
                           mode='payload', trigger_mode='CONTINUOUS',
                           readout_status_interval_windows=spec['status_period'])
        metadata = dict(schema='mxcr-metadata-v1', acquisition=acquisition, data_record_flags_version=1,
                        software=dict(simulator=profile['schema']), software_pixel_filter='none',
                        source=dict(chip_name=f'sim-plane{plane}', chip_index=0),
                        tiles=['UTA[%d,%d,%d]' % gta_to_uta(g) for g in spec['gtas']])
        with (output / f'plane{plane}.mxcr').open('xb') as stream:
            stream.write(header(metadata))
            for raw in records(profile, spec, frames, pixels_for_window):
                stream.write(raw)


def response_pixels(db, plan, profile, frames):
    """Map complete 50 us response windows to the measured Trigger 1 origin."""
    width = 50_000_000
    duration = frames * profile['trigger_interval_windows'] * width
    if plan.stop_ps < duration:
        raise ValueError('Response does not span the requested TFs')

    def pixels(plane, relative):
        if relative < 0:
            return {}
        start = relative * width
        window = plan.window_for(f'layer{plane}', start)
        if (window.start_ps, window.end_ps) != (start, start + width):
            raise ValueError('Expected complete 50 us response windows aligned at zero')
        return {gta: [(col, row) for col, row, _ in values]
                for gta, values in window_hits(db, plane, window).items()}

    return pixels


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--profile', type=Path, default=PROFILE)
    parser.add_argument('--frames', type=int, default=1000)
    parser.add_argument('--response', type=Path, help='Optional MOSAIX simulation response ROOT')
    parser.add_argument('--timing', type=Path, help='Timing configuration bound to the response')
    args = parser.parse_args()
    profile = read_profile(args.profile)
    if bool(args.response) != bool(args.timing):
        parser.error('Supply --response and --timing together')
    if args.response:
        _, _, plan = response_plan(args.response, args.timing)
        with closing(sqlite3.connect('')) as db:
            load_hits(db, args.response, plan)
            export(profile, args.output, args.frames, response_pixels(db, plan, profile, args.frames))
    else:
        export(profile, args.output, args.frames)

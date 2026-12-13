"""Compare MXCR DATA records with a MOSAIX window-response ROOT and timing."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from geometry.mosaix import decode as decode_cell
from mosaixReplayer.mxcr import decode, read_header, records
from research_common import digest
from simulation.timeframe_response import EMITTED, SIGNAL_COLUMNS, WINDOW_COLUMNS
from simulation.timeframe_root import read_columns, read_timeframes
from simulation.timeframe_timing import TimingPlan


def require(condition, message):
    if not condition:
        raise ValueError(message)


def compare(source, timing, profile_path, output):
    metadata, _ = read_timeframes(source)
    plan = TimingPlan(json.loads(timing.read_text()), stop_ps=metadata['run_duration_ps'])
    slots = plan.acquisition_config()['sources']
    profile = json.loads(profile_path.read_text())
    manifest = json.loads((output / 'manifest.json').read_text())
    for key, path in (('input_sha256', source), ('timing_sha256', timing), ('profile_sha256', profile_path)):
        require(manifest[key] == digest(path), f'Manifest digest differs for {path}')
    expected = defaultdict(set)
    for frame in read_columns(source, WINDOW_COLUMNS | SIGNAL_COLUMNS):
        windows = list(zip(*(frame[name] for name in WINDOW_COLUMNS)))
        for index, cell, _, disposition, _ in zip(*(frame[name] for name in SIGNAL_COLUMNS)):
            if disposition != EMITTED:
                continue
            layer, tile, column, row = decode_cell(cell)
            slot, window, start, end, flags = windows[index]
            source_id = f'layer{layer}'
            require(slots[slot]['source_id'] == source_id and not flags, 'Invalid ROOT signal window')
            expected_window = plan.window_for(source_id, start)
            require((window, start, end) == (expected_window.index, expected_window.start_ps,
                                            expected_window.end_ps), 'ROOT window differs from timing')
            gta = profile['layers'][layer]['logical_tile_to_gta'][tile]
            key = layer, window, gta
            require((column, row) not in expected[key], f'Duplicate ROOT signal pixel in {key}')
            expected[key].add((column, row))

    results = []
    require(len(manifest['sources']) == 6, 'Expected six MXCR sources')
    for layer, entry in enumerate(manifest['sources']):
        require(entry['layer'] == layer, 'Layer order differs')
        path = output / entry['file']
        require(digest(path) == entry['sha256'], f'File digest differs for {path}')
        counts = Counter(dict.fromkeys(
            ('windows', 'records', 'empty', 'empty_windows', 'hit_packets', 'pixels', 'multi_hit', 'multi_region'), 0))
        with path.open('rb') as stream:
            header = read_header(stream)
            source_info = header.metadata['source']
            require(source_info['chip_index'] == layer and source_info['chip_name'] == entry['chip'],
                    f'Source metadata differs for {path}')
            scan = records(stream)
            now = 0
            while now < plan.stop_ps:
                window = plan.window_for(f'layer{layer}', now)
                now = window.end_ps
                if window.partial_at_start or window.partial_at_end:
                    continue
                counts['windows'] += 1
                seen = set()
                empty_tiles = 0
                for _ in range(12):
                    record = next(scan, None)
                    require(record is not None, f'Missing DATA in layer {layer}, window {window.index}')
                    packet = decode(record, verify_checksum=True)
                    gta = packet['gta']
                    key = layer, window.index, gta
                    require(gta not in seen and packet['window16'] == window.index % 65536
                            and packet['window8'] == window.index % 256, f'Unexpected tile or counter at {key}')
                    seen.add(gta)
                    hits = packet['pixels']
                    wanted = expected.pop(key, set())
                    require({(column, row) for _, column, row in hits} == wanted
                            and len(hits) == len(wanted)
                            and packet['kind'] == ('hit' if wanted else 'empty'),
                            f'MXCR pixels differ from ROOT at {key}')
                    counts['records'] += 1
                    counts['empty'] += not wanted
                    counts['hit_packets'] += bool(wanted)
                    counts['pixels'] += len(hits)
                    counts['multi_hit'] += len(hits) > 1
                    counts['multi_region'] += len({region for region, _, _ in hits}) > 1
                    empty_tiles += not wanted
                counts['empty_windows'] += empty_tiles == 12
            require(next(scan, None) is None, f'Unexpected trailing DATA in {path}')
        require(counts['records'] == entry['records'], f'DATA count differs for {path}')
        results.append(dict(layer=layer, **counts))
    require(not expected, 'Some ROOT signals had no corresponding DATA')
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('timing', type=Path)
    parser.add_argument('profile', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.source, args.timing, args.profile, args.output), indent=2))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

"""Reopen digitized ROOT and compare observations and Truth across TF partitions."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

from simulation.timeframe_export import OBSERVATION_COLUMNS, observation_rows, validate_acquisition
from simulation.timeframe_response import (DIGITIZED_SCHEMA, EMITTED, LINK_COLUMNS, PARTIAL,
                                           SIGNAL_COLUMNS, SUPPRESSED, WINDOW_COLUMNS)
from simulation.timeframe_root import read_timeframes


def _rows(columns, names):
    selected = [columns[name] for name in names]
    if len(set(map(len, selected))) != 1:
        raise ValueError(f'Inconsistent ROOT column lengths: {list(names)}')
    return list(zip(*selected))


def inspect(path, acquisition, export=None):
    sources = validate_acquisition(acquisition)
    metadata, frames = read_timeframes(path)
    if metadata['schema'] != DIGITIZED_SCHEMA:
        raise ValueError('Expected digitized timeframe schema')
    stop = metadata['run_duration_ps']
    width = metadata['tf_duration_ps']
    hit_name = metadata['response']['hit_collection']
    threshold = metadata['response']['threshold_ev']
    observations, signals, windows = {}, {}, {}
    counts = Counter()

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    for frame in frames:
        counts['timeframes'] += 1
        columns = frame['columns']
        hits = frame['hits'][hit_name]
        particles = frame['particles']
        window_rows = _rows(columns, WINDOW_COLUMNS)
        signal_rows = _rows(columns, SIGNAL_COLUMNS)
        links = defaultdict(list)
        frame_data = {}
        for slot, record in observation_rows({name: columns[name] for name in OBSERVATION_COLUMNS}, sources):
            identity = (slot, record['sequence'])
            require(identity not in observations, 'Duplicate observed source sequence')
            observations[identity] = record
            if record['kind'] == 'pixel_data':
                frame_data[identity] = record
        for slot, index, start, end, flags in window_rows:
            key = (slot, index)
            require(key not in windows and 1 <= slot < len(sources) and start < end
                    and 0 <= flags <= 3 and bool(flags & 2) == (end > stop)
                    and (start == 0 or bool(flags & 1) == (start < 0))
                    and max(0, start) // width == frame['id'],
                    'Window identity, ownership or partial flag is invalid')
            windows[key] = (start, end, flags)
            counts['partial_windows'] += bool(flags)
        for signal, hit_index in _rows(columns, LINK_COLUMNS):
            require(0 <= hit_index < len(hits) and 0 <= signal < len(signal_rows),
                    'Contribution relation points outside its frame')
            links[signal].append(hits[hit_index])
        for idx, (window_idx, cell_id, summed, disposition, sequence) in enumerate(signal_rows):
            require(0 <= window_idx < len(window_rows) and links[idx], 'Signal lacks a window or contribution')
            slot, index, start, end, flags = window_rows[window_idx]
            signal_id = slot, index, cell_id
            require(signal_id not in signals, 'Signal is stored more than once')
            expected = PARTIAL if flags else SUPPRESSED if summed < threshold else EMITTED
            require(disposition == expected and
                    summed == round(math.fsum(hit['energy_gev'] for hit in links[idx]) * 1e9),
                    'Signal sum, threshold or partial state disagrees with contributions')
            if expected == EMITTED:
                data = frame_data.pop((slot, sequence), None)
                require(data and data['signal'] == summed, 'Emitted signal has no matching DATA observation')
                counts['pixel_data'] += 1
            else:
                require(sequence == 0, 'Partial or suppressed signal carries a DATA sequence')
            contributors = []
            for hit in links[idx]:
                require(hit['cell_id'] == cell_id and start <= hit['truth_ps'] < end,
                        'Signal includes another pixel or another window')
                mc = None
                if hit['mc'] is not None:
                    particle = particles[hit['mc']]
                    require(particle['injection'] == hit['injection'] and particle['entry'] == hit['entry'],
                            'Contributor MC relation crossed injection')
                    mc = (particle['index'], particle['truth_ps'])
                contributors.append((hit['injection'], hit['entry'], hit['index'], hit['truth_ps'], mc))
                counts['contribution_links'] += 1
                counts['cross_tf_contributions'] += hit['duplicate']
            require(len(set(contributors)) == len(contributors), 'Signal contains a duplicate contribution')
            signals[signal_id] = (summed, disposition, sequence, sorted(contributors))
        require(not frame_data, 'DATA observation lacks an offline signal relation')

    observed = [record for _, record in sorted(observations.items())]
    if export is not None:
        manifest = json.loads((export / 'manifest.json').read_text())
        require(manifest['acquisition'] == acquisition, 'Export acquisition differs from public input')
        expected = defaultdict(list)
        for record in observed:
            expected[record['source_id']].append(record)
        for source in sources:
            source_id = source['source_id']
            actual = [json.loads(line) for line in (export / 'observed' / f'{source_id}.jsonl').read_text().splitlines()]
            require(actual == expected[source_id] and len(actual) == manifest['observation_counts'][source_id]
                    and all(record['sequence'] == index for index, record in enumerate(actual)),
                    'Export changed source observation content or order')
    canonical = {'observations': observed, 'windows': sorted(windows.items()), 'signals': sorted(signals.items())}
    counts['observations'] = len(observed)
    counts['signal_rows'] = len(signals)
    return canonical, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('input', 'acquisition', 'export', 'compare'):
        parser.add_argument('--' + name, type=Path, required=name in ('input', 'acquisition'))
    args = parser.parse_args()
    try:
        acquisition = json.loads(args.acquisition.read_text())
        canonical, counts = inspect(args.input, acquisition, args.export)
        if args.compare is not None:
            other, _ = inspect(args.compare, acquisition)
            if other != canonical:
                raise ValueError('Repartitioning changed canonical observations or Truth')
            counts['canonical_repartition_match'] = True
        counts['canonical_sha256'] = hashlib.sha256(
            json.dumps(canonical, separators=(',', ':'), sort_keys=True).encode()).hexdigest()
        print(json.dumps(counts, indent=2, sort_keys=True))
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

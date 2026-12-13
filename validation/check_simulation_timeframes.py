"""Compare a Composer ROOT with the original particle events through fresh readers."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from research_common import digest
from simulation.timeframe_composer import SCHEMA, quantize_ns
from simulation.timeframe_root import hit_rows, particle_rows, read_timeframes


def verify(path, source):
    import ROOT
    from podio import reading

    metadata, frames = read_timeframes(path)
    if metadata['schema'] != SCHEMA or metadata['input']['sha256'] != digest(source):
        raise ValueError('The original ROOT does not match Composer provenance')
    events = reading.get_reader(str(source)).get('events')
    counts = Counter()
    arrivals = {}
    sources = {}
    canonical = set()
    seen_hits = set()
    seen_particles = set()
    duration = metadata['tf_duration_ps']

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    for frame in frames:
        counts['timeframes'] += 1
        start = frame['start_ps']
        if not any(frame['hits'].values()) and not frame['particles'] and not frame['arrivals']:
            counts['empty_timeframes'] += 1
        for arrival in frame['arrivals']:
            injection = arrival['injection']
            require(injection not in arrivals and start <= arrival['truth_ps'] < start + duration,
                    'Duplicate or misplaced arrival')
            arrivals[injection] = arrival
            entry = arrival['entry']
            if entry not in sources:
                original = events[entry]
                mc = original.get('MCParticles')
                sources[entry] = particle_rows(mc), {
                    name: hit_rows(original.get(name), mc) for name in metadata['hit_collections']}
            expected_particles, expected_hits = sources[entry]
            counts['expected_mc'] += len(expected_particles)
            for name, rows in expected_hits.items():
                for index, row in enumerate(rows):
                    time = arrival['truth_ps'] + quantize_ns(row['time_ns'])
                    if row['time_ns'] >= 0 and 0 <= time < metadata['run_duration_ps']:
                        seen_hits.add((injection, name, index))
        for particle in frame['particles']:
            injection = particle['injection']
            arrival = arrivals[injection]
            entry = arrival['entry']
            index = particle['index']
            original = sources[entry][0][index]
            relative = quantize_ns(original['time_ns'])
            require(particle['entry'] == entry and particle['truth_ps'] == arrival['truth_ps'] + relative
                    and particle['relative_ps'] == relative and particle['pdg'] == original['pdg'],
                    'MC identity or true time differs from source')
            require(math.isclose(particle['time_ns'], (particle['truth_ps'] - start) / 1000,
                                 abs_tol=1e-7, rel_tol=1e-7), 'MC time is not relative to the saved TF')
            for relation in ('parents', 'daughters'):
                actual = [(frame['particles'][idx]['injection'], frame['particles'][idx]['index'])
                          for idx in particle[relation]]
                require(actual == [(injection, idx) for idx in original[relation]],
                        f'MC {relation} differs from source or crossed injection')
            if particle['duplicate']:
                counts['copied_mc'] += 1
            else:
                require(frame['id'] == arrival['truth_ps'] // duration and (injection, index) not in seen_particles,
                        'Canonical MC placement or identity mismatch')
                seen_particles.add((injection, index))
            counts['negative_mc_time'] += particle['time_ns'] < 0
            counts['secondary_mc_rows'] += particle['generator_status'] == 0
        for name, rows in frame['hits'].items():
            require(rows == sorted(rows, key=lambda row: (row['truth_ps'], row['injection'], row['index'])),
                    'Hit and parallel collection ordering is not canonical')
            for hit in rows:
                injection = hit['injection']
                arrival = arrivals[injection]
                entry = arrival['entry']
                index = hit['index']
                original = sources[entry][1][name][index]
                key = injection, name, index
                relative = quantize_ns(original['time_ns'])
                require(key not in canonical and hit['entry'] == entry and not hit['duplicate']
                        and hit['relative_ps'] == relative and hit['truth_ps'] == arrival['truth_ps'] + relative
                        and hit['cell_id'] == original['cell_id'] and hit['position'] == original['position']
                        and hit['energy_gev'] == original['energy_gev'],
                        'Hit identity, material data or true time differs from source')
                require(math.isclose(hit['time_ns'], (hit['truth_ps'] - start) / 1000,
                                     abs_tol=1e-7, rel_tol=1e-7), 'Hit time is not relative to the saved TF')
                canonical.add(key)
                if hit['mc'] is None:
                    require(original['mc'] is None, 'SimHit lost its MC relation')
                else:
                    particle = frame['particles'][hit['mc']]
                    require(particle['injection'] == injection and particle['index'] == original['mc'],
                            'SimHit MC relation changed or crossed injection')
                    counts['hit_mc_relations'] += 1
                counts['boundary_hits'] += hit['truth_ps'] == start
                counts['hits_after_arrival_tf'] += frame['id'] != arrival['truth_ps'] // duration
    require(canonical == seen_hits and len(seen_particles) == counts['expected_mc'],
            'Canonical SimHit or MC truth was lost or added')
    counts['arrivals'] = len(arrivals)
    counts['unique_source_entries'] = len(sources)
    counts['canonical_hits'] = len(canonical)
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--source', required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.input, args.source), indent=2, sort_keys=True))
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

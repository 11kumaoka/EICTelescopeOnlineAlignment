"""Assign particle-event truth to half-open Simulation Timeframes."""
import argparse
from collections import Counter
from fractions import Fraction
import json
import math
from pathlib import Path
import random

from research_common import REPO, digest, done, write_json
from simulation.beam_profile import load_beam_profile
from simulation.timeframe_root import (checked_integer, empty_frame, hit_rows, particle_rows,
                                       write_timeframes)

SCHEMA = 'simulation-timeframe-v1'


def quantize_ns(value):
    """Round the represented binary ns value to nearest ps, with ties to even."""
    if not math.isfinite(value):
        raise ValueError('Non-finite event-relative time')
    return checked_integer(round(Fraction(value) * 1000))


def _keys(config, required, optional=()):
    if not isinstance(config, dict) or not set(required) <= config.keys() <= set(required) | set(optional):
        raise ValueError(f'Invalid or unsupported configuration keys (required: {sorted(required)})')


def _multiplicity_weights(probabilities):
    if not isinstance(probabilities, dict) or not probabilities:
        raise ValueError('probabilities must be a nonempty object')
    weighted = []
    for key, probability in probabilities.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or (len(key) > 1 and key.startswith('0'))):
            raise ValueError('Probability keys must be canonical nonnegative decimal counts')
        count = checked_integer(int(key), 'u64')
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            raise ValueError('Each multiplicity probability must be a finite number in [0, 1]')
        weighted.append((count, probability))
    if not math.isclose(math.fsum(weight for _, weight in weighted), 1.,
                        rel_tol=0., abs_tol=1e-12):
        raise ValueError('Multiplicity probabilities must sum to 1')
    return sorted(weighted)


def load_config(config):
    _keys(config, ('schema', 'tf_duration_ps', 'tf_count', 'arrival'),
          ('run_duration_ps', 'allow_reuse'))
    if config['schema'] != 'simulation-timeframe-arrival-v1':
        raise ValueError('Unsupported arrival schema')
    duration = checked_integer(config['tf_duration_ps'])
    count = checked_integer(config['tf_count'])
    if duration <= 0 or count <= 0:
        raise ValueError('TF duration and count must be positive')
    stop = checked_integer(duration * count)
    if 'run_duration_ps' in config and checked_integer(config['run_duration_ps']) != stop:
        raise ValueError('Run extent differs from TF count × duration')
    allow_reuse = config.get('allow_reuse', False)
    if type(allow_reuse) is not bool:
        raise ValueError('allow_reuse must be boolean')
    arrival = config['arrival']
    model = arrival.get('model') if isinstance(arrival, dict) else None
    if model == 'explicit':
        _keys(arrival, ('model', 'times_ps'), ('entries',))
        times = arrival['times_ps']
        entries = arrival.get('entries')
        if not isinstance(times, list) or any(not 0 <= checked_integer(value) < stop for value in times):
            raise ValueError('Explicit arrival times must be in [0, run duration)')
        if any(left > right for left, right in zip(times, times[1:])):
            raise ValueError('Explicit arrivals must be ordered; ties retain schedule order')
        if 'entries' in arrival:
            if not allow_reuse or not isinstance(entries, list) or len(entries) != len(times):
                raise ValueError('Explicit entry selection requires allow_reuse and one entry per arrival')
            for entry in entries:
                checked_integer(entry, 'u64')
    elif model == 'poisson':
        _keys(arrival, ('model', 'rate_hz', 'seed'))
        rate = arrival['rate_hz']
        if type(rate) not in (float, int) or not math.isfinite(rate) or rate < 0 or (rate and rate / 1e12 == 0):
            raise ValueError('Arrival rate must be a finite nonnegative rate in incident particles/s')
        checked_integer(arrival['seed'], 'u64')
    elif model == 'fixed_multiplicity':
        _keys(arrival, ('model', 'particles_per_tf', 'seed'))
        checked_integer(arrival['particles_per_tf'], 'u64')
        checked_integer(arrival['seed'], 'u64')
    elif model == 'multiplicity_distribution':
        _keys(arrival, ('model', 'probabilities', 'seed'))
        _multiplicity_weights(arrival['probabilities'])
        checked_integer(arrival['seed'], 'u64')
    else:
        raise ValueError('Supported arrival models are explicit, poisson, fixed_multiplicity and multiplicity_distribution')
    return duration, count, stop


def schedule(config, stop):
    arrival = config['arrival']
    if arrival['model'] == 'explicit':
        yield from zip(arrival['times_ps'], arrival.get('entries', range(len(arrival['times_ps']))))
    elif arrival['model'] == 'poisson':
        if not arrival['rate_hz']:
            return
        rng = random.Random(arrival['seed'])
        time = Fraction(0)
        index = 0
        while True:
            gap = rng.expovariate(arrival['rate_hz'] / 1e12)
            if not math.isfinite(gap):
                return
            time += Fraction(gap)
            stamp = round(time)
            if stamp >= stop:
                return
            yield checked_integer(stamp), index
            index += 1

    else:
        rng = random.Random(arrival['seed'])
        duration = config['tf_duration_ps']
        entry = 0
        if arrival['model'] == 'multiplicity_distribution':
            counts, weights = zip(*_multiplicity_weights(arrival['probabilities']))
        for start in range(0, stop, duration):
            count = (rng.choices(counts, weights=weights)[0]
                     if arrival['model'] == 'multiplicity_distribution' else arrival['particles_per_tf'])
            # Sample integer picoseconds directly to preserve the half-open boundary.
            for offset in sorted(rng.randrange(duration) for _ in range(count)):
                yield start + offset, entry
                entry += 1


def compose(config, event_at, event_count, collections, ledger, counters):
    """Stream TFs with a watermark at the next arrival; retain only pending future TFs."""
    duration, count, stop = load_config(config)
    allow_reuse = config.get('allow_reuse', False)

    def frame_at(tf):
        if tf not in pending:
            pending[tf] = empty_frame(tf, checked_integer(tf * duration), duration, collections)
        return pending[tf]

    pending = {}
    arrivals = enumerate(schedule(config, stop))
    upcoming = next(arrivals, None)
    for tf in range(count):
        end = checked_integer((tf + 1) * duration)
        while upcoming is not None and upcoming[1][0] < end:
            injection, (arrival, entry) = upcoming
            injection = checked_integer(injection, 'u64')
            if entry >= event_count:
                if not allow_reuse or event_count == 0 or 'entries' in config['arrival']:
                    ledger({'kind': 'rejected_arrival', 'reason': 'source_exhausted',
                            'injection': injection, 'entry': entry, 'truth_ps': arrival})
                    raise ValueError(f'Input particle-event source exhausted at injection {injection}, entry {entry}')
                entry %= event_count
            identity = {'injection': injection, 'entry': entry}
            frame_at(tf)['arrivals'].append(dict(identity, truth_ps=arrival))
            ledger(dict(identity, kind='arrival', truth_ps=arrival, owner_tf=tf))
            counters['arrivals'] += 1
            try:
                particles, hits = event_at(entry)
                particle_times = [quantize_ns(row['time_ns']) for row in particles]
                particle_truth = [checked_integer(arrival + value) for value in particle_times]
            except (ValueError, RuntimeError, KeyError) as error:
                ledger(dict(identity, kind='invalid_event', reason=str(error), truth_ps=arrival))
                raise
            if not any(hits.values()):
                counters['arrivals_without_hits'] += 1
            offsets = {}

            def add_mc(destination):
                if destination not in offsets:
                    target = frame_at(destination)['particles']
                    offset = offsets[destination] = len(target)
                    for index, row in enumerate(particles):
                        target.append(dict(row, **identity, index=index, relative_ps=particle_times[index],
                                           truth_ps=particle_truth[index],
                                           owner_tf=tf, duplicate=tf != destination,
                                           parents=[offset + idx for idx in row['parents']],
                                           daughters=[offset + idx for idx in row['daughters']]))
                return offsets[destination]

            add_mc(tf)
            for name, rows in hits.items():
                for index, row in enumerate(rows):
                    try:
                        relative = quantize_ns(row['time_ns'])
                        truth = checked_integer(arrival + relative)
                    except ValueError as error:
                        ledger(dict(identity, kind='invalid_hit', collection=name,
                                    index=index, reason=str(error)))
                        raise
                    if row['time_ns'] < 0 or not 0 <= truth < stop:
                        reason = 'before_event_origin' if row['time_ns'] < 0 else 'outside_run'
                        counters[reason] += 1
                        ledger(dict(identity, kind='excluded_hit', collection=name, index=index,
                                    reason=reason, truth_ps=truth))
                        continue
                    owner = truth // duration
                    offset = add_mc(owner)
                    frame_at(owner)['hits'][name].append(
                        dict(row, **identity, index=index, truth_ps=truth, relative_ps=relative,
                             owner_tf=owner, duplicate=False,
                             mc=None if row['mc'] is None else offset + row['mc']))
                    counters['hits'] += 1
            upcoming = next(arrivals, None)
        frame = frame_at(tf)
        for rows in frame['hits'].values():
            rows.sort(key=lambda row: (row['truth_ps'], row['injection'], row['index']))
        if not frame['arrivals'] and not frame['particles'] and not any(frame['hits'].values()):
            counters['empty_tfs'] += 1
        yield pending.pop(tf)


def run(input_path, geometry, profile_path, config_path, output):
    import ROOT
    import edm4hep
    import podio
    from podio import reading

    config = json.loads(config_path.read_text())
    duration, count, stop = load_config(config)
    profile = load_beam_profile(profile_path)
    reader = reading.get_reader(str(input_path))
    events = reader.get('events')
    if not len(events):
        raise ValueError('Input ROOT requires a particle-event schema with at least one entry')
    first = events[0]
    collections = sorted(name for name in first.getAvailableCollections()
                         if first.get(name).getTypeName() == b'edm4hep::SimTrackerHitCollection')
    if not collections:
        raise ValueError('Input ROOT contains no SimTrackerHit collections')
    del first

    def event_at(entry):
        frame = events[entry]
        mc_collection = frame.get('MCParticles')
        particles = particle_rows(mc_collection)
        primaries = [row for row in particles if row['generator_status'] == 1]
        if len(primaries) != 1 or primaries[0]['time_ns'] != 0 or primaries[0]['pdg'] != profile.pdg_id:
            raise ValueError(f'Entry {entry} requires one configured status-1 primary at event t0 = 0 ns')
        delta = [a - b for a, b in zip(primaries[0]['vertex'], profile.origin_mm)]
        if not math.isclose(math.fsum(a * b for a, b in zip(delta, profile.forward_axis)), 0., abs_tol=1e-6):
            raise ValueError(f'Entry {entry} primary does not lie on the specified beam generation plane')
        return particles, {name: hit_rows(frame.get(name), mc_collection) for name in collections}

    files = {'input': input_path, 'geometry': geometry, 'beam_profile': profile_path,
             'arrival_configuration': config_path}
    metadata = {'schema': SCHEMA, 'tf_duration_ps': duration, 'tf_count': count,
                'run_duration_ps': stop, 'hit_collections': collections, 'columns': {},
                'time': {'unit': 'ps', 'origin': 'run_start', 'edm_time_unit': 'ns',
                         'edm_time_origin': 'stored_tf_start', 'rounding': 'nearest_ties_even',
                         'input_primary_time_ns': 0, 'arrival_plane_origin_mm': profile.origin_mm,
                         'arrival_plane_normal_global': profile.forward_axis},
                'software': {'root': str(ROOT.gROOT.GetVersion()), 'podio': podio.__version__,
                             'edm4hep': edm4hep.__version__,
                             'composer_sha256': digest(Path(__file__)),
                             'root_io_sha256': digest(Path(__file__).with_name('timeframe_root.py'))},
                'configuration': config,
                **{key: {'path': str(path), 'sha256': digest(path)} for key, path in files.items()}}
    if 'MosaixHits' in collections:
        receipt_path = input_path.parent / 'complete.json'
        receipt_sha = digest(receipt_path)
        receipt = json.loads(receipt_path.read_text())
        if (receipt.get('passed') is not True or receipt.get('stage') != 'mosaix-generated-transport'
                or collections != ['MosaixHits'] or receipt.get('collection') != 'MosaixHits'
                or receipt.get('geometry_sha256') != metadata['geometry']['sha256']
                or receipt['output_hashes'].get('events.edm4hep.root') != metadata['input']['sha256']
                or receipt['output_hashes'].get('beam_profile.json') != metadata['beam_profile']['sha256']):
            raise ValueError('MOSAIX ROOT, compact and beam profile must match the transport receipt')
        files['mosaix_transport_receipt'] = receipt_path
        metadata['mosaix_transport_receipt'] = {'path': str(receipt_path), 'sha256': receipt_sha}
    output.mkdir(parents=True)
    counters = Counter()
    with (output / 'arrival_ledger.jsonl').open('x') as stream:
        def ledger(row):
            stream.write(json.dumps(row, sort_keys=True) + '\n')
        target = output / 'sim_timeframes.root'
        write_timeframes(target, metadata, compose(config, event_at, len(events), collections, ledger, counters))
    if any(digest(path) != metadata[key]['sha256'] for key, path in files.items()):
        raise ValueError('Input changed during composition')
    write_json(output / 'configuration.json', metadata)
    write_json(output / 'summary.json', {key: counters[key] for key in
               ('arrivals', 'arrivals_without_hits', 'hits', 'empty_tfs', 'before_event_origin', 'outside_run')})
    done(output, passed=True, tf_count=count, root_sha256=digest(target))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('input', 'geometry', 'beam-profile', 'config', 'output-dir'):
        parser.add_argument('--' + option, type=Path, required=True)
    args = parser.parse_args()
    target = args.output_dir.resolve()
    if target == REPO / 'result' or not target.is_relative_to(REPO / 'result'):
        parser.error('Use a new child directory of result/')
    try:
        run(args.input.resolve(), args.geometry.resolve(), args.beam_profile.resolve(), args.config.resolve(), target)
    except (OSError, ValueError, RuntimeError, KeyError, OverflowError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

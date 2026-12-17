"""Evaluate MOSAIX event identification with offline simulation truth."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path

from geometry.mosaix import READOUT, decode, encode
from mosaixReplayer.mxcr_export import response_plan
from mosaixReplayer.mxcr_mixed import read_mixed_profile
from research_common import digest, write_json
from simulation.timeframe_response import EMITTED
from simulation.timeframe_root import read_timeframes
from validation.check_direct_mxcr import run


def observed_truth(response, profile, plan):
    # Mirror the mixed-export Window numbering, independently of the event
    # builder and without consuming the sender's arrival schedule.
    shifts = [source['initial_window'] - plan.window_for(f'layer{i}', 0).index
              for i, source in enumerate(profile['layers'])]
    _, frames = read_timeframes(response)
    truth = {}
    for frame in frames:
        columns = frame['columns']
        contributions = defaultdict(set)
        for signal, index in zip(columns['ContributionSignal'], columns['ContributionHit'], strict=True):
            hit = frame['hits'][READOUT][index]
            if hit['mc'] is None:
                continue
            particle = frame['particles'][hit['mc']]
            if particle['generator_status'] == 1:
                contributions[signal].add((particle['injection'], particle['entry'], particle['index']))
        for i, (window, cell, disposition) in enumerate(zip(
                columns['SignalWindow'], columns['SignalCellID'], columns['SignalDisposition'], strict=True)):
            if disposition == EMITTED:
                layer = decode(cell)[0]
                key = columns['WindowIndex'][window] + shifts[layer], cell
                if key in truth:
                    raise ValueError(f'Duplicate response pixel {key}')
                truth[key] = contributions[i]
    return truth


def json_lines(path):
    with path.open() as stream:
        yield from map(json.loads, stream)


def eligible_primaries(parents, truth):
    eligible = set()
    published = set()
    for doc in parents:
        layers_by_particle = defaultdict(set)
        for layer in range(6):
            for window in doc['frame']['layers'][f'layer{layer}']['windows']:
                for hit in window['hits'] + window['late_hits']:
                    cell = encode(layer, hit['tile'], hit['pixel_x'], hit['pixel_z'])
                    key = window['absolute_window'], cell
                    if key in published:
                        raise ValueError(f'Pixel published more than once: {key}')
                    published.add(key)
                    for particle in truth[key]:
                        layers_by_particle[particle].add(layer)
        eligible.update(particle for particle, layers in layers_by_particle.items() if len(layers) >= 3)
    return eligible, published


def measure(children, truth, eligible):
    matches = Counter()
    unmatched = 0
    purity_sum = 0.
    for child in children:
        layers_by_particle = defaultdict(set)
        observations_by_particle = Counter()
        hits = child['hits']
        for hit, rec in zip(hits, child['recHits'], strict=True):
            key = hit['nominalWindow']['absoluteWindow'], rec['cellID']
            for particle in truth[key]:
                layers_by_particle[particle].add(hit['layer'])
                observations_by_particle[particle] += 1
        # Require the same number of distinct truth layers as the event
        # candidate requirement. A tie is left ambiguous for validation.
        scores = Counter({p: len(layers) for p, layers in layers_by_particle.items() if len(layers) >= 3})
        best = scores.most_common(2)
        if not best or (len(best) == 2 and best[0][1] == best[1][1]):
            unmatched += 1
            purity_sum += max(observations_by_particle.values(), default=0) / len(hits)
            continue
        particle = best[0][0]
        matches[particle] += 1
        purity_sum += observations_by_particle[particle] / len(hits)

    matched = sum(matches.values())
    total = matched + unmatched
    return dict(
        eligible_primaries=len(eligible),
        identified_primaries=len(eligible & matches.keys()),
        physics_events=total,
        matched_events=matched,
        unmatched_or_ambiguous_events=unmatched,
        duplicate_events=matched - len(matches),
        efficiency=len(eligible & matches.keys()) / len(eligible) if eligible else None,
        event_purity=matched / total if total else None,
        mean_hit_purity=purity_sum / total if total else None,
        duplicate_rate=(matched - len(matches)) / matched if matched else None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('response', 'timing', 'profile', 'export', 'compact', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--build', type=Path, default=Path('build/mosaix-splitting'))
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error('--threads must be positive')

    manifest = json.loads((args.export / 'manifest.json').read_text())
    for field, path in (('input_sha256', args.response), ('timing_sha256', args.timing),
                        ('profile_sha256', args.profile)):
        if manifest[field] != digest(path):
            raise ValueError(f'Simulation provenance differs for {path}')
    _, _, plan = response_plan(args.response, args.timing)
    truth = observed_truth(args.response, read_mixed_profile(args.profile), plan)
    output = args.output.resolve()
    runtime = run(
        args.export, output, args.build, threads=args.threads, audit_parent=False,
        extra_plugins=('dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam',
                       'MosaixSplitting', 'MosaixChildAudit'),
        extra_parameters=(f'-Pdd4hep:xml_files={args.compact.resolve()}',
                          f'-Pmosaix_child_audit:output={output / "children.jsonl"}'),
        eicrecon_env={'LD_LIBRARY_PATH': f'{args.build.resolve()}:{os.environ.get("LD_LIBRARY_PATH", "")}'},
    )
    eligible, published = eligible_primaries(json_lines(output / 'builder/parents.jsonl'), truth)
    result = measure(json_lines(output / 'children.jsonl'), truth, eligible)
    elapsed = runtime['seconds_through_eicrecon_exit']
    result.update(threads=args.threads, published_timeframes=runtime['frames'],
                  published_pixels=len(published),
                  response_pixels=len(truth), seconds_through_eicrecon_exit=elapsed,
                  parent_tf_per_second=runtime['frames'] / elapsed,
                  physics_events_per_second=result['physics_events'] / elapsed)
    write_json(output / 'identification_metrics.json', result)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()

"""Offline occupancy stress test on frozen nominal parent RecHits."""
import argparse
from itertools import product
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import (
    estimate, prepare, reference_pairs, require_layers, rotation)
from geometry.mosaix import Geometry, COLUMNS, ROWS, TILES, encode
from research_common import digest, write_json
from validation.check_mosaix_coarse import shifts, transformed, values

# Probability of a second particle per window, Poisson noise per layer/window,
# independent loss per signal RecHit. Separate seeds keep the grouping paired.
CASES = [(p, 0, 0) for p in (0, .25, .5, .75, 1)] + [
    (0, n, 0) for n in (.05, .2, .5, 1)] + [
    (0, 0, d) for d in (.05, .1, .2, .5)] + [
    (.25, .1, .1), (.5, .2, .2), (1, .2, .2)]


def overlay(events, probability, noise, loss, seed):
    multi, drop, counts, pixels = [np.random.default_rng(s) for s in np.random.SeedSequence(seed).spawn(4)]
    geo = Geometry()
    data, groups = [], []
    first = 0
    while first < len(events):
        stop = min(first+1+int(multi.random() < probability), len(events))
        tf = len(data)
        start = [2000*tf, 40000000]
        hits = {}
        for event in events[first:stop]:
            for hit in event['hits']:
                if drop.random() >= loss:
                    hits[hit['cell']] = dict(hit, start=start)
        for layer, count in enumerate(counts.poisson(noise, 6)):
            for _ in range(count):
                address = (layer, int(pixels.integers(TILES)), int(pixels.integers(COLUMNS)),
                           int(pixels.integers(ROWS)))
                cell = encode(*address)
                hits.setdefault(cell, dict(layer=layer, cell=cell, start=start, duration=[2000, 40000000],
                                           xyz=geo.pixel_global(*address)))
        data.append(dict(tf=tf, hits=list(hits.values())))
        groups.append(range(first, stop))
        first = stop
    return data, groups


def correct(truth, groups, ref, cell=None):
    tf, left, right = ref
    ids = {left, right} if cell is None else {left, right, cell}
    return any(ids <= truth[i] for i in groups[tf])


def evaluate(events, truth, case, seed):
    data, groups = overlay(events, *case, seed)
    refs, pairs = reference_pairs(data)
    stats = dict(case=case, seed=seed, particles=len(events), windows=len(data), references=len(refs),
                 good_refs=sum(correct(truth, groups, ref) for ref in refs), batches=[])
    offsets = shifts(10000, -10000, 5, True)
    corners = np.array(list(product([-13.0284, 13.0284], [-10.1176, 10.1176])))
    for start in range(0, len(refs)-999, 1000):
        first = groups[refs[start-1, 0]].stop if start else 0
        stop = groups[refs[start+999, 0]].stop
        row = dict(particles=stop-first, layers={})
        stats['batches'].append(row)
        try:
            require_layers(pairs)
            for i, p in pairs.items():
                v = offsets[i]
                part = transformed(p.subset((p.window >= start) & (p.window < start+1000)), v)
                if not len(part.window):
                    raise ValueError('Empty layer')
                begin = perf_counter()
                fit, used = estimate(part, v[:2])
                seconds = perf_counter()-begin
                err = v+values(fit)
                good = sum(correct(truth, groups, refs[j], c)
                           for j, c in zip(part.window[used], part.cell[used]))
                edge = np.linalg.norm(corners @ rotation(err[2]).T+err[:2]-corners, axis=1).max()
                row['layers'][i] = dict(fit=fit, correct=good, seconds=seconds,
                                        edge_um=1000*edge, closure=(1000*err).tolist())
        except ValueError as exc:
            row['rejected'] = str(exc)
    valid = [b for b in stats['batches'] if 'rejected' not in b]
    if valid:
        rows = [x for b in valid for x in b['layers'].values()]
        matched = sum(r['fit']['matched'] for r in rows)
        good = sum(r['correct'] for r in rows)
        stats.update(valid=len(valid), matched=matched, good=good, wrong_rate=1-good/matched,
                     per_reference=good/(4000*len(valid)),
                     rms=np.sqrt(np.mean(np.square([r['closure'] for r in rows]), axis=0)).tolist(),
                     max_edge_um=max(r['edge_um'] for r in rows),
                     mean_particles=np.mean([b['particles'] for b in valid]))
    return stats


def run(output):
    base = Path('result/coarse/base')
    inputs = Path('result/inputs')
    manifest, _, _ = prepare(base)
    primary = read(inputs/'primary.json')
    if (primary['sha256'] != digest(inputs/'events.edm4hep.root')
            or manifest['stream_sha256'] != digest(inputs/'training.jsonl')):
        raise ValueError('Input identity mismatch')
    truth = list(map(set, primary['events']))
    with (base/'windows.jsonl').open() as source:
        events = sorted(map(json.loads, source), key=lambda e: e['tf'])
    if len(events) != len(truth):
        raise ValueError('Truth count mismatch')
    rows = []
    for case in CASES:
        result = evaluate(events, truth, case, 230201)
        print({k: v for k, v in result.items() if k != 'batches'}, flush=True)
        rows.append(result)
    write_json(output, dict(manifest=manifest, primary=digest(inputs/'primary.json'), rows=rows))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    run(parser.parse_args().output)

"""Offline-only MOSAIX window correlation. Never publishes an alignment candidate."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import time

import numpy as np

from calibration.alignment.mosaix import layer_sets, settings
from geometry.mosaix import decode
from research_common import digest, write_json


@dataclass
class Pairs:
    window: np.ndarray
    measured: np.ndarray
    predicted: np.ndarray
    cell: np.ndarray

    def subset(self, mask):
        return Pairs(self.window[mask], self.measured[mask], self.predicted[mask], self.cell[mask])


def synchronized(event, fixed=(0, 5)):
    """Same TF, same rational start and width. Never match by timestamp rounding."""
    groups = defaultdict(lambda: [[] for _ in range(6)])
    for h in event['hits']:
        layer = h['layer']
        key = Fraction(*h['start']), Fraction(*h['duration'])
        if key[1] <= 0 or decode(h['cell'])[0] != layer or not np.isfinite(h['xyz']).all():
            raise ValueError('Invalid integration window or RecHit')
        groups[key][layer].append(h)
    for _, layers in sorted(groups.items()):
        # Do not seed on ambiguous endpoints, even if there is a narrow peak.
        if len(layers[fixed[0]]) == len(layers[fixed[1]]) == 1:
            yield layers


def prepare(folder, identity=None):
    manifest = json.loads((folder/'manifest.json').read_text())
    source = folder/'windows.jsonl'
    if digest(source) != manifest['windows_sha256'] or digest(folder/'parent.xml') != manifest['geometry_sha256']:
        raise ValueError('Changed input or geometry')
    data = {}
    with source.open() as stream:
        for event in map(json.loads, stream):
            if event['tf'] in data or event['version'] != 0:
                raise ValueError('Duplicate TF or non-static geometry')
            data[event['tf']] = event
    if set(data) != set(range(manifest['frames'])) or len({e['run'] for e in data.values()}) != 1:
        raise ValueError('Incomplete replay or mixed runs')
    refs, rows = reference_pairs(data, identity)
    require_layers(rows, identity)
    return manifest, refs, rows


def reference_pairs(data, identity=None):
    """Build correlations from TF-indexed, synchronized parent RecHits."""
    refs = []
    fixed, targets = layer_sets(identity or {})
    rows = {i: [] for i in targets}
    for tf in range(len(data)):
        for layers in synchronized(data[tf], fixed):
            left, right = (layers[i][0] for i in fixed)
            a, b = np.array(left['xyz']), np.array(right['xyz'])
            if b[0] <= a[0] or np.linalg.norm(b[1:]-a[1:]) > .1*(b[0]-a[0]):
                continue
            index = len(refs)
            refs.append((tf, left['cell'], right['cell']))
            for layer, out in rows.items():
                for h in layers[layer]:
                    x, y, z = h['xyz']
                    if (np.sign(x-a[0]) != np.sign(layer-fixed[0]) or
                            np.sign(x-b[0]) != np.sign(layer-fixed[1])):
                        raise ValueError('Inconsistent physical layer ordering')
                    pred = a[1:] + (b[1:]-a[1:])*((x-a[0])/(b[0]-a[0]))
                    out.append((index, (y, z), pred, h['cell']))
    return np.asarray(refs, dtype=np.int64).reshape(-1, 3), {
        i: Pairs(*map(np.asarray, zip(*r))) for i, r in rows.items() if r}


def require_layers(rows, identity=None):
    if set(rows) != set(layer_sets(identity or {})[1]):
        raise ValueError('Missing endpoint references or intermediate layer')


def peak(residual):
    # Accumulate 0.1 mm bins and integrate a 3x3 neighborhood to avoid bin-edge bias.
    hist, edges, _ = np.histogram2d(*residual.T, bins=300, range=[(-15., 15.)]*2)
    sums = hist.cumsum(axis=0).cumsum(axis=1)
    sums = np.pad(sums, ((1, 0), (1, 0)), mode='constant')
    scores = sums[3:, 3:]-sums[:-3, 3:]-sums[3:, :-3]+sums[:-3, :-3]
    i, j = np.unravel_index(scores.argmax(), scores.shape)
    height = scores[i, j]
    scores[max(0,i-4):i+5, max(0,j-4):j+5] = 0
    if height < 30 or scores.max() >= .6*height:
        raise ValueError('Insufficient or ambiguous correlation peak')
    return edges[[i+1, j+1]]+.05


def rotation(angle):
    c, s = np.cos(angle), np.sin(angle)
    return np.array([[c, -s], [s, c]])


def estimate(pairs, pivot):
    """Fit reference = pivot + R_x * (RecHit - pivot) + translation."""
    x = pairs.measured - pivot
    y = pairs.predicted - pivot
    mode = peak(x-y)
    turn, delta = np.eye(2), -mode
    # One nearest hit per reference. Omit close ties rather than double counting.
    for gate in (.25, .10, .08, .08, .08, .08):
        distances = np.linalg.norm(x @ turn.T + delta - y, axis=1)
        best = np.full(pairs.window.max()+1, np.inf)
        np.minimum.at(best, pairs.window, distances)
        close = distances <= best[pairs.window]+.005
        multiplicity = np.bincount(pairs.window[close], minlength=len(best))
        use = close & (distances < gate) & (multiplicity[pairs.window] == 1)
        if use.sum() < 30:
            raise ValueError('Too few unambiguous matches')
        a, b = x[use], y[use]
        weights = np.minimum(1., .03/np.maximum(distances[use], 1e-12))
        ca, cb = (np.average(v, axis=0, weights=weights) for v in (a, b))
        u, v = a-ca, b-cb
        if np.average(np.sum(u*u, axis=1), weights=weights) < 1.:
            raise ValueError('Insufficient angular leverage')
        angle = np.arctan2(weights @ (u[:,0]*v[:,1]-u[:,1]*v[:,0]), weights @ (u*v).sum(axis=1))
        turn = rotation(angle)
        delta = cb-turn @ ca
    # Sandwich covariance for the weighted estimating equations, grouped by reference.
    moved = a @ turn.T
    residual = moved+delta-b
    jac = np.zeros((len(a), 2, 3))
    jac[:, :, :2] = np.eye(2)
    jac[:, :, 2] = moved[:, ::-1]*[-1., 1.]
    bread = np.linalg.inv(np.einsum('nji,njk,n->ik', jac, jac, weights))
    scores = np.einsum('nji,nj,n->ni', jac, residual, weights)
    covariance = bread @ (scores.T @ scores) @ bread.T
    return dict(peak_mm=mode.tolist(), translation_mm=[0., *delta.tolist()],
                rotation_vector_rad=[float(angle), 0., 0.], matched=int(use.sum()),
                errors_y_z_rx=np.sqrt(covariance.diagonal()).tolist(),
                covariance=covariance.tolist(), residual_rms_mm=np.sqrt((residual**2).mean(axis=0)).tolist()), use


def reference_quality(refs, fixed, fits):
    """Conservative trial eligibility for the 50 mm pitch MOSAIX telescope."""
    from collections import Counter
    return dict(complete=len(refs)>=1000, lever_arm=fixed[1]-fixed[0]>=2,
                occupancy=bool(len(refs)) and all(
                    max(Counter(column).values()) <= .1*len(refs) for column in refs[:,1:].T),
                matches=bool(fits) and all(e['matched']>=.5*len(refs) for e in fits.values()),
                sensitivity=bool(fits) and all(
                    np.all(np.asarray(e['errors_y_z_rx']) <= [.003,.003,.0005]) for e in fits.values()))


def batch(pairs, pivots, start, count=1000):
    result = {}
    for i, p in pairs.items():
        part = p.subset((p.window >= start) & (p.window < start+count))
        result[str(i)] = estimate(part, pivots[i][1:])[0]
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--alignment-config', type=Path)
    args = parser.parse_args()
    identity = settings(args.alignment_config) if args.alignment_config else {}
    start = time.perf_counter()
    manifest, refs, pairs = prepare(args.folder, identity)
    prepared = time.perf_counter()
    batches = [batch(pairs, manifest['pivots'], i) for i in range(0, len(refs)-999, 1000)]
    if not batches:
        raise ValueError('No complete 1000-reference batch')
    quality = [reference_quality(refs[j*1000:(j+1)*1000],layer_sets(identity)[0],fits)
               for j,fits in enumerate(batches)]
    write_json(args.output, dict(quality=quality, mode='offline_diagnostic', applied=False, version=0, source=manifest,
               fixed_layers=layer_sets(identity)[0], target_layers=list(pairs),
               config_sha256=digest(args.alignment_config) if args.alignment_config else None,
               references=len(refs), units=['mm', 'mm', 'rad'], batch_size=1000, batches=batches,
               preparation_seconds=prepared-start, fit_seconds=time.perf_counter()-prepared))

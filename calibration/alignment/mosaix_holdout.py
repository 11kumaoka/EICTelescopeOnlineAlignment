"""Paired checks on frozen, independent active-plane simulation frames. No global fit."""
from collections import Counter, defaultdict
import copy
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import geometry, layer_moves, settings, model
from calibration.alignment.mosaix_approval import read
from calibration.reconstruction.mosaix import audit, reconstruct
from research_common import digest


def input_mask(path):
    with Path(path).open() as stream:
        mask = json.loads(stream.readline()).get('active_layer_mask', 63)
    if type(mask) is not int or not 0 < mask <= 63 or mask.bit_count() < 4:
        raise ValueError('Invalid alignment readout mask')
    return mask


def frames(path, mask=63):
    with path.open() as stream:
        for index, line in enumerate(stream):
            if line.strip() == f'EOS {index}' and not stream.read().strip():
                return
            data = json.loads(line)
            if 'timeframe_id' in data:
                # Same private JSONL consumed by MosaixMxtfSender, before wire encoding.
                if data['timeframe_id'] != index or data.get('active_layer_mask', 63) != mask:
                    raise ValueError('Invalid MXTF training frame')
                layers = [[] for _ in range(6)]
                for layer, tile, col, row, window in data['hits']:
                    if not 0 <= layer < 6 or not mask & (1 << layer) or not 0 <= window < 12:
                        raise ValueError('Invalid periodic MXTF hit')
                    layers[layer].append((tile, col, row))
                yield data['run'], index, [hits for i, hits in enumerate(layers) if mask & (1 << i)]
                continue
            frame = data['frame']
            if mask != 63 or frame['index'] != index or len(frame['layers']) != 6:
                raise ValueError('Invalid simulation frame')
            layers = []
            for layer in range(6):
                windows = frame['layers'][f'layer{layer}']['windows']
                layers.append([(h['tile'], h['pixel_x'], h['pixel_z']) for w in windows for h in w['hits']])
            yield data['run'], index, layers
    raise ValueError('Missing EOS')


def disjoint(training, holdout):
    # Require independent run IDs and exclude any possible matching active-plane
    # track, including in multi-track frames and copies with renumbered TF IDs.
    runs = set()
    pixels = defaultdict(set)
    mask = input_mask(training)
    for run, tf, layers in frames(training, mask):
        runs.add(run)
        if all(layers):
            for layer, hits in enumerate(layers):
                for hit in hits:
                    pixels[layer, hit].add(tf)
    clean = set()
    count = 0
    holdout_runs = set()
    for run, tf, layers in frames(holdout, mask):
        holdout_runs.add(run)
        count += 1
        if all(len(hits) == 1 for hits in layers):
            clean.add(tf)
        if all(layers):
            matches = [set().union(*(pixels.get((i, h), ()) for h in hits)) for i, hits in enumerate(layers)]
            if set.intersection(*matches):
                raise ValueError('Shared active-layer hit combination')
    if not pixels or len(runs) != 1 or len(holdout_runs) != 1 or runs & holdout_runs or not clean:
        raise ValueError('Require separate training and holdout simulation runs')
    return clean, dict(training_run=runs.pop(), holdout_run=holdout_runs.pop(), particles=count,
                       training_sha256=digest(training), holdout_sha256=digest(holdout), shared_tracks=0)


def restore(config, snapshot):
    for rotations in snapshot.get('rotation_history_rad', []):
        config['updates'].append({key: dict(translation_mm=[0.]*3, rotation_vector_rad=r)
                                  for key, r in rotations.items()})
    # Translations of the pivot are global, independent of the ordered rotations.
    moves = snapshot['cumulative_mm']
    config['updates'].append({str(layer): dict(translation_mm=moves[str(layer)],
                                              rotation_vector_rad=[0., 0., 0.])
                              for layer in moves})


def replay(folder, config, stream, n, args, extra=(), *, mxtf=False):
    folder.mkdir()
    model = geometry(config)
    model.write_xml(folder/'reconstruction.xml', acts_metadata=True)
    run = next(frames(stream, input_mask(stream)))[0] if mxtf else 42
    reconstruct(args.build, args.provider, folder, stream, n, 15, extra=extra, mxtf=mxtf, run_number=run)
    _, stats = audit(folder, n)
    return read_tracks(folder, model, n, stats)


def read_tracks(folder, model, n, stats):
    """Project recorded residuals into global Y/Z for a static snapshot."""
    basis = {}
    for s in read(folder/'mille/surfaces.json'):
        rot = model.tile_pose(s['layer'], s['tile']).rotation
        basis[s['surface']] = s['layer'], 1000*np.asarray(rot)[1:, :2]
    resolved, selected = [], []
    # Per-primary contributions to the two ratios. Preserve empty frames.
    totals = np.zeros((n, 3))
    with (folder/'tracks.jsonl').open() as source:
        for event in map(json.loads, source):
            tf = event['tfID']
            for name, target in [('resolvedTracks', resolved), ('alignmentTracks', selected)]:
                for t in event[name]:
                    residuals = []
                    for state in t['states']:
                        layer, rotation = basis[state['surface']]
                        residuals.append((layer, rotation @ state['residualMM']))
                    target.append((tf, t['chi2'], t['ndf'], t['outliers'], residuals))
            totals[tf] += (len(event['resolvedTracks']), len(event['alignmentTracks']),
                           sum(t['outliers'] for t in event['resolvedTracks']))
    if not resolved or not selected or not np.isfinite(totals).all():
        raise ValueError('No valid holdout sample')
    return stats, resolved, selected, totals


def summarize(tracks, active=range(6)):
    layers = [[] for _ in range(6)]
    for _, _, _, _, hits in tracks:
        for layer, delta in hits:
            layers[layer].append(delta)
    layers = [layers[i] for i in active]
    if not all(layers):
        raise ValueError('Insufficient layer coverage')
    means = np.array([np.mean(x, axis=0) for x in layers])
    return dict(n=len(tracks), outliers=sum(t[3] for t in tracks),
                chi2_ndf=sum(t[1] for t in tracks)/sum(t[2] for t in tracks),
                mean_yz_um=means.tolist(), sigma_yz_um=[np.std(x, axis=0).tolist() for x in layers],
                rms_yz_um=[np.sqrt(np.mean(np.square(x), axis=0)).tolist() for x in layers],
                mean_rms_um=float(np.sqrt(np.mean(means**2))),
                residual_rms_um=float(np.sqrt(np.mean(np.square(np.concatenate(layers))))))


def paired(before, after, clean, active=range(6)):
    common = set(clean)
    for _, _, selected, _ in (before, after):
        # Keep the paired quality comparison on identical full-layer samples.
        common.intersection_update(t[0] for t in selected if set(active) <= set(dict(t[4])))
        common.intersection_update(i for i, n in Counter(t[0] for t in selected).items() if n == 1)
    if len(common) < 2:
        raise ValueError('Too few unique common tracks')
    report, residuals, scores, ratios = {}, [], [], []
    for name, (stats, resolved, selected, totals) in [('before', before), ('after', after)]:
        matched = sorted((t for t in selected if t[0] in common), key=lambda t: t[0])
        report[name] = dict(stats=stats, all=summarize(resolved, active), common=summarize(matched, active))
        residuals.append(np.array([[dict(t[4])[i] for i in active] for t in matched]).reshape(len(common), 2*len(active)))
        scores.append(np.array([t[1]/t[2] for t in matched]))
        denom = totals[:, :1]
        ratio = totals[:, 1:].sum(axis=0)/denom.sum()
        ratios.append((ratio, (totals[:, 1:]-denom*ratio)/denom.mean()))
    # Delete one matched primary at a time for the nonlinear RMS of layer means.
    def leave_one(x):
        return np.sqrt(np.mean(((x.sum(axis=0)-x)/(len(x)-1))**2, axis=1))
    delta = leave_one(residuals[0])-leave_one(residuals[1])
    chi = scores[0]-scores[1]
    influence = ratios[1][1]-ratios[0][1]
    x, y = (r.mean(axis=0) for r in residuals)
    # Negative projection means the residual pattern reversed after correction.
    projection = float(x @ y / (x @ x)) if x @ x > 0 else 0.
    report['paired'] = dict(
        bias_gain_um=report['before']['common']['mean_rms_um']-report['after']['common']['mean_rms_um'],
        bias_se_um=float(np.std(delta)*np.sqrt(len(delta)-1)),
        chi_gain=float(chi.mean()), chi_se=float(chi.std(ddof=1)/np.sqrt(len(chi))),
        projection=projection)
    for i, name in enumerate(('acceptance', 'outliers_per_resolved')):
        report['paired'][name+'_change'] = float(ratios[1][0][i]-ratios[0][0][i])
        report['paired'][name+'_se'] = float(influence[:, i].std(ddof=1)/np.sqrt(len(influence)))
    json.dumps(report, allow_nan=False)
    return report


def evaluate(folder, args, active, candidate, stream, clean, n, *, target=None):
    config = copy.deepcopy(read(args.base_config))
    initial = folder/'initial.xml'
    geometry(config).write_xml(initial, acts_metadata=True)
    if digest(initial) != active['identity']['base_geometry_sha256']:
        raise ValueError('Wrong reconstruction compact')
    base = copy.deepcopy(config)
    if active['version']:
        restore(config, active)
    fingerprint = digest(stream)
    identity = active['identity']
    extra = []
    if target is not None and target['identity'] != identity:
        raise ValueError('Holdout cannot cross alignment configurations')
    if candidate is not None and (candidate['identity'] != identity or
            [e['label'] for e in candidate['estimates']] != list(model(identity))):
        raise ValueError('Holdout proposal does not match the parent')
    if 'fixed_layers' in identity or 'mode' in identity or 'min_layers' in identity or 'require_endpoints' in identity:
        prefix = '-PMosaixSplitting:alignmentConfig='
        command = read(args.batches.parent/'replay.json')['receiver']
        path, = [Path(v[len(prefix):]) for v in command if v.startswith(prefix)]
        frozen = settings(path)
        if digest(path) != identity['alignment_config_sha256'] or any(
                frozen.get(k) != identity.get(k) for k in (
                    'mode','fixed_layers','target_layers','active_layers','min_layers','require_endpoints','max_outliers')):
            raise ValueError('Changed Holdout alignment configuration')
        extra = [prefix+str(path.resolve())]
    active_layers = identity.get('active_layers', list(range(6)))
    mask = sum(1 << layer for layer in active_layers)
    if input_mask(stream) != mask:
        raise ValueError('Holdout and alignment layers differ')
    if mask != 63:
        extra.append(f'-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask={mask}')
    before = replay(folder/'before', config, stream, n, args, extra, mxtf=mask != 63)
    if target is not None:
        # Reconstruct each absolute version from the same immutable startup compact.
        config = base
        restore(config, target)
    else:
        config['updates'].append(layer_moves(candidate['estimates']))
    after = replay(folder/'after', config, stream, n, args, extra, mxtf=mask != 63)
    for name in ('before', 'after'):
        if read(folder/name/'replay.json')['sha256'] != fingerprint or digest(stream) != fingerprint:
            raise ValueError('Holdout input changed')
    return paired(before, after, clean, active_layers)

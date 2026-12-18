"""Compare frozen MOSAIX replays. Only four local track parameters are profiled."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mille import profile, records
from calibration.alignment.mosaix import LABELS
from research_common import digest, write_json
from validation.check_mosaix_closure import audit
from validation.check_mosaix_offline import load


def clean_frames(stream):
    clean = set()
    with stream.open() as source:
        for i, line in enumerate(source):
            if line.strip() == f'EOS {i}':
                return clean, i
            frame = json.loads(line)['frame']
            layers = frame['layers']
            if frame['index'] != i or len(layers) != 6:
                raise ValueError('Unexpected simulation frame')
            if all(sum(len(w['hits']) for w in layer['windows']) == 1 for layer in layers.values()):
                clean.add(i)
    raise ValueError('Missing EOS')


def transforms(directory, reference):
    tiles = {t['volume_id']: t for t in load(reference/'surfaces.json')['tiles']}
    result = {}
    for sensor in load(directory/'mille/surfaces.json'):
        t = tiles.pop(sensor['volume'])
        if (sensor['layer'], sensor['tile']) != (t['layer'], t['tile']):
            raise ValueError('Incorrect tile mapping')
        result[sensor['surface']] = t['layer'], 1000*np.array([t['column'], t['row']]).T[1:]
    if tiles or len(result) != 72:
        raise ValueError('Incomplete surface map')
    return result


def summarize(tracks, sample, name, group, writer):
    residuals = [[] for _ in range(6)]
    for track in tracks:
        for layer, value in track['residuals']:
            residuals[layer].append(value)
    means = []
    for layer, values in enumerate(residuals):
        for axis, x in zip('YZ', np.array(values).T):
            means.append(x.mean())
            writer.writerow([sample, name, group, layer, axis, len(x), x.mean(), x.std(),
                             np.sqrt(np.mean(x*x))])
    return dict(n=len(tracks), outliers=sum(t['outliers'] for t in tracks),
                acts_chi2_ndf=sum(t['chi2'] for t in tracks)/sum(t['ndf'] for t in tracks),
                bias_rms_um=np.sqrt(np.mean(np.square(means))),
                residual_rms_um=np.sqrt(np.mean(np.square(np.concatenate(residuals)))))


def compare(root, sample, directories, stream, writer):
    common, count = clean_frames(stream)
    fingerprint = digest(stream)
    runs = {}
    for name, directory in directories.items():
        if (load(directory/'replay.json')['sha256'] != fingerprint or
                digest(directory/'reconstruction.xml') != digest(root/name/'reconstruction.xml')):
            raise ValueError('Unmatched replay')
        mapping, stats = audit(directory, count)
        common.intersection_update(tf for tf, n in Counter(mapping.values()).items() if n == 1)
        runs[name] = (mapping, stats)
    if not common:
        raise ValueError('No matched tracks')
    results = {}
    paired = {}
    for name, (mapping, stats) in runs.items():
        directory = directories[name]
        basis = transforms(directory, root/name)
        resolved, accepted = [], []
        with (directory/'tracks.jsonl').open() as source:
            for line in source:
                event = json.loads(line)
                for key, target in [('resolvedTracks', resolved), ('alignmentTracks', accepted)]:
                    for track in event[key]:
                        residuals = []
                        for state in track['states']:
                            layer, rotation = basis[state['surface']]
                            residuals.append((layer, rotation @ state['residualMM']))
                        target.append(dict(tf=event['tfID'], residuals=residuals,
                                           **{k: track[k] for k in ('chi2', 'ndf', 'outliers')}))
        matched = [t for t in accepted if t['tf'] in common]
        if len(matched) != len(common):
            raise ValueError('Common sample mismatch')
        for group, tracks in [('all', resolved), ('accepted', accepted), ('common', matched)]:
            stats[group] = summarize(tracks, sample, name, group, writer)
        scores = []
        selected = {}
        for index, rows in enumerate(records(directory/'mille/v0.bin')):
            if len(rows) != 12:
                raise ValueError('Expected six two-dimensional hits')
            score = profile(rows, list(LABELS), require_global_rank=False)[2]/8
            scores.append(score)
            if mapping[index] in common:
                selected[mapping[index]] = score
        if len(scores) != len(accepted) or selected.keys() != common:
            raise ValueError('Incomplete Mille sample')
        paired[name] = np.array([selected[i] for i in sorted(common)])
        stats['accepted']['line_chi2_ndf'] = np.mean(scores)
        stats['common']['line_chi2_ndf'] = paired[name].mean()
        results[name] = stats
    for name, values in paired.items():
        delta = values - paired['v0']
        results[name]['common'].update(delta_vs_v0=delta.mean(), paired_se=delta.std(ddof=1)/np.sqrt(len(delta)))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step3', type=Path, required=True)
    parser.add_argument('--run', type=Path, required=True)
    args = parser.parse_args()
    root = args.run
    versions = load(root/'versions.json')
    training = {name: root/name for name in versions}
    training.update(nominal=args.step3/'nominal', v0=args.step3/'combined')
    holdout = {name: root/'holdout'/name for name in versions}
    metrics = {}
    with (root/'residuals.csv').open('w', newline='') as output:
        writer = csv.writer(output)
        writer.writerow('sample geometry group layer axis n mean_um sigma_um rms_um'.split())
        for sample, folders, source in [('training', training, args.step3), ('holdout', holdout, root/'holdout')]:
            metrics[sample] = compare(root, sample, folders, source/'input.jsonl', writer)
    write_json(root/'metrics.json', metrics)
    with (root/'positions.csv').open('w', newline='') as output:
        writer = csv.writer(output)
        writer.writerow('geometry layer tile x_mm y_mm z_mm dy_truth_um dz_truth_um'.split())
        truth = np.array(versions['nominal']['centers_mm'])
        nominal = load(root/'nominal/surfaces.json')['tiles']
        for name, version in versions.items():
            for t, ref in zip(load(root/name/'surfaces.json')['tiles'], nominal):
                writer.writerow([name, t['layer'], t['tile'], *t['center'],
                                 *(1000*(np.array(t['center'])-ref['center']))[1:]])
            for i, center in enumerate(version['centers_mm']):
                writer.writerow([name, i, 'mean', *center, *(1000*(center-truth[i]))[1:]])


if __name__ == '__main__':
    main()

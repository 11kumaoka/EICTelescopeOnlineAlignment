"""Post-fit performance checks. Truth is never passed to the estimator."""
import argparse
from itertools import product
from pathlib import Path
import time

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import estimate, prepare, rotation
from geometry.mosaix import decode
from research_common import digest, write_json
from validation.check_mosaix_coarse import shifts, transformed, values


def association(truth, refs, pairs, layer, used, fixed=(0, 5)):
    # One generated primary per TF. Score the entire endpoint-target triplet.
    eligible = {tf for tf,cells in enumerate(truth)
                if {*fixed,layer} <= {decode(c)[0] for c in cells}}
    correct = set()
    wrong = 0
    for idx, cell in zip(pairs.window[used], pairs.cell[used]):
        tf, left, right = refs[idx]
        if {left, right, cell} <= truth[tf]:
            correct.add(int(tf))
        else:
            wrong += 1
    n = int(used.sum())
    return dict(eligible=len(eligible), correct=len(correct), matched=n, wrong=wrong,
                efficiency=len(correct)/len(eligible), wrong_fraction=wrong/n)


def metrics(root):
    manifest, refs, pairs = prepare(root/'base')
    inputs = root.parent/'inputs'
    assert digest(inputs/'training.jsonl') == manifest['stream_sha256']
    assert read(inputs/'primary.json')['sha256'] == digest(inputs/'events.edm4hep.root')
    truth = list(map(set, read(inputs/'primary.json')['events']))
    assert len(truth) == manifest['frames']
    # Use the ±10 mm, 5 mrad four-layer pattern. Fit disjoint subsets for
    # resolution studies only. The production batch size remains unchanged.
    offsets = shifts(10000, -10000, 5, True)
    corners = np.array(list(product([-13.0284,13.0284], [-10.1176,10.1176])))
    results = {}
    for n in (100,250,500,1000):
        rows = []
        for start in range(0,len(refs)-n+1,n):
            errors, sigmas, edge = [], [], []
            seconds = 0.
            for i,p in pairs.items():
                v = offsets[i]
                part = transformed(p.subset((p.window>=start) & (p.window<start+n)), v)
                begin = time.perf_counter()
                fit, _ = estimate(part, v[:2])
                seconds += time.perf_counter()-begin
                err = values(fit)+v
                errors.append(err*1000)
                sigmas.append(np.array(fit['errors_y_z_rx'])*1000)
                edge.append(1000*np.linalg.norm(corners @ rotation(err[2]).T+err[:2]-corners, axis=1).max())
            first = int(refs[start-1, 0])+1 if start else 0
            rows.append(dict(particles=int(refs[start+n-1, 0])+1-first,
                             errors=np.array(errors).tolist(), sigma=np.array(sigmas).tolist(),
                             max_corner_um=max(edge), seconds=seconds))
        err = np.asarray([r['errors'] for r in rows])
        results[n] = dict(batches=len(rows), particles=np.mean([r['particles'] for r in rows]),
                         rms=np.sqrt(np.mean(err**2, axis=(0,1))).tolist(),
                         median_sigma=np.median([r['sigma'] for r in rows],axis=(0,1)).tolist(),
                         worst_um=max(r['max_corner_um'] for r in rows),
                         below_3um=int(sum(r['max_corner_um']<3 for r in rows)),
                         median_seconds=np.median([r['seconds'] for r in rows]), rows=rows)
        print(n, {k:v for k,v in results[n].items() if k!='rows'}, flush=True)
    associations = {}
    for case in ('singlePlus','singleMinus','multiPlus','multiMinus','zero'):
        directory = root/case
        info, current, actual = prepare(directory/'parent')
        assert info['stream_sha256'] == manifest['stream_sha256']
        np.testing.assert_array_equal(refs, current)
        report = read(directory/'report.json')
        offsets = shifts(*report['injection'], case.startswith('multi'))
        matches = {}
        for i,p in actual.items():
            expected = transformed(pairs[i], offsets[i])
            np.testing.assert_array_equal(p.cell, expected.cell)
            np.testing.assert_array_equal(p.window, expected.window)
            np.testing.assert_allclose(p.measured, expected.measured, atol=3e-6, rtol=0)
            used = np.zeros(len(p.window), dtype=bool)
            for start in range(0,len(refs)-999,1000):
                mask = (p.window>=start) & (p.window<start+1000)
                fit, selected = estimate(p.subset(mask), info['pivots'][i][1:])
                if not start:
                    np.testing.assert_allclose(values(fit), values(report['fit'][str(i)]), atol=1e-12)
                used[mask] = selected
            # Only expose the denominator up through the last complete batch.
            stop = int(refs[(len(refs)//1000)*1000-1, 0])+1
            matches[i] = association(truth[:stop], refs, p, i, used)
        associations[case] = matches
        print(case, matches, flush=True)
    write_json(root/'metrics.json', dict(resolution=results, associations=associations, scored_primaries=stop))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    metrics(parser.parse_args().root)

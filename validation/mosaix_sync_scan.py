"""Compare two synchronized parent streams; reserve the last 2400 TF for CKF."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import estimate, prepare
from research_common import digest, write_json
from validation.check_mosaix_coarse import shifts, transformed, values
from validation.check_mosaix_integrated import poses, replay, verify_output
from validation.mosaix_coarse_metrics import association
from validation.mosaix_stream import wire_digest, wire_lines


def fit(refs, pairs, offsets):
    if len(refs) < 1000 or refs[999,0] >= 4800:
        raise ValueError('Insufficient training data')
    start = perf_counter()
    estimates, masks, absolute = {}, {}, {}
    for i, v in offsets.items():
        p = pairs[i]
        part = transformed(p.subset(p.window < 1000), v)
        e, used = estimate(part, v[:2])
        estimates[i] = e
        masks[i] = part, used
        y,z,r = v+values(e)
        absolute[i] = np.array([round(y,6), round(z,6), round(r,7)])
    return estimates, masks, absolute, perf_counter()-start


def scan(root, mode):
    folder = root/mode
    manifest, refs, pairs = prepare(folder)
    if wire_digest(folder) != manifest['stream_sha256']:
        raise ValueError('Changed MXTF')
    out = root/'ckf'
    out.mkdir(exist_ok=True)
    path = out/(mode+'.jsonl')
    with path.open('x') as dest:
        for i, row in enumerate(map(json.loads, wire_lines(folder))):
            if i >= 4800:
                row.update(timeframe_id=i-4800, run=42)
                print(json.dumps(row, separators=(',', ':')), file=dest)
        if i != 7199:
            raise ValueError('Missing TFs')
        print('EOS 2400', file=dest)
    sample = dict(path=str(path), count=2400, run=42, sha256=digest(path))
    truth = read(root/'primary.json')
    if truth['sha256'] != digest(root/'events.edm4hep.root'):
        raise ValueError('Wrong truth')
    events = list(map(set, truth['events']))
    n = int(refs[999,0])+1
    latency = [json.loads(line) for line in (folder/'builder/latencies.jsonl').read_text().splitlines()]
    result = dict(sample=sample, reference_count=int((refs[:,0]<4800).sum()), particles=n,
                  acquisition_s=n*.0006, stream_s=manifest['seconds'],
                  first_batch_enqueue_s=(latency[n-1]['enqueued_ns']-latency[0]['boundary_received_ns'])*1e-9,
                  cases=[])
    for d in (0, 3, 100, 1000, 5000, 10000):
        for angle in (0, 5):
            initial = shifts(d, -d, angle, True)
            estimates, masks, corrected, seconds = fit(refs, pairs, initial)
            scores = {i: association(events[:n], refs, part, i, used)
                      for i, (part,used) in masks.items()}
            _, before = replay(out, sample, initial, mxtf=True)
            _, after = replay(out, sample, corrected, mxtf=True)
            result['cases'].append(dict(d_um=d, rx_mrad=angle, initial=poses(initial),
                proposal=estimates, corrected=poses(corrected), seconds=seconds,
                association=scores, before=before, after=after))
            print(mode,d,angle,before['ckf6'],after['ckf6'],flush=True)
    write_json(folder/'scan.json',result)
    write_json(folder/'podio.json',verify_output(out))


def direct(root):
    # Validate the rigid replay shortcut on independently reconstructed parent coordinates.
    _, refs, pairs = prepare(root/'hit')
    _, direct_refs, reconstructed = prepare(root/'hit-displaced')
    np.testing.assert_array_equal(direct_refs, refs)
    offsets = shifts(10000, -10000, 5, True)
    errors = {}
    for i, v in offsets.items():
        moved = transformed(pairs[i], v)
        actual = reconstructed[i]
        np.testing.assert_array_equal(moved.window, actual.window)
        np.testing.assert_array_equal(moved.cell, actual.cell)
        np.testing.assert_allclose(moved.measured, actual.measured, rtol=0, atol=3.e-6)
        part = actual.subset(actual.window < 1000)
        fit, _ = estimate(part, v[:2])
        errors[i] = dict(max_mm=float(np.max(abs(moved.measured-actual.measured))),
                         closure=(1000*(v+values(fit))).tolist(), proposal=fit)
    write_json(root/'hit-displaced/direct.json', errors)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('mode',choices=['periodic','hit','direct'])
    args = parser.parse_args()
    if args.mode == 'direct':
        direct(args.root.resolve())
    else:
        scan(args.root.resolve(),args.mode)

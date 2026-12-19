"""Offline injection, matching and independent standard-CKF checks for MOSAIX."""
import argparse
from dataclasses import replace
from itertools import product
from pathlib import Path
import time

import numpy as np

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import batch, estimate, prepare, rotation
from calibration.alignment.mosaix_holdout import disjoint, frames
from calibration.reconstruction.mosaix import reconstruct
from geometry.mosaix import decode, load_config
from research_common import write_json
from validation.check_mosaix_rotations import check_surfaces
from validation.mosaix_coarse_input import export

SHIFTS = (0, 3, -3, 100, -100, 1000, -1000, 5000, -5000, 10000, -10000)
ANGLES = (0, .1, -.1, 1, -1, 5, -5)


def shifts(y, z, rx, multi):
    # Cyclic signs and an axis swap exercise different directions on L1-L4.
    offsets = [(-z,y,-rx), (y,z,rx), (-y,-z,rx), (z,-y,-rx)]
    return {i: np.array(v)*.001 if multi or i == 2 else np.zeros(3)
            for i, v in enumerate(offsets, 1)}


def move(v):
    return dict(translation_mm=[0., float(v[0]), float(v[1])], rotation_vector_rad=[float(v[2]), 0., 0.])


def correction(fit):
    return {i: {key: e[key] for key in ('translation_mm','rotation_vector_rad')} for i, e in fit.items()}


def values(e):
    return np.array([*e['translation_mm'][1:], e['rotation_vector_rad'][0]])


def injected(offsets):
    config = load_config()
    config.update(module_size_mm=[52,46,2], tube_length_mm=52,
                  updates=[{str(i): move(v) for i, v in offsets.items()}])
    return config


def transformed(p, shift):
    # Rigid YZ left increment about the nominal layer origin; X does not change.
    return replace(p, measured=p.measured @ rotation(shift[2]).T + shift[:2])


def closure(fit, offsets):
    return {str(i): (1000*(values(fit[str(i)])+v)).tolist() for i, v in offsets.items()}


def grid(root, multi):
    _, refs, pairs = prepare(root/'base')
    assert len(refs) >= 1000
    parts = {i:p.subset(p.window < 1000) for i,p in pairs.items()}
    results = []
    # In the L2-only scan the other three layers are invariant.
    fixed = {str(i): estimate(p, np.zeros(2))[0] for i,p in parts.items() if i != 2 and not multi}
    for y,z,rx in product(SHIFTS, SHIFTS, ANGLES):
        shifts_mm = shifts(y,z,rx,multi)
        fit = fixed.copy()
        elapsed = 0.
        for i,p in parts.items():
            if str(i) in fixed:
                continue
            v = shifts_mm[i]
            moved = transformed(p, v)
            start = time.perf_counter()
            fit[str(i)] = estimate(moved, v[:2])[0]
            elapsed += time.perf_counter()-start
        results.append(dict(injection=[y,z,rx], closure=closure(fit, shifts_mm), fit=fit, seconds=elapsed))
    name = 'multi' if multi else 'single'
    write_json(root/(name+'.json'), results)
    print(name, len(results), np.max(np.abs([list(r['closure'].values()) for r in results]), axis=(0,1)),
          np.median([r['seconds'] for r in results]), flush=True)


def holdout(out, config, stream, build):
    out.mkdir()
    geometry(config).write_xml(out/'reconstruction.xml', acts_metadata=True)
    params = ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
              f'-PMosaixSplitting:alignmentConfig={Path("calibration/alignment/config/mosaix_yzrx.json").resolve()}']
    reconstruct(build, Path('result/libalgorithms_tracking.so').resolve(), out, stream, 2400, 15, extra=params)
    import json
    clean = {tf for _,tf,layers in frames(stream) if all(len(layer)==1 for layer in layers)}
    six, selected = set(), set()
    with (out/'tracks.jsonl').open() as src:
        for event in map(json.loads, src):
            if any(t['measurements']==6 and not t['outliers'] for t in event['tracks']):
                six.add(event['tfID'])
            if event['alignmentTracks']:
                selected.add(event['tfID'])
    # A successful stream with no PhysicsEvent has no Mille snapshot.
    produced = (out/'tracks.jsonl').stat().st_size > 0
    if produced:
        check_surfaces(out/'mille', 0, config)
    else:
        assert not (out/'mille/events.jsonl').stat().st_size
    return dict(has_candidates=produced, clean=len(clean), ckf6=len(six & clean), selected6=len(selected & clean),
                all_accepted=read(out/'mille/v0.stats.json')['accepted_tracks'] if produced else 0)


def replay(root, case, vec, multi):
    build = Path('build/step1').resolve()
    inputs = root.parent/'inputs'
    stream = inputs/'training.jsonl'
    independent = inputs/'holdout.jsonl'
    _, identities = disjoint(stream, independent)
    out = root/case
    out.mkdir()
    offsets = shifts(*vec, multi)
    config = injected(offsets)
    export(out/'parent', stream, config, build)
    manifest, refs, pairs = prepare(out/'parent')
    assert len(refs) >= 1000 and manifest['stream_sha256'] == identities['training_sha256']
    fit = batch(pairs, manifest['pivots'], 0)
    result = dict(inputs=identities, fit=fit, closure=closure(fit, offsets), injection=vec)
    result['before'] = holdout(out/'before', config, independent, build)
    config['updates'].append(correction(fit))
    result['after'] = holdout(out/'after', config, independent, build)
    write_json(out/'report.json', result)
    print(case, result['before'], result['after'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('task', choices=['grid','single','multi','zero'])
    args = parser.parse_args()
    root = args.root.resolve()
    if args.task == 'grid':
        grid(root, False)
        grid(root, True)
    elif args.task == 'zero':
        replay(root, 'zero', [0,0,0], False)
    else:
        for sign in [1, -1]:
            replay(root, args.task+('Plus' if sign==1 else 'Minus'),
                   [sign*10000, -sign*10000, sign*5], args.task=='multi')

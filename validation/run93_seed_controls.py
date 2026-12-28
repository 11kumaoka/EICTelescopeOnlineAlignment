"""Compare spatial seed finding after time splitting. This does not run ACTS.

Run from the repository root with python3 -m validation.run93_seed_controls RUN.
Shift the donor child independently for each detector layer. Inject one line
per mixed event with exactly one pixel-center hit per active plane. This is a
conditional association test. It excludes time splitting, masking, merging,
inefficiency, scattering, CKF and ambiguity resolution.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

from geometry.mosaix import COLUMNS, ROWS

ROOT = Path(__file__).resolve().parents[1]
SPLIT = ROOT/'localDetEICrecon/experimental/telescope/splitting'


def truth(run, n, seed):
    """Intersect uniform endpoint lines with the saved v0 tile transforms."""
    geometry = json.loads((run/'geometry.json').read_text())
    pitch = np.asarray(geometry['pixel_pitch_mm'])
    bounds = pitch * [COLUMNS, ROWS] / 2
    tiles = json.loads((run/'mille/v0.surfaces.json').read_text())['positions']
    transforms = {(p['layer'], p['tile']): np.array(p['transform']) for p in tiles}
    rng = np.random.default_rng(seed)
    accepted = []
    count = 0
    for _ in range(100 + n//4096):
        yz = rng.uniform(-7., 7., (2, 8192, 2))
        start = np.column_stack((np.full(8192, geometry['layer_x_mm'][0]), yz[0]))
        ray = np.column_stack((np.full(8192, geometry['layer_x_mm'][-1]), yz[1])) - start
        hits = np.full((8192, 6, 3), np.nan)
        for (layer, _tile), transform in transforms.items():
            axes, center = transform[:3, :3], transform[:3, 3]
            normal = axes[:, 2]
            t = ((center-start) @ normal) / (ray @ normal)
            local = (start + t[:, None]*ray - center) @ axes[:, :2]
            valid = (np.abs(local) < bounds).all(axis=1)
            pixel = (np.floor((local[valid]+bounds)/pitch)+.5)*pitch-bounds
            hits[valid, layer] = center + pixel @ axes[:, :2].T
        good = hits[np.isfinite(hits).all(axis=(1, 2))]
        accepted.append(good)
        count += len(good)
        if count >= n:
            return np.concatenate(accepted)[:n]
    raise ValueError('Insufficient six-plane acceptance')


def prepare(run, stream, seed):
    events = {}
    with (run/'children.jsonl').open() as rows:
        for row in map(json.loads, rows):
            key = row['tfID'], row['eventID']
            if (key in events or row['run'] != 93 or row['alignmentVersion'] != 0
                    or row['eventIdentification'] != 'time'):
                raise ValueError('Expected unique Run 93 v0 time-selected children')
            # seedPaths performs only a spatial search inside a selected child.
            data = ' '.join(f"{h['layer']} " + ' '.join(map(str, p['positionMM']))
                            for h, p in zip(row['hits'], row['recHits'], strict=True))
            events[key] = len(row['hits']), data
    n = len(events)
    if n < 6 or n != json.loads((run/'verification.json').read_text())['events']:
        raise ValueError('Incomplete Run 93 child sample')
    print(n, file=stream)
    for key in sorted(events):
        print(key[0], *events[key], file=stream)
    np.savetxt(stream, truth(run, n, seed).reshape(n, 18), fmt='%.15g')


def compiler():
    if os.environ.get('CXX'):
        return shlex.split(os.environ['CXX'])
    # Use a matching macOS compiler and SDK even if a different Xcode is selected.
    tools = Path('/Library/Developer/CommandLineTools')
    clang, sdk = tools/'usr/bin/clang++', tools/'SDKs/MacOSX.sdk'
    if sys.platform == 'darwin' and clang.exists() and sdk.exists():
        return [clang, '-isysroot', sdk]
    return ['c++']


def evaluate(run, seed=93):
    with TemporaryDirectory() as tmp:
        exe, data = Path(tmp)/'controls', Path(tmp)/'input'
        subprocess.run([*compiler(), '-std=c++20', '-O2', '-I', SPLIT,
                        Path(__file__).with_suffix('.cc'), SPLIT/'TrackCandidateFinder.cc', '-o', exe], check=True)
        with data.open('w') as stream:
            prepare(run, stream, seed)
        with data.open() as stream:
            result = subprocess.check_output([exe], stdin=stream, text=True)
    rows = iter(result.splitlines())
    report = dict(run_id=run.name, seed=seed, stage='spatial_seed_only',
                  donor_shift='floor(layer * children / 6)', truth_endpoint_yz_mm=[-7, 7])
    for sample in ('measured', 'mixed', 'injected'):
        report[sample] = {}
        for mode in ('baseline', 'recovery'):
            events, seeded, paths, complete, six, exact = map(int, next(rows).split())
            item = dict(events=events, events_with_seed=seeded, seeds=paths,
                        events_with_six=complete, six_point_seeds=six)
            if sample == 'injected':
                item.update(exact_truth_seeds=exact, exact_fraction=exact/events, other_six=six-exact)
            report[sample][mode] = item
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--seed', type=int, default=93)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.run, args.seed), indent=2, allow_nan=False))

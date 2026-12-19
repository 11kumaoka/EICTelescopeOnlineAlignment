"""Frozen simulation closure in independent 1000-track MOSAIX batches."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from calibration.alignment.mille import records
from calibration.alignment.mosaix import geometry, model
from calibration.alignment.versioned_pede import fit_mosaix
from calibration.reconstruction.mosaix import reconstruct
from research_common import write_json
from validation.check_mosaix_closure import CASES, reconstruction_config
from validation.check_mosaix_mille import ray


def startup(mode, angle, single_layer=None):
    config = reconstruction_config(CASES['combined'] if single_layer is None and mode in ('full', 'yzrx') else {})
    for layer, axis in model({'mode': mode}).values():
        move = config['updates'][0].setdefault(str(layer), dict(translation_mm=[0.]*3, rotation_vector_rad=[0.]*3))
        if axis.startswith('R') and single_layer in (None, layer):
            move['rotation_vector_rad']['XYZ'.index(axis[-1].upper())] = (-1)**layer * angle
    return config


def check_surfaces(folder, version, config):
    poses = json.loads((folder/f'v{version}.surfaces.json').read_text())['positions']
    assert len({(p['layer'], p['tile']) for p in poses}) == 72
    geo = geometry(config)
    for p in poses:
        expected = geo.tile_pose(p['layer'], p['tile'])
        actual = np.asarray(p['transform'])
        np.testing.assert_allclose(actual[:3, 3], expected.translation, atol=1e-8, rtol=0)
        np.testing.assert_allclose(actual[:3, :3], expected.rotation, atol=1e-8, rtol=0)


def derivatives(folder, config):
    # Central differences on ray/plane intersections, independent of ACTS.
    maxima = np.zeros(5)
    tracks = (t for row in (folder/'events.jsonl').open() for t in json.loads(row)['tracks'])
    for i, (track, rows) in enumerate(zip(tracks, records(folder/'v0-batch-0.mille.dat'))):
        if i >= 100:
            break
        reference = np.array(track['equations'][0]['transform'])
        params = np.ravel(track['reference'])
        for layer, eq in enumerate(track['equations'][1:5], 1):
            pose = np.array(eq['transform'])
            pivot = np.array(config['updates'][0][str(layer)]['translation_mm'])
            pivot[0] += config['layer_x_mm'][layer]
            factor = np.linalg.cholesky(eq['covariance'])
            for j in range(5):
                h = 1e-5 if j < 2 else 1e-6
                predictions = []
                for step in (h, -h):
                    moved = pose.copy()
                    if j < 2:
                        moved[j+1, 3] += step
                    else:
                        u = np.eye(3)[j-2]
                        turn = np.cos(step)*np.eye(3)+(1-np.cos(step))*np.outer(u,u)+np.sin(step)*np.cross(u,np.eye(3)).T
                        moved[:3,:3] = turn @ pose[:3,:3]
                        moved[:3,3] = pivot + turn @ (pose[:3,3]-pivot)
                    predictions.append(ray(reference, params, moved))
                fd = (predictions[0]-predictions[1])/(2*h)
                label = 800002+100*layer+j
                actual = factor @ [row[3].get(label, 0.) for row in rows[2*layer:2*layer+2]]
                maxima[j] = max(maxima[j], max(abs(fd-actual)))
    assert i >= 99 and max(maxima) < 2e-5, maxima
    return maxima


def run(args, mode, mrad):
    root = args.output/f'{mode}-{mrad:g}'
    root.mkdir(parents=True)
    config = startup(mode, mrad/1000, args.single_layer)
    geometry(config).write_xml(root/'reconstruction.xml', acts_metadata=True)
    params = ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
              f'-PMosaixSplitting:alignmentConfig={Path("calibration/alignment/config").resolve()}/mosaix_{mode}.json']
    if mode == 'full' and mrad == .1:
        params.append('-PMosaixMille:diagnostics=1')
    stream = root/'input.jsonl'
    with args.stream.open('rb') as source, stream.open('wb') as out:
        for _ in range(args.frames):
            out.write(next(source))
        out.write(f'EOS {args.frames}\n'.encode())
    reconstruct(args.build, Path('result/libalgorithms_tracking.so').resolve(), root, stream, args.frames, args.cut, extra=params)
    folder = root/'mille'
    check_surfaces(folder, 0, config)
    if mode == 'full' and mrad == .1:
        print('FD', derivatives(folder, config), flush=True)
    receipt = folder/'v0-batch-0.complete.json'
    if not receipt.exists():
        print(root.name, 'insufficient tracks', (folder/'v0.stats.json').read_text(), flush=True)
        return
    job = root/'fit'
    job.mkdir()
    fit_mosaix(SimpleNamespace(tracks=1000, build=args.build, timeout=120), receipt, job)
    fit = json.loads((job/'result.json').read_text())
    if fit['status'] == 'failed':
        raise ValueError(fit['error'])
    closure = []
    for e in fit['estimates']:
        move = config['updates'][0][str(e['layer'])]
        delta = move['rotation_vector_rad' if e['unit']=='rad' else 'translation_mm']['XYZ'.index(e['axis'][-1].upper())]
        closure.append(dict(**e, expected=-delta, residual=e['value']+delta, pull=(e['value']+delta)/e['error']))
    write_json(root/'closure.json', closure)
    print(root.name, fit['rank'], fit['condition_number'], max(abs(e['pull']) for e in closure), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stream', type=Path, default=Path('result/step5c/inputs/training.jsonl'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build', type=Path, default=Path('build/step1'))
    parser.add_argument('--single-layer', type=int, choices=range(1, 5))
    parser.add_argument('--cut', type=float, default=15.)
    parser.add_argument('--frames', type=int, default=2100)
    parser.add_argument('--modes', nargs='+', default=['Rx','Ry','Rz','yzrx','full'])
    parser.add_argument('--angles', type=float, nargs='+', default=[.1,1.,5.])
    args = parser.parse_args()
    args.build = args.build.resolve()
    args.output = args.output.resolve()
    for mode in args.modes:
        for angle in args.angles:
            run(args, mode, angle)

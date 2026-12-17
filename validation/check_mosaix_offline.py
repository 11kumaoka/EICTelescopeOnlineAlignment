"""Three synchronous MOSAIX updates on training hits, followed by frozen validation."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

import numpy as np

from calibration.alignment.mosaix import correction, geometry, LABELS
from geometry.mosaix import encode
from research_common import digest, stage, write_json
from validation.check_mosaix_closure import (audit, CASES, frame, reconstruct, reconstruction_config,
                                             solve)


def load(path):
    return json.loads(path.read_text())


def inspect_geometry(tool, folder, config, previous=None):
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = f'{tool.parent}/baseline:' + env.get('LD_LIBRARY_PATH', '')
    with (folder/'geometry.log').open('x') as log:
        subprocess.run([tool, folder/'reconstruction.xml', folder/'surfaces.json', 'mosaix'],
                       env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    report = load(folder/'surfaces.json')
    if not report['conversion_passed'] or not report['navigation_passed'] or len(report['tiles']) != 72:
        raise ValueError('DD4hep/ACTS audit failed')
    model = geometry(config)
    centers = []
    for i, tile in enumerate(report['tiles']):
        layer, sensor = divmod(i, 12)
        if (tile['layer'], tile['tile'], tile['volume_id']) != (layer, sensor, encode(layer, sensor, 0, 0)):
            raise ValueError('Unexpected placement')
        pose = model.tile_pose(layer, sensor)
        basis = np.array([tile[k] for k in ('column', 'row', 'normal')]).T
        np.testing.assert_allclose(basis, pose.rotation, atol=1e-9, rtol=0)
        np.testing.assert_allclose(tile['center'], pose.translation, atol=1e-8, rtol=0)
        centers.append(tile['center'])
    centers = np.array(centers).reshape(6, 12, 3)
    if previous is not None:
        delta = centers - previous
        expected = np.zeros((6, 3))
        for layer, move in config['updates'][-1].items():
            expected[int(layer)] = move['translation_mm']
        np.testing.assert_allclose(delta, np.repeat(expected[:, None], 12, axis=1), atol=1e-8, rtol=0)
        np.testing.assert_array_equal(delta[[0, 5]], 0.)
        np.testing.assert_allclose(centers-centers[:, :1], previous-previous[:, :1], atol=1e-8, rtol=0)
    return centers


def train(args, root, closure):
    stream = args.step3/'input.jsonl'
    if digest(stream) != closure['input_sha256']:
        raise ValueError('Step 3 training input changed')
    fit = closure['cases']['combined']
    count = fit['stats']['particles']
    job = args.step3/'combined/pede'
    versions = {}
    initial = reconstruction_config(CASES['combined'])
    for name, config in [('nominal', reconstruction_config({})), ('v0', initial)]:
        folder = stage(root, name)
        source = args.step3/('nominal' if name == 'nominal' else 'combined')
        xml = folder/'reconstruction.xml'
        geometry(config).write_xml(xml, acts_metadata=True)
        if digest(xml) != digest(source/'reconstruction.xml') or load(source/'replay.json')['sha256'] != digest(stream):
            raise ValueError('Geometry or replay differs from Step 3')
        previous = inspect_geometry(args.geometry_tool, folder, config)
        versions[name] = dict(geometry_sha256=digest(xml), centers_mm=previous.mean(axis=1).tolist())
    config = initial
    cumulative = {label: 0. for label in LABELS}
    for iteration in (1, 2, 3):
        name = f'v{iteration}'
        config, receipt = correction(config, job, fit, allow_offline_warning=True)
        folder = stage(root, name)
        xml = folder/'reconstruction.xml'
        geometry(config).write_xml(xml, acts_metadata=True)
        write_json(folder/'config.json', config)
        centers = inspect_geometry(args.geometry_tool, folder, config, previous)
        for label in LABELS:
            cumulative[label] += receipt['correction_mm'][label]
        requested = np.zeros((6, 1, 3))
        for label, (layer, axis) in LABELS.items():
            requested[layer, 0, 'XYZ'.index(axis)] = receipt['correction_mm'][label]
        receipt.update(geometry_sha256=digest(xml), centers_mm=centers.mean(axis=1).tolist(),
                       cumulative_mm=cumulative.copy(),
                       max_displacement_error_mm=float(np.max(abs(centers - previous - requested))))
        previous = centers
        versions[name] = receipt
        write_json(folder/'version.json', receipt)
        print(name, receipt['status'], receipt['correction_mm'], flush=True)
        reconstruct(args.build, args.provider, folder, stream, count, closure['ckf_chi2_cut'])
        by_record, stats = audit(folder, count)
        if digest(stream) != closure['input_sha256']:
            raise ValueError('Training input changed')
        print(name, stats, flush=True)
        if iteration < 3:
            # Test the remaining correction against zero. Never pass true offsets into the fit.
            fit, _, _ = solve(folder, args.build, {}, by_record, set())
            write_json(folder/'result.json', dict(stats=stats, **fit))
            job = folder/'pede'
    write_json(root/'versions.json', versions)


def evaluate(args, root, closure):
    # This path can only replay the already frozen XML files. No Pede invocation.
    versions = load(root/'versions.json')
    out = stage(root, 'holdout')
    data = load(args.holdout)
    if (digest(args.holdout) == closure['digitization_sha256'] or
            digest(args.step3/'simulation.xml') not in data['input_sha256'].values()):
        raise ValueError('Independent nominal digitization required')
    stream = out/'input.jsonl'
    count = data['event_count']
    with stream.open('x') as output:
        for i, event in enumerate(data['events']):
            print(json.dumps(frame(i, event['hits']), separators=(',', ':')), file=output)
        print('EOS', count, file=output)
    frozen = digest(stream)
    if frozen == closure['input_sha256'] or count != len(data['events']):
        raise ValueError('Invalid holdout sample')
    write_json(out/'source.json', dict(digitization_sha256=digest(args.holdout), input_sha256=frozen,
                                       particles=count))
    for name, receipt in versions.items():
        folder = stage(out, name)
        xml = folder/'reconstruction.xml'
        shutil.copyfile(root/name/'reconstruction.xml', xml)
        if digest(xml) != receipt['geometry_sha256'] or digest(stream) != frozen:
            raise ValueError('Holdout geometry or input changed')
        reconstruct(args.build, args.provider, folder, stream, count, closure['ckf_chi2_cut'])
        _, stats = audit(folder, count)
        print('holdout', name, stats, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('output', 'build', 'provider', 'step3', 'geometry-tool', 'holdout'):
        parser.add_argument('--'+arg, type=lambda s: Path(s).resolve(strict=False), required=True)
    args = parser.parse_args()
    args.output.mkdir()
    closure = load(args.step3/'closure.json')
    train(args, args.output, closure)
    evaluate(args, args.output, closure)


if __name__ == '__main__':
    main()

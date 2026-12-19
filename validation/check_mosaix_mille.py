"""Exercise MosaixMille without Tracking Audit and verify official records by event."""
import argparse
import json
import os
from pathlib import Path

import numpy as np

from calibration.alignment.mille import records
from geometry.mosaix import Geometry
from geometry.mosaix.cellid import decode, encode
from research_common import prefix
from validation.check_direct_mxcr import run
from validation.check_mosaix_children import write_fixture


def fixture(root, tile, path):
    root.mkdir()
    Geometry().write_xml(root / 'geometry.xml', acts_metadata=True)
    if path is None:
        write_fixture(root / 'export')
        return None
    events = json.loads(path.read_text())['events']
    shots = [sorted(h['cell_id'] for h in event['hits']) for event in events]
    assert len(shots) == 4
    for cells in shots:
        assert sorted(decode(c)[:2] for c in cells) == [(layer, tile) for layer in range(6)]

    def pixels(tf, layer):
        # TF 0 repeats the first event with layer 5 missing. TF 5 closes the stream.
        if tf == 5 or (tf == 0 and layer == 5):
            return []
        return [decode(c)[2:] for c in shots[max(0, tf-1)] if decode(c)[0] == layer]

    write_fixture(root / 'export', pixel_source=pixels, tile=tile)
    return shots


def replay(root, build, provider, workers, tile, multi, boundary, audit=False, extra=(), podio=False):
    out = root / ('selection' if audit else f'workers-{workers}')
    env = {'LD_LIBRARY_PATH': f'{prefix()}/lib:{build}:{os.getenv("LD_LIBRARY_PATH", "")}',
           'LD_PRELOAD': str(provider)}
    params = [f'-Pdd4hep:xml_files={root}/geometry.xml', '-Pacts:MaterialMap=',
              '-Pmosaix_seed_tracks=1', '-PMosaixSplitting:eventAlignment=1',
              f'-Ptelescope_zmq_source:alignment_first_sequence={boundary}',
              f'-Ptelescope_zmq_source:alignment_volume={encode(4, tile, 0, 0)}',
              '-Ptelescope_zmq_source:alignment_global_y_mm=0.005']
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixTracking']
    if audit:
        params.append(f'-Pmosaix_tracking_audit:output={out}/tracks.jsonl')
    else:
        plugins.append('MosaixMille')
        params += [f'-PMosaixMille:output={out}/mille', '-PMosaixMille:diagnostics=1']
    if podio:
        from calibration.reconstruction.mosaix import podio_options
        plugins.extend(['podio', 'MosaixChildAudit'])
        params.extend(podio_options(out))
        params.extend([f'-Pmosaix_tracking_audit:output={out}/tracks.jsonl',
                       f'-Pmosaix_child_audit:output={out}/children.jsonl'])
    if multi:
        params.append('-PMosaixTracking:MosaixAmbiguitySolver:maximumSharedHits=7')
    run(root / 'export', out, build, threads=workers, audit_parent=False,
        extra_plugins=plugins,
        extra_parameters=[*params, *extra], eicrecon_env=env)
    if audit:
        return {(e['tfID'], e['eventID']): e for e in map(json.loads, (out/'tracks.jsonl').read_text().splitlines())}
    return out / 'mille'


def ray(reference, parameters, target):
    # Independent straight-line intersection, holding the L0 track fixed
    # when perturbing the measured surface (also for the fixed planes).
    u, v, phi, theta = parameters
    origin = (reference @ [u, v, 0., 1.])[:3]
    direction = np.array([np.cos(phi)*np.sin(theta), np.sin(phi)*np.sin(theta), np.cos(theta)])
    normal = target[:3, 2]
    offset = origin - target[:3, 3]
    return target[:3, :2].T @ (offset - direction * ((normal @ offset) / (normal @ direction)))


def derivatives(reference, params, transform, eq, maxima):
    prediction = ray(reference, params, transform)
    np.testing.assert_allclose(prediction, np.ravel(eq['prediction']), atol=1e-7, rtol=0)
    for scale in (1., .5):
        for i in range(4):
            step = scale * (1e-4 if i < 2 else 1e-6)
            delta = np.eye(4)[i] * step
            fd = (ray(reference, params+delta, transform) -
                  ray(reference, params-delta, transform)) / (2*step)
            maxima[0] = max(maxima[0], max(abs(fd - np.array(eq['local'])[:, i])))
        for i in (1, 2):
            step = scale * 1e-4
            delta = np.zeros((4, 4))
            delta[i, 3] = step
            fd = (ray(reference, params, transform+delta) -
                  ray(reference, params, transform-delta)) / (2*step)
            maxima[1] = max(maxima[1], max(abs(fd - np.array(eq['global'])[:, i])))
    assert max(maxima) < 2e-5, maxima
    return prediction


def check_track(track, rows, mapping, geometry, tile, version, maxima):
    assert len(rows) == 12 and len(track['equations']) == 6
    reference = np.array(track['equations'][0]['transform'])
    params = np.ravel(track['reference'])
    assert len({eq['source'] for eq in track['equations']}) == 6
    for layer, eq in enumerate(track['equations']):
        layer_id, tile_id, column, row = decode(eq['cell'])
        assert (layer_id, tile_id) == (layer, tile) == (eq['layer'], eq['tile'])
        sensor = mapping[layer, tile]
        assert eq['surface'] == sensor['surface']
        transform = np.array(eq['transform'])
        shift = np.array([0., .005 if layer == 4 and version else 0., 0.])
        center = geometry.tile_pose(layer, tile).apply((0., 0., 0.))
        np.testing.assert_allclose(transform[:3, 3], center + shift, atol=1e-8, rtol=0)
        measured = np.ravel(eq['measurement'])
        point = geometry.pixel_global(layer, tile, column, row)
        np.testing.assert_allclose(transform[:3, :2] @ measured + transform[:3, 3],
                                   point + shift, atol=2e-6, rtol=0)
        prediction = derivatives(reference, params, transform, eq, maxima)
        covariance = np.array(eq['covariance'])
        np.testing.assert_allclose(covariance, np.diag(np.square(geometry.config['pixel_pitch_mm'])/12),
                                   rtol=1e-5, atol=1e-12)
        factor = np.linalg.cholesky(covariance)
        pair = rows[2*layer:2*layer+2]
        labels = list(sensor['labels'].values())
        for _, sigma, local, global_ in pair:
            assert sigma == 1. and set(local) <= {1, 2, 3, 4} and set(global_) <= set(labels)
        # Undo whitening on the bytes read back from the official writer.
        np.testing.assert_allclose(factor @ [r[0] for r in pair], measured-prediction, atol=1e-7)
        for index, keys, expected in [(2, range(1, 5), np.array(eq['local'])),
                                      (3, labels, np.array(eq['global'])[:, 1:3])]:
            if keys:
                values = np.array([[r[index].get(k, 0.) for k in keys] for r in pair])
                np.testing.assert_allclose(factor @ values, expected, atol=1e-10, rtol=1e-11)


def verify(directory, tile, shots, selection, boundary):
    geometry = Geometry()
    sensors = json.loads((directory / 'surfaces.json').read_text())
    mapping = {(s['layer'], s['tile']): s for s in sensors}
    assert len(mapping) == len(sensors) == len({s['surface'] for s in sensors}) == 72
    for layer in range(6):
        for t in range(12):
            sensor = mapping[layer, t]
            assert sensor['volume'] == encode(layer, t, 0, 0)
            expected = {} if layer in (0, 5) else dict(global_y=800002+100*layer, global_z=800003+100*layer)
            assert sensor['labels'] == expected
    binaries = {int(p.stem[1:]): list(records(p)) for p in directory.glob('v*.bin')}
    assert set(binaries) == ({0, 1} if boundary == 2 else {0})
    expected = selection.copy()
    if shots is not None:
        assert set(expected) == {(tf, 0) for tf in range(5)}
        assert expected[0, 0]['alignmentDecisions'] == ['measurementCount']
        assert sum(len(e['alignmentTracks']) for e in expected.values()) >= 2
        if tile == 0 and boundary > 4:
            assert all(expected[tf, 0]['alignmentDecisions'] == ['accepted'] for tf in range(1, 5))
    else:
        assert expected[4, 0]['alignmentDecisions'] == ['accepted', 'accepted']
        assert not expected[3, 0]['resolvedTracks']
    physics = {}
    maxima = [0., 0.]
    events = list(map(json.loads, (directory / 'events.jsonl').read_text().splitlines()))
    assert len(events) == len(expected)
    for event in events:
        tf, child, version = event['tf'], event['event'], event['version']
        assert event['sequence'] == tf and version == int(tf >= boundary)
        selected = expected.pop((tf, child))['alignmentTracks']
        assert len(event['tracks']) == len(selected)
        for index, track in enumerate(event['tracks']):
            assert track['track'] == index
            assert sorted((s['measurement'], s['surface']) for s in selected[index]['states']) == sorted(
                (eq['source'], eq['surface']) for eq in track['equations'])
            rows = binaries[version][track['record']]
            assert rows is not None
            binaries[version][track['record']] = None
            if shots is not None:
                assert sorted(eq['cell'] for eq in track['equations']) == shots[tf-1]
            check_track(track, rows, mapping, geometry, tile, version, maxima)
            physics[event['run'], tf, child, index, version] = rows
    assert not expected and all(row is None for batch in binaries.values() for row in batch)
    print(directory, len(physics), 'records, max local/global error', *maxima)
    return physics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('build', 'provider', 'tile0', 'tile11', 'output'):
        parser.add_argument('--'+arg, type=Path, required=True)
    parser.add_argument('--nominal', action='store_true', help='Keep the initial snapshot through all five TFs')
    args = parser.parse_args()
    boundary = 5 if args.nominal else 2
    args.output.mkdir()
    for name, tile, path in [('tile0', 0, args.tile0), ('tile11', 11, args.tile11), ('multi', 0, None)]:
        if args.nominal and path is None:
            continue
        root = args.output.resolve() / name
        shots = fixture(root, tile, path)
        selection = replay(root, args.build.resolve(), args.provider.resolve(), 1, tile, path is None, boundary, audit=True)
        print(name, {key: e['alignmentDecisions'] for key, e in selection.items()})
        for workers in (1, 4):
            directory = replay(root, args.build.resolve(), args.provider.resolve(), workers, tile, path is None, boundary)
            observed = verify(directory, tile, shots, selection, boundary)
            if workers == 1:
                baseline = observed
            elif observed != baseline:
                raise ValueError('Mille records changed across worker counts')


if __name__ == '__main__':
    main()

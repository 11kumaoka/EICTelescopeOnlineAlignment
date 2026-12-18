"""Replay equivalent static compacts and compare with operator-approved dynamic runs."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from research_common import digest, write_json
from validation.check_mosaix_batches import check_files
from validation.check_mosaix_closure import CASES, reconstruct, reconstruction_config
from validation.check_mosaix_offline import inspect_geometry


def static(args):
    root = args.output
    root.mkdir()
    config = reconstruction_config(CASES['combined'])
    for version in (0, 1, 2):
        name = f'v{version}'
        folder = root/name
        folder.mkdir()
        state = read(args.one/'mailbox'/(name+'.json'))
        if version:
            config['updates'].append({k: dict(translation_mm=v, rotation_vector_rad=[0.,0.,0.])
                                      for k, v in state['increment_mm'].items()})
        geometry(config).write_xml(folder/'reconstruction.xml', acts_metadata=True)
        inspect_geometry(args.tool, folder, config)
        if version:
            reconstruct(args.build, args.provider, folder, args.step3/'input.jsonl', 7200, 15)
        else:
            assert digest(folder/'reconstruction.xml') == digest(args.step3/'combined/reconstruction.xml')
        print('static', name, flush=True)


def events(folder, version):
    result = {}
    with (folder/'tracks.jsonl').open() as lines:
        for event in map(json.loads, lines):
            if event['tfID']//2400 == version:
                key = event['tfID'], event['eventID']
                assert key not in result
                result[key] = event
    return result


def compare(a, b, errors, field=''):
    if isinstance(a, dict):
        assert a.keys() == b.keys()
        for k in a:
            compare(a[k], b[k], errors, k)
    elif isinstance(a, list):
        assert len(a) == len(b)
        for x, y in zip(a, b):
            compare(x, y, errors, field)
    elif isinstance(a, float):
        assert np.isfinite(a) and np.isfinite(b)
        errors[field] = max(errors[field], abs(a-b))
    else:
        assert a == b, (field, a, b)


def metrics(tracks, folder, ref):
    tiles = {t['volume_id']: t for t in read(ref/'surfaces.json')['tiles']}
    mapping = {s['surface']: tiles[s['volume']] for s in read(folder/'mille/surfaces.json')}
    residuals = [[] for _ in range(6)]
    chi = ndf = resolved = accepted = 0
    for event in tracks.values():
        resolved += len(event['resolvedTracks'])
        accepted += len(event['alignmentTracks'])
        for track in event['resolvedTracks']:
            chi += track['chi2']
            ndf += track['ndf']
            for s in track['states']:
                t = mapping[s['surface']]
                basis = np.array([t['column'], t['row']]).T[1:]
                residuals[t['layer']].append(1000*basis @ s['residualMM'])
    means = np.array([np.mean(x, axis=0) for x in residuals])
    return dict(resolved=resolved, accepted=accepted, acceptance=accepted/resolved, chi2_ndf=chi/ndf,
                residual_rms_um=np.sqrt(np.mean(np.square(np.concatenate(residuals)))),
                mean_rms_um=np.sqrt(np.mean(means**2)), mean_yz_um=means.tolist(),
                sigma_yz_um=[np.std(x, axis=0).tolist() for x in residuals])


def verify(args):
    results = {}
    reference, _ = check_files(args.one)
    for run in (args.one, args.four):
        box = run/'mailbox'
        decoded, batches = check_files(run)
        assert reference == decoded
        assert read(box/'active.json')['eos'] and read(box/'active.json')['version'] == 2
        assert len(list(box.glob('rejection-*.json'))) == 11
        for line in (run/'mille/events.jsonl').read_text().splitlines():
            event = json.loads(line)
            assert event['tf'] == event['sequence'] and event['version'] == event['tf']//2400
        pid = read(run/'progress.json')['pid']
        previous = {}
        for v in (0, 1, 2):
            name = f'v{v}'
            active = read(box/(name+'.json'))
            assert active['pid'] == pid and active['first_sequence'] == v*2400
            assert active['snapshot_sha256'] == read(args.one/'mailbox'/(name+'.json'))['snapshot_sha256']
            if v:
                assert active['parent_version'] == v-1 and active['applied'] and active['manual_approval']
                assert not active['holdout_validated']
                parent = batches[v-1, 0]
                assert parent['snapshot_sha256'] == active['parent_snapshot_sha256']
                assert parent['fit_id'] == active['fit_id'] and parent['accepted_tracks'] == 1000
                assert digest(Path(parent['mille'])) == active['binary_sha256']
            ref = args.output/name
            expected = {t['volume_id']: t['center'] for t in read(ref/'surfaces.json')['tiles']}
            report = read(run/'mille'/(name+'.surfaces.json'))
            assert report['snapshot_sha256'] == active['snapshot_sha256']
            actual = {t['volume']: np.array(t['center_mm']) for t in report['positions']}
            assert len(actual) == 72 and expected.keys() == actual.keys()
            pos_error = max(np.max(abs(actual[k]-expected[k])) for k in actual)
            assert pos_error < 1e-8
            if v:
                deltas = {c['volume_id']: c['translation_mm'] for c in active['corrections']}
                assert len(deltas) == 48
                for k in actual:
                    if k in deltas:
                        np.testing.assert_allclose(actual[k]-previous[k], deltas[k], atol=1e-11, rtol=0)
                    else:
                        np.testing.assert_array_equal(actual[k], previous[k])
            previous = actual
            dynamic = events(run, v)
            assert dynamic == events(args.one, v)
            errors = Counter()
            compare(dynamic, events(ref if v else args.step3/'combined', v), errors)
            summary = metrics(dynamic, run, ref)
            n = sum(len(m['events']) for (version, _), m in batches.items() if version == v)
            assert summary['accepted'] == n == read(run/'mille'/(name+'.stats.json'))['accepted_tracks']
            assert all(e['input_sequence']//2400 == version for (version, _), m in batches.items()
                       for e in m['events'])
            summary.update(pid=pid, max_position_error_mm=pos_error, static_difference=dict(errors), records=n)
            results[run.name+'-'+name] = summary
            print(run.name, name, n, pos_error, dict(errors), flush=True)
    write_json(args.output/'comparison.json', results)
    assert all(max(v['static_difference'].values()) < 1e-8 for v in results.values())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in [('build','build/step1'), ('provider','result/libalgorithms_tracking.so'),
                          ('step3','result/step3/final'), ('tool','build/geom4/MosaixGeometryAudit'),
                          ('output',None), ('one',None), ('four',None)]:
        parser.add_argument('--'+name, type=lambda s: Path(s).resolve(), default=default, required=default is None)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    if not args.verify_only:
        static(args)
    verify(args)

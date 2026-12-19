"""Cross-check merged MOSAIX clustering, tracking, monitoring and Mille data."""
import argparse
import json
import math
import os
from pathlib import Path

import ROOT
import numpy as np

from calibration.reconstruction.mosaix import podio_options
from validation.check_mosaix_podio import verify as verify_podio
from calibration.alignment.mille import records as mille_records
from geometry.mosaix import Geometry, encode
from research_common import prefix, write_json
from validation.check_mosaix_closure import reconstruction_geometry
from validation.check_mosaix_clustering import SWITCH, sender
from validation.check_mosaix_monitoring_tracking import records, run_mxtf
from validation.check_mosaix_track_monitoring import check_summary, expected_values, read
from validation.monitor_measured_mxtf import inspect


def verify_monitor(root):
    children, rows = [records(root, name) for name in ('children', 'tracks')]
    assert [(c['tfID'], c['eventID']) for c in children] == [(t['tfID'], t['eventID']) for t in rows]
    groups = expected_values(children, rows)
    index = read(root/'snapshots/latest.json')
    summary = index['track_summary']
    check_summary(summary, groups)
    assert index['timeframes'] == read(root/'eos.json')['data_messages_emitted']
    with ROOT.TFile.Open(str(root/'monitoring.root')) as final:
        assert json.loads(str(final.Get('track_summary').GetString())) == summary
    with ROOT.TFile.Open(str(root/'snapshots'/index['file'])) as snapshot:
        assert json.loads(str(snapshot.Get('snapshot_metadata').GetString())) == index
    report = {}
    for (run, version), values in groups.items():
        block = summary[run][version]
        def stats(metric, data, tolerance):
            n = metric['count']
            if not n:
                assert not data
                return None
            mean = metric['sum']/n
            sigma = math.sqrt(max(0., metric['sum_squares']/n-mean**2))
            np.testing.assert_allclose([mean, sigma], [np.mean(data), np.std(data)], rtol=0, atol=tolerance)
            return dict(n=n, mean=mean, sigma=sigma)
        entry = dict(events=block['events'], tracks=block['tracks'],
                     chi2_ndf=stats(block['chi2_ndf'], values['track_chi2_ndf'], 1.e-6))
        for axis in 'xy':
            entry[f'residual_{axis}_um'] = [stats(m, values[f'residual_{axis}_l{i}'], .00005)
                                           for i, m in enumerate(block[f'residual_{axis}_um'])]
        if (root/'mailbox').exists():
            counts = read(root/f'mille/v{version}.stats.json')
            assert entry['tracks'] == counts['resolved_tracks']
        report[f'{run}/v{version}'] = entry
        print(root.name, run, version, entry['events'], entry['tracks'], entry['chi2_ndf'])
    write_json(root/'verified.json', report)


def replay(args, name, workers, enabled, frames, dynamic=False, measured=False):
    root = args.output/name
    xml = args.output/(name+'.xml')
    if dynamic or measured:
        Geometry().write_xml(xml, acts_metadata=True)
    else:
        reconstruction_geometry({4: (5, 0)}, xml)
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting',
               'MosaixChildAudit', 'MosaixTracking', 'MosaixMonitoring', 'MosaixMille', 'podio']
    env = {'LD_LIBRARY_PATH': f'{prefix()}/lib:{args.build}:{os.getenv("LD_LIBRARY_PATH", "")}',
           'JANA_PLUGIN_PATH': f'{args.build}:{os.getenv("JANA_PLUGIN_PATH", "")}',
           'LD_PRELOAD': str(args.provider)}
    params = [f'-Pdd4hep:xml_files={xml}', '-Pacts:MaterialMap=', '-Pmosaix_seed_tracks=1',
              f'-Pmosaix_child_audit:output={root}/children.jsonl', SWITCH+str(enabled),
              f'-Pmosaix_tracking_audit:output={root}/tracks.jsonl',
              '-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
              f'-PMosaixMonitoring:snapshotDirectory={root}/snapshots',
              f'-PMosaixMonitoring:output={root}/monitoring.root', f'-PMosaixMille:output={root}/mille',
              '-PMosaixSplitting:eventAlignment=1', f'-Ptelescope_zmq_source:alignment_volume={encode(4,0,0,0)}',
              f'-Ptelescope_zmq_source:alignment_first_sequence={2 if dynamic else len(frames)}',
              '-Ptelescope_zmq_source:alignment_global_y_mm=0.005']
    if name == "five-plane":
        params += ["-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask=31",
                   f"-PMosaixSplitting:alignmentConfig={Path('calibration/alignment/config/mosaix_five_yz.json').resolve()}"]
    if measured:
        params += ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1']
    params += podio_options(root)
    run_mxtf(args.build, root, workers, plugins, params, env, send=sender(frames))
    verify_podio(root)
    verify_monitor(root)
    children, tracks = [records(root, n) for n in ('children', 'tracks')]
    journal = sorted(map(json.loads, (root/'mille/events.jsonl').read_text().splitlines()),
                     key=lambda e: (e['tf'], e['event']))
    if name == 'five-plane':
        assert len(tracks) == len(journal) == len(frames)
        assert all(t['alignmentDecisions'] == ['accepted'] and len(t['alignmentTracks']) == 1
                   and t['alignmentTracks'][0]['measurements'] == 5 for t in tracks)
        assert all(len(e['tracks']) == 1 for e in journal)
        assert read(root/'mille/v0.stats.json')['accepted_tracks'] == len(frames)
        assert len(list((root/'mille').glob('*.complete.json'))) == len(frames)
        return
    if measured:
        assert tracks and len(journal) == len(tracks)
        if name == 'four-plane':
            assert len(tracks) == 4 and all(t['alignmentDecisions'] == ['measurementCount'] for t in tracks)
        assert all(len(t['alignmentDecisions']) == len(t['resolvedTracks']) for t in tracks)
        assert not any(t['alignmentTracks'] for t in tracks)
        assert not any(e['tracks'] for e in journal)
        assert not list((root/'mille').glob('*.dat')) and not list((root/'mille').glob('*.complete.json'))
        assert read(root/'mille/v0.stats.json')['accepted_tracks'] == 0
        return
    binary = {v: list(mille_records(root/f'mille/v{v}.bin')) for v in range(int(dynamic)+1)}
    assert len(children) == len(tracks) == len(journal) == sum(map(len, binary.values())) == len(frames)
    geometry = Geometry()
    compare = []
    for child, track, event in zip(children, tracks, journal, strict=True):
        tf = child['tfID']
        assert tf == track['tfID'] == event['tf']
        version = int(dynamic and tf >= 2)
        assert child['alignmentVersion'] == event['version'] == version
        assert len(child['rawHits']) == (18 if enabled else 6)
        assert len(child['recHits']) == track['measurements'] == 6
        for hit, info in zip(child['recHits'], child['hits'], strict=True):
            layer = info['layer']
            xs = (120,121) if enabled else (120,)
            center = np.mean([geometry.pixel_global(layer, 0, x, 30) for x in xs], axis=0)
            if layer == 4 and (not dynamic or version):
                center[1] += .005
            np.testing.assert_array_equal(hit['positionMM'], center.astype(np.float32))
            if enabled:
                assert info['parentRawHitIndices'] == [layer,layer+6,layer+12]
        assert track['alignmentDecisions'] == ['accepted']
        entry, = event['tracks']
        block = binary[version][entry['record']]
        assert len(block) == 12
        if tf >= 2:
            compare.append((child['recHits'], child['rawHits'], track, block))
    return compare


def max_difference(left, right):
    # Compact XML and runtime translations differ by double roundoff.
    # IDs, labels, decisions and association order must match exactly.
    assert type(left) is type(right)
    if isinstance(left, dict):
        assert left.keys() == right.keys()
        return max((max_difference(left[k], right[k]) for k in left), default=0.)
    if isinstance(left, (list, tuple)):
        return max((max_difference(a, b) for a, b in zip(left, right, strict=True)), default=0.)
    if isinstance(left, float):
        assert math.isclose(left, right, abs_tol=1.e-10, rel_tol=1.e-13), (left, right)
        return abs(left-right)
    assert left == right
    return 0.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=Path('build/step1'))
    parser.add_argument('--provider', type=Path, default=Path('result/libalgorithms_tracking.so'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--measured', type=Path)
    args = parser.parse_args()
    args.build, args.provider, args.output = args.build.resolve(), args.provider.resolve(), args.output.resolve()
    args.output.mkdir()
    for enabled in (0, 1):
        # Repeated first pixel and unequal member indices discriminate the distinct
        # centroid from both the representative pixel and the raw arithmetic mean.
        hits = [[i, 0, x, 30, 1] for x in ((120,121,120) if enabled else (120,)) for i in range(6)]
        frames = [dict(timeframe_id=i, hits=hits) for i in range(4)]
        static = replay(args, f'static-{enabled}', 1, enabled, frames)
        for n in (1,4):
            live = replay(args, f'dynamic-{enabled}-{n}', n, enabled, frames, dynamic=True)
            assert [t[:2] for t in live] == [t[:2] for t in static]
            for i, name in [(2, 'ACTS'), (3, 'Mille')]:
                print(name, 'max difference', max_difference([a[i] for a in live], [b[i] for b in static]))
        print('Matched static, dynamic 1/4 workers and Mille equations, clustering', enabled)
    four = [dict(timeframe_id=i, active_layer_mask=23, hits=[[l,0,120,30,1] for l in (0,1,2,4)])
            for i in range(4)]
    replay(args, 'four-plane', 1, 1, four, measured=True)
    five = [dict(timeframe_id=i, active_layer_mask=31, hits=[[l,0,120,30,1] for l in range(5)])
            for i in range(4)]
    replay(args, 'five-plane', 1, 1, five, measured=True)
    if args.measured:
        frames, _ = inspect(args.measured.read_bytes())
        for enabled in (0,1):
            replay(args, f'measured-{enabled}', 4, enabled, frames, measured=True)


if __name__ == '__main__':
    main()

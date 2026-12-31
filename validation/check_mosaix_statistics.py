"""Cross-check Statistics samples against wire, child/track audits and sealed Mille receipts."""

import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
import subprocess
import time

from validation.mosaix_stream import wire_lines


def rows(path):
    with path.open() as stream:
        yield from map(json.loads, stream)


def samples(directory):
    path, = directory.glob('statistics-*.jsonl')
    data = list(rows(path))
    assert data[-1]['final'] and not any(r['final'] for r in data[:-1])
    assert len({(r['run_id'], r['run_number']) for r in data}) == 1
    for r in data:
        assert r['received'] >= r['processed']
    for a, b in zip(data, data[1:]):
        assert a['elapsed'] < b['elapsed']
        for key in ('received', 'processed', 'beam', 'coincident', 'tracks', 'candidates',
                    'alignment', 'updates', 'rollbacks', 'version'):
            if a[key] is not None:
                assert a[key] <= b[key], key
    return data


def windows(frames):
    occupancy = Counter()
    layer_hits = [set() for _ in range(6)]
    mask = 0
    for i, frame in enumerate(frames):
        assert frame['timeframe_id'] == i
        mask = frame.get('active_layer_mask', 63)
        for layer, _, _, _, window in frame['hits']:
            layer_hits[layer].add((i, window))
    for hits in layer_hits:
        occupancy.update(hits)
    return dict(received=i+1, processed=i+1, beam=len(occupancy),
                coincident=sum(n >= 2 for n in occupancy.values()),
                layers=[len(h) if mask & (1 << k) else None for k, h in enumerate(layer_hits)])


def check(root):
    data = samples(root/'snapshots')
    r = data[-1]
    measured = (root/'frames.jsonl').exists()
    captured = (root/'received').exists() or (root/'builder/wire.jsonl').is_file()
    if measured:
        expected = windows(rows(root/'frames.jsonl'))
    elif captured:
        expected = windows(map(json.loads, wire_lines(root)))
    else:
        # Rollback probes use the original ETFB input without an MXTF wire file.
        assert json.loads((root/'proof.json').read_text())['state'] == 'rolled_back'
        n = json.loads((root/'eos.json').read_text())['data_messages_emitted']
        expected = dict(received=n, processed=n)
    if measured:
        expected.update(candidates=None, tracks=None, alignment=None, remaining=None)
    else:
        children = list(rows(root/'children.jsonl'))
        fits = list(rows(root/'tracks.jsonl'))
        records = Counter()
        for path in (root/'mille').glob('v*-batch-*.*complete.json'):
            batch = json.loads(path.read_text())
            records[batch['version']] += len(batch['events'])
        versions = [json.loads(p.read_text()) for p in (root/'mailbox').glob('v[0-9]*.json')]
        version = max(v['version'] for v in versions)
        rollback = sum('restore_version' in v for v in versions)
        expected.update(candidates=len(children), tracks=sum(len(e['resolvedTracks']) for e in fits),
                        alignment=sum(records.values()), remaining=1000-records[version] % 1000,
                        version=version, updates=len(versions)-1-rollback, rollbacks=rollback)
        if captured:
            failed = {e['tfID'] for e in fits if not e['resolvedTracks']}
            assert failed and failed <= {f['timeframe_id'] for f in map(json.loads, wire_lines(root)) if f['hits']}
        assert r['remaining'] == json.loads((root/f'mille/v{version}.stats.json').read_text())['remaining_tracks']
        assert r['alignment'] == sum(len(e['tracks']) for e in rows(root/'mille/events.jsonl'))
    assert expected.items() <= r.items(), (expected, r)
    print(root, len(data), 'samples, maximum in flight', max(x['received']-x['processed'] for x in data), r)
    return expected


def test_replay(root, benchmark, mille):
    from geometry.mosaix import Geometry
    from validation.check_mosaix_monitoring_tracking import replay, records
    from validation.check_mosaix_track_monitoring import send_frames

    build = Path('build/step1').resolve()
    provider = Path('result/libalgorithms_tracking.so').resolve()
    root.mkdir()
    rates = {True: [], False: []}
    # Two straight particles in separate tiles, same nominal integration window.
    pair = [[layer, tile, 120, 30, 1] for tile in (0, 1) for layer in range(6)]
    frames = [dict(timeframe_id=i, hits=hits) for i, hits in enumerate([
        [], [[0, 0, 12, 34, 1], [0, 0, 13, 34, 1]], pair, pair[:2], pair[:6]])]
    for i, enabled in enumerate([False, True, True, False, False, True] if benchmark else [True]):
        path = root/str(i)
        path.mkdir()
        Geometry().write_xml(path/'geometry.xml', acts_metadata=True)
        directory = path/'snapshots'

        def send(command, receiver):
            if not benchmark:
                send_frames(command, receiver, frames, None)
                return
            start = time.monotonic()
            subprocess.run([*command, '--benchmark', str(benchmark)], check=True, timeout=180)
            assert receiver.wait(timeout=60) == 0
            rates[enabled].append((benchmark+4)/(time.monotonic()-start))

        params = [f'-PMosaixMille:output={path}/mille', '-PMosaixMille:versioned=1'] if mille else []
        params.extend([
            '-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
            f'-PMosaixMonitoring:statisticsEnabled={int(enabled)}',
            f'-PMosaixMonitoring:snapshotDirectory={directory}',
            f'-Ptelescope_zmq_source:high_water_mark={benchmark+10}'])
        out = replay(build, provider, path, 'mxtf', 4, True, send=send, extra=params,
                     extra_plugins=['MosaixMille'] if mille else [])
        tracks = records(out, 'tracks')
        if benchmark:
            assert len(tracks) == benchmark and all(len(e['resolvedTracks']) == 1 for e in tracks)
            print(enabled, rates[enabled][-1], flush=True)
        if enabled:
            r = samples(directory)[-1]
            assert r['tracks'] == sum(len(e['resolvedTracks']) for e in tracks)
            assert r['candidates'] == len(records(out, 'children'))
            if mille:
                batches = list((path/'mille').glob('v*-batch-*.*complete.json'))
                committed = sum(len(json.loads(b.read_text())['events']) for b in batches)
                assert r['alignment'] == committed and r['remaining'] == 1000 - committed % 1000
            if not benchmark:
                assert sum(e['tfID'] == 2 for e in tracks) == 2
                assert windows(frames).items() <= r.items() and (r['beam'], r['coincident']) == (4, 3)
                print(r)
        else:
            assert not list(directory.glob('statistics-*.jsonl'))
    if benchmark:
        print('Median TF/s', {key: statistics.median(values) for key, values in rates.items()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', nargs='*', type=Path)
    parser.add_argument('--truth', type=Path)
    parser.add_argument('--replay', type=Path)
    parser.add_argument('--mille', action='store_true')
    parser.add_argument('--benchmark', type=int, default=0)
    args = parser.parse_args()
    if args.truth:
        with (args.truth/'beam/primaries.hepmc3').open() as source:
            particles = sum(line.startswith('P ') and line.split()[-1] == '1' for line in source)
        arrivals = list(rows(args.truth/'composer/arrival_ledger.jsonl'))
        assert particles == len(arrivals) == len({e['injection'] for e in arrivals})
        print('Generated particles', particles)
    for run in args.runs:
        check(run)
    if args.replay:
        test_replay(args.replay.resolve(), args.benchmark, args.mille)

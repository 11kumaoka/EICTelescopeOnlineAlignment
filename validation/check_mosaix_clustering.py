"""Exercise the parent MOSAIX factory, Unfolder and aligned ACTS with real MXTF transport."""
import argparse
import json
import math
import os
import subprocess
from pathlib import Path

from geometry.mosaix import Geometry, encode
from validation.check_mosaix_monitoring import board_fixture, board_run
from validation.check_mosaix_monitoring_tracking import records, replay, run_mxtf
from validation.check_mosaix_track_monitoring import send_frames
from validation.monitor_measured_mxtf import inspect, require

SWITCH = '-PMosaixSplitting:MosaixHitReconstruction:enableClustering='


def sender(frames):
    def send(command, receiver):
        send_frames(command, receiver, frames, None)
    return send


def check_pixels(build, root, geometry, enabled):
    # The last two windows both overflow the RawTrackerHit picosecond field.
    a = [0, 0, 10, 20, 1]
    b = [0, 0, 11, 20, 1]
    c = [0, 0, 12, 21, 1]
    cases = [
        ([], []), ([a], [[0]]), ([a, b], [[0, 1]]),
        ([a, c, b, a], [[0, 1, 2, 3]]),
        ([a, c], [[0], [1]]), ([a, b[:-1]+[2]], [[0], [1]]),
        ([a, [1, *b[1:]]], [[0], [1]]), ([a, [0, 1, *b[2:]]], [[0], [1]]),
        ([a[:-1]+[50], b[:-1]+[51]], [[0], [1]]),
        ([[0, 0, 0, 0, 1], [0, 0, 155, 443, 1], [0, 0, 1, 0, 1]], [[0, 2], [1]]),
    ]
    check_parents(build, root, geometry, enabled, cases, f'pixels-{enabled}', 1)


def flood_fill(hits):
    # Independent reference for the measured sample. Compare coordinates
    # directly without using the C++ address lookup or union-find.
    remaining = set(range(len(hits)))
    groups = []
    while remaining:
        todo = [min(remaining)]
        remaining.remove(todo[0])
        group = []
        while todo:
            i = todo.pop()
            group.append(i)
            layer, tile, x, y, window = hits[i]
            for j in list(remaining):
                other, sensor, col, row, w = hits[j]
                if ((layer, tile, window) == (other, sensor, w)
                        and max(abs(x-col), abs(y-row)) <= 1):
                    remaining.remove(j)
                    todo.append(j)
        groups.append(sorted(group))
    return groups


def check_parents(build, root, geometry, enabled, cases, name, workers, frames=None, limit=0):
    if frames is None:
        frames = [dict(timeframe_id=i, hits=hits) for i, (hits, _) in enumerate(cases)]
    out = root / name
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixParentAudit']
    params = ['-PMosaixSplitting:reconstructOnly=1', f'-Pdd4hep:xml_files={root}/geometry.xml',
              '-Pacts:MaterialMap=', SWITCH + str(enabled), '-Pmosaix_audit:check_rec_hits=1',
              f'-PMosaixTimeframeSelection:max_raw_hits_per_tf={limit}',
              f'-Pmosaix_audit:output={out}/events.jsonl']
    env = {key: f"{build}:{os.getenv(key, '')}" for key in ('LD_LIBRARY_PATH', 'JANA_PLUGIN_PATH')}
    run_mxtf(build, out, workers, plugins, params, env, send=sender(frames))
    rows = sorted(map(json.loads, (out / 'events.jsonl').read_text().splitlines()))
    for i, ((hits, groups), row) in enumerate(zip(cases, rows, strict=True)):
        result = row[-1]
        require(row[0] == i and len(row[4]) == len(hits), row)
        if limit and len(hits) > limit:
            require(result['rec_hits'] == 0 and not result.get('clusters'), row)
            continue
        if not enabled:
            require(result == {'rec_hits': len(hits)}, row)
            continue
        require(result['rec_hits'] == len(groups), row)
        for group, rec in zip(groups, result['clusters'], strict=True):
            require(rec['members'] == group, rec)
            pixels = {tuple(hits[j][:4]) for j in group}
            points = [geometry.pixel_global(*p) for p in pixels]
            mean = [sum(axis)/len(points) for axis in zip(*points)]
            require(all(abs(a-b) < 1e-5 for a, b in zip(mean, rec['position'], strict=True)), (mean, rec))
            require(rec['timeError'] == 50000 and
                    math.isclose(rec['time'], row[4][group[0]][2]/1000, rel_tol=1e-6), rec)
    print(f'{name}: {len(rows)} TF, {sum(len(row[4]) for row in rows)} RawHits, '
          f'{sum(row[-1]["rec_hits"] for row in rows)} RecHits verified')


def check_board(build, root, geometry):
    # ETFB carries charge and per-pixel packet sequence. Neither determines
    # the centroid or window identity. A late member must remain excludable.
    frames = list(board_fixture())
    for layer in frames[1]['frame']['layers'].values():
        pixels = layer['windows'][0]['hits']
        pixels.append(dict(pixels[0], sequence=1, pixel_x=121, signal=99))
    late = frames[2]['frame']['layers']['layer1']['windows'][-1]
    late['hits'].append(dict(late['late_hits'][0], sequence=4, pixel_x=121))

    def send(command, log, receiver):
        payload = ''.join(json.dumps(f) + '\n' for f in frames) + 'EOS 3\n'
        subprocess.run(command, input=payload, text=True, stdout=log, stderr=subprocess.STDOUT,
                       timeout=60, check=True)

    out = root / 'board'
    board_run(build, out, root / 'geometry.xml', 1, extra=[SWITCH+'1'], send=send)
    child, = records(out, 'children')
    require(len(child['rawHits']) == 12 and len(child['recHits']) == 6, child)
    for info, rec in zip(child['hits'], child['recHits'], strict=True):
        layer = info['layer']
        points = [geometry.pixel_global(layer, 0, x, 30) for x in (120, 121)]
        require(all(abs(sum(axis)/2 - coord) < 1e-5
                    for axis, coord in zip(zip(*points), rec['positionMM'], strict=True)), rec)
    import ROOT
    with ROOT.TFile.Open(str(out / 'monitoring.root')) as source:
        require(source.Get('hit_xy_l1').GetEntries() == 6, 'Board window or late hit merged')
    print('ETFB: 1:99 charge, same-window centroid, late and incomplete hits verified')


def check_tracking(build, root, provider, workers, enabled):
    # Symmetric neighbors have the same centroid as a single central pixel.
    # Interleave layers so parent membership is non-contiguous.
    offsets = (-1, 0, 1) if enabled else (0,)
    hits = [[l, 0, 120+dx, 30, 1] for dx in offsets for l in range(6)]
    frames = [dict(timeframe_id=i, hits=hits if i in (0, 2) else []) for i in range(3)]
    folder = root / f'tracking-{enabled}-{workers}'
    folder.mkdir()
    (folder / 'geometry.xml').symlink_to(root / 'geometry.xml')
    out = replay(build, provider, folder, 'mxtf', workers, True,
                 extra=[SWITCH + str(enabled)], send=sender(frames))
    parents = records(out, 'parents')
    children = records(out, 'children')
    tracks = records(out, 'tracks')
    require([p['children'] for p in parents] == [1, 0, 1], parents)
    require([c['tfID'] for c in children] == [0, 2], children)
    for child, fit in zip(children, tracks, strict=True):
        tf = child['tfID']
        require(child['alignmentVersion'] == parents[tf]['alignmentVersion'] == tf//2, child)
        require(len(child['rawHits']) == len(hits) and len(child['recHits']) == 6, child)
        for j, info in enumerate(child['hits']):
            layer = info['layer']
            require(info['nominalWindow']['relativeWindow'] == 1, info)
            if enabled:
                require(info['parentRawHitIndices'] == [layer, layer+6, layer+12] and
                        info['firstChildRawHitIndex'] == 3*j, info)
                require([h[0] for h in child['rawHits'][3*j:3*j+3]] ==
                        [encode(layer, 0, 120+dx, 30) for dx in offsets], child)
        require(len(child['seedPaths']) == 1 and fit['tfID'] == tf and fit['measurements'] == 6
                and len(fit['tracks']) == len(fit['resolvedTracks']) == 1
                and math.isfinite(fit['resolvedTracks'][0]['chi2']), fit)
        child.pop('physicsEventNumber')
    print(f'ACTS enableClustering={enabled} workers={workers}: 2 children, 2 seeds, 2 resolved tracks')
    return children, tracks


def check_time_clusters(build, root, provider, mode):
    from calibration.reconstruction.mosaix import podio_options
    from validation.check_mosaix_podio import verify

    # Both trajectories cross the same six planes in the same window.
    one = [[i, 0, 120, 30, 1] for i in range(6)]
    two = [[i, 4, 120, 30, 1] for i in range(6)]
    later = [[*h[:4], 5] for h in one]
    # Five layers with no good straight-line seed must still form a child.
    scattered = [[i, t, 120, 30, 1] for i, t in enumerate([0, 11, 4, 6, 2])]
    cases = [one + two, one[:3], one[:4], later + one, scattered, []]
    folder = root / f'identification-{mode}'
    folder.mkdir()
    (folder / 'geometry.xml').symlink_to(root / 'geometry.xml')
    prefix = '-PMosaixTimeframeSplitter:'
    frames = [dict(timeframe_id=i, hits=h) for i, h in enumerate(cases)]
    out = replay(build, provider, folder, 'mxtf', 4, True, send=sender(frames),
                 extra_plugins=['podio'],
                 extra=[*podio_options(folder / 'mxtf-4-on'), SWITCH + '1',
                        prefix + 'event_identification=' + mode, prefix + 'search_time_ns=55000',
                        prefix + 'min_coincident_layers=5', prefix + 'recovery_min_layers=4',
                        prefix + 'recovery_max_residual_z_mm=1', '-PMosaixMonitoring:trackEnabled=1'])
    parents = records(out, 'parents')
    children = records(out, 'children')
    tracks = records(out, 'tracks')
    counts = [p['children'] for p in parents]
    if mode == 'track':
        require(counts[:4] == [2, 1, 1, 2], counts)
        require(all('forwardHitIds' in c for c in children), 'Legacy metadata')
    else:
        require(counts == [1, 0, 1, 2, 1, 0], counts)
        require(len(children[0]['seedPaths']) == 2 and len(children[0]['hits']) == 12, 'Two seeds')
        require(len(tracks[0]['resolvedTracks']) == 2, 'Two resolved tracks in one event')
        require(children[1]['recoveredZ'] and not children[0]['recoveredZ'], 'Recovery')
        require([c['peakTimeNs'] for c in children[2:4]] == [50000, 250000], 'Time ordering')
        require(all(c['searchTimeNs'] == 55000 and c['alignmentVersion'] == int(c['tfID'] >= 2)
                    for c in children), 'Time settings or alignment propagation')
        require(not children[-1]['seedPaths'] and not tracks[-1]['resolvedTracks'], 'Timing-only event')
        refs = [(c['tfID'], h['parentRecHitIndex']) for c in children for h in c['hits']]
        require(len(set(refs)) == len(refs), 'Reused parent hit')
    verify(out)
    print(f'Event identification {mode}: {counts}')


def check_selection(build, root, provider, enabled):
    import ROOT
    from calibration.reconstruction.mosaix_snapshot import compare_snapshot

    # An extra adjacent hit on one layer would merge into the same cluster.
    # Selection must count raw pixels before clustering, including duplicates.
    six = [[layer, 0, 120, 30, 1] for layer in range(6)]
    cases = [six, six + [[5, 0, 121, 30, 1]], [], [six[0]] * 1001, six]
    frames = [dict(timeframe_id=i, hits=hits) for i, hits in enumerate(cases)]
    folder = root / f'selection-{enabled}'
    folder.mkdir()
    (folder / 'geometry.xml').symlink_to(root / 'geometry.xml')
    snapshots = folder / 'snapshots'
    out = replay(build, provider, folder, 'mxtf', 4, True,
                 extra=[SWITCH + str(enabled), '-PMosaixTimeframeSelection:max_raw_hits_per_tf=6',
                        '-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
                        f'-PMosaixMonitoring:snapshotDirectory={snapshots}'], send=sender(frames))
    parents = records(out, 'parents')
    require([(p['tfID'], p['hits'], p['children']) for p in parents] ==
            [(0, 6, 1), (1, 7, 0), (2, 0, 0), (3, 1001, 0), (4, 6, 1)], parents)
    for stage in ('children', 'tracks'):
        require([row['tfID'] for row in records(out, stage)] == [0, 4], stage)
    meta = json.loads((snapshots / 'latest.json').read_text())
    with ROOT.TFile.Open(str(out / 'monitoring.root')) as final, ROOT.TFile.Open(str(snapshots / meta['file'])) as snap:
        for _ in compare_snapshot(final, snap, meta):
            pass
        counts = final.Get('timeframes')
        require([counts.GetBinContent(i) for i in (1, 2, 5, 6)] == [5, 1, 3, 2], 'TF selection counts')
        raw = final.Get('raw_hits_per_tf')
        mask = final.Get('pixel_mask_counts')
        require([mask.GetBinContent(1, y) for y in (1, 2, 3)] == [12, 0, 12], 'Disabled mask')
        require(raw.GetEntries() == raw.Integral() == 5 and raw.GetBinContent(raw.FindBin(1001)) == 1,
                'Raw hit distribution')
        for i in range(6):
            layer = final.Get(f'raw_hits_per_tf_l{i}')
            # Every active layer contributes once per TF, even when empty/rejected.
            expected = [sum(hit[0] == i for hit in hits) for hits in cases]
            require(layer.GetEntries() == len(cases), 'Layer raw hit entries')
            require(layer.GetBinContent(0) == expected.count(0), 'Zero hit count')
            for bin_id in range(1, layer.GetNbinsX() + 2):
                require(layer.GetBinContent(bin_id) ==
                        sum(layer.FindBin(n) == bin_id for n in expected), 'Layer raw hit bin')
        for name in meta['entries']:
            if name.startswith(('hit_xy_', 'corr_', 'delta_window_')):
                require(final.Get(name).GetEntries() == 2, name)
    rejected = [json.loads(line.split('MosaixRejectedTF ', 1)[1])
                for line in (out / 'eicrecon.log').read_text().splitlines()
                if 'MosaixRejectedTF ' in line]
    rejected.sort(key=lambda row: row['timeframe_id'])
    require([row['timeframe_id'] for row in rejected] == [1, 3], rejected)
    for row in rejected:
        hits = cases[row['timeframe_id']]
        require(row['reason'] == 'MaxRawHitsExceeded' and row['raw_hits'] == len(hits)
                and row['max_raw_hits_per_tf'] == 6 and row['processing_unix_ms'] > 0, row)
        require(row['raw_hits_by_layer'] == [sum(h[0] == i for h in hits) for i in range(6)], row)
        for i, windows in enumerate(row['observed_windows_by_layer']):
            require({w['relative_window_id'] for w in windows} == {h[4] for h in hits if h[0] == i}, row)
    print(f'TF selection with clustering={enabled}: 5 parents, 3 accepted, 2 rejected, 2 tracks')


def check_mask(build, root, provider, enabled):
    import ROOT
    from calibration.reconstruction.mosaix_snapshot import compare_snapshot

    folder = root / f'mask-{enabled}'
    folder.mkdir()
    (folder / 'geometry.xml').symlink_to(root / 'geometry.xml')
    mask = folder / 'mask.json'
    mask.write_text(json.dumps([dict(layer=0, tile=0, column=121, row=30)]))
    option = f'-PMosaixSplitting:MosaixHitReconstruction:pixel_mask_file={mask}'
    hot = [0, 0, 121, 30, 1]
    six = [[layer, 0, 120, 30, 1] for layer in range(6)]
    # The hot pixel would join two otherwise disconnected clusters. Removing
    # it must leave the original window and parent indices of both endpoints.
    bridge = [hot, six[0], hot, [0, 0, 122, 30, 1], six[0], [0, 0, 122, 30, 2]]
    out = folder / 'parent'
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixParentAudit']
    params = ['-PMosaixSplitting:reconstructOnly=1', f'-Pdd4hep:xml_files={root}/geometry.xml',
              '-Pacts:MaterialMap=', SWITCH + str(enabled), option, '-Pmosaix_audit:check_rec_hits=1',
              f'-Pmosaix_audit:output={out}/events.jsonl']
    env = {key: f"{build}:{os.getenv(key, '')}" for key in ('LD_LIBRARY_PATH', 'JANA_PLUGIN_PATH')}
    run_mxtf(build, out, 1, plugins, params, env, send=sender([dict(timeframe_id=0, hits=bridge)]))
    row = json.loads((out / 'events.jsonl').read_text())
    require([r[0] for r in row[4]] == [encode(*h[:4]) for h in bridge], row)
    result = row[-1]
    require(result['masked_indices'] == [0, 2] and result['rec_hits'] == (3 if enabled else 4), result)
    if enabled:
        require([cluster['members'] for cluster in result['clusters']] == [[1, 4], [3], [5]], result)

    hits = [hot, *six[:2], hot, *six[2:]]
    if enabled:
        hits.append(six[0])
    # The oversized TF would pass if masking were applied before selection.
    cases = [hits, hits + [hot], [hot, hot], [], hits]
    snapshots = folder / 'snapshots'
    frames = [dict(timeframe_id=i, hits=h) for i, h in enumerate(cases)]
    out = replay(build, provider, folder, 'mxtf', 4, True, send=sender(frames),
                 extra=[SWITCH + str(enabled), option,
                        f'-PMosaixTimeframeSelection:max_raw_hits_per_tf={len(hits)}',
                        '-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
                        f'-PMosaixMonitoring:snapshotDirectory={snapshots}'])
    parents = records(out, 'parents')
    require([p['hits'] for p in parents] == list(map(len, cases)), parents)
    require([p['children'] for p in parents] == [1, 0, 0, 0, 1], parents)
    for child in records(out, 'children'):
        for info in child['hits']:
            layer = info['layer']
            idx = [1, 2, 4, 5, 6, 7][layer]
            require(info['parentRawHitIndex'] == idx, info)
            if enabled:
                require(info['parentRawHitIndices'] == ([1, 8] if layer == 0 else [idx]), info)
        require(all(hit[0] != encode(*hot[:4]) for hit in child['rawHits']), child)
    tracks = records(out, 'tracks')
    require([r['tfID'] for r in tracks] == [0, 4] and all(len(r['resolvedTracks']) == 1 for r in tracks), tracks)
    meta = json.loads((snapshots / 'latest.json').read_text())
    with ROOT.TFile.Open(str(out / 'monitoring.root')) as final, ROOT.TFile.Open(str(snapshots / meta['file'])) as snap:
        for _ in compare_snapshot(final, snap, meta):
            pass
        quality = final.Get('timeframes')
        require([quality.GetBinContent(i) for i in (1, 5, 6)] == [5, 4, 1], 'Burst cut changed')
        candidates = meta['hot_channels']
        require(candidates == json.loads(str(final.Get('hot_channels').GetString())), candidates)
        require(candidates['accepted'] == 4 and candidates['channels'] == [
            dict(layer=0, tile=0, column=121, row=30, hits=6, frames=3, masked=True)], candidates)
        counts = final.Get('pixel_mask_counts')
        for x in range(1, 8):
            before = (18 if x == 1 else 8) + 2 * enabled if x <= 2 else 2
            removed = 6 if x <= 2 else 0
            require([counts.GetBinContent(x, y) for y in (1, 2, 3)] ==
                    [before, removed, before - removed], f'Pixel mask bin {x}')
        for name in meta['entries']:
            if name.startswith(('hit_xy_', 'corr_', 'delta_window_')):
                require(final.Get(name).GetEntries() == 2, name)
    print(f'Pixel mask clustering={enabled}: original indices, burst cut, maps, tracks and counts verified')


def check_monitoring_mask(build, root, provider, enabled):
    import time
    folder = root / f'display-{enabled}'
    folder.mkdir()
    (folder / 'geometry.xml').symlink_to(root / 'geometry.xml')
    snapshots = folder / 'snapshots'
    index = snapshots / 'latest.json'
    # Mask the second member, leaving the representative Pixel untouched.
    hits = [[0, 0, 120, 30, 1], [0, 0, 121, 30, 1], [1, 0, 120, 30, 1]]
    frames = [dict(timeframe_id=i, hits=hits) for i in range(6)]

    def checkpoint(count):
        meta = json.loads(index.read_text())
        state = meta['monitoring_mask']
        assert state['live'] and meta['hot_channels']['accepted'] == count
        if count == 6:
            expected = 0 if enabled else 4
            for key in ('hit_xy_l0', 'corr_x_ref0_l1', 'corr_y_adj0_l1'):
                require(meta['entries'][key] == expected, key)
            require(meta['entries']['hit_xy_l1'] == 4, 'Other layer changed')
            require(meta['entries']['delta_window_ref0_l1'] == 6 * (2 - enabled), 'Timing changed')
        pixels = [dict(layer=0, tile=0, column=121, row=30)] if count == 2 else []
        request = dict(session=state['session'], revision=state['revision'] + 1, pixels=pixels)
        tmp = snapshots / 'command.tmp'
        tmp.write_text(json.dumps(request))
        tmp.replace(snapshots / 'monitoring_pixel_mask.json')
        deadline = time.monotonic() + 20
        while True:
            new = json.loads(index.read_text())
            if new['monitoring_mask']['revision'] == request['revision']:
                break
            require(time.monotonic() < deadline, 'No display mask acknowledgement')
            time.sleep(.05)
        assert new['monitoring_mask']['pixels'] == pixels and new['monitoring_mask']['since_tf'] == count
        assert new['hot_channels'] == meta['hot_channels']
        assert all(v == 0 for k, v in new['entries'].items() if k.startswith(('hit_xy_', 'corr_')))
        assert all(v == meta['entries'][k] for k, v in new['entries'].items()
                   if not k.startswith(('hit_xy_', 'corr_')))

    def send(command, receiver):
        send_frames(command, receiver, frames, snapshots, checkpoint)

    replay(build, provider, folder, 'mxtf', 4, True, send=send,
           extra=[SWITCH + str(enabled), '-PMosaixMonitoring:trackEnabled=1',
                  '-PMosaixMonitoring:snapshotEnabled=1', '-PMosaixMonitoring:snapshotIntervalSeconds=0.2',
                  f'-PMosaixMonitoring:snapshotDirectory={snapshots}'])
    assert not json.loads(index.read_text())['monitoring_mask']['live']
    print(f'Monitoring mask clustering={enabled}: apply, cluster members, reset and clear verified')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('build', 'aligned-provider', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--measured', type=Path, help='Optional Step 3 measured frames.jsonl')
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    geometry = Geometry()
    geometry.write_xml(root / 'geometry.xml', acts_metadata=True)
    build, provider = args.build.resolve(), args.aligned_provider.resolve(strict=True)
    for enabled in (0, 1):
        check_pixels(build, root, geometry, enabled)
        pixel = [0, 0, 120, 30, 1]
        boundary = [([pixel] * 1000, [list(range(1000))]), ([pixel] * 1001, [])]
        check_parents(build, root, geometry, enabled, boundary, f'limit-{enabled}', 1, limit=1000)
        check_selection(build, root, provider, enabled)
        check_mask(build, root, provider, enabled)
        check_monitoring_mask(build, root, provider, enabled)
    for mode in ("time", "track"):
        check_time_clusters(build, root, provider, mode)
    if args.measured:
        frames, _ = inspect(args.measured.read_bytes())
        cases = [(f['hits'], flood_fill(f['hits'])) for f in frames]
        check_parents(build, root, geometry, 1, cases, 'measured', 4, frames)
    check_board(build, root, geometry)
    base, _ = check_tracking(build, root, provider, 1, 0)
    clustered = check_tracking(build, root, provider, 1, 1)
    require(clustered == check_tracking(build, root, provider, 4, 1), 'Worker-dependent reconstruction')
    for ref, actual in zip(base, clustered[0], strict=True):
        shifted = actual['alignmentVersion'] == 1
        for meta, rec in zip(actual['hits'], actual['recHits'], strict=True):
            layer = meta['layer']
            pos = list(geometry.pixel_global(layer, 0, 120, 30))
            if shifted and layer == 4:
                pos[1] += 0.005
            require(all(abs(x-y) < 1e-5 for x, y in zip(pos, rec['positionMM'], strict=True)), rec)
        for a, b in zip(ref['recHits'], actual['recHits'], strict=True):
            require(all(abs(x-y) < 1e-5 for x, y in zip(a['positionMM'], b['positionMM'], strict=True))
                    and a['timeNS'] == b['timeNS'] and a['timeErrorNS'] == b['timeErrorNS'], (a, b))
    print('Aligned centroids match central pixels. Clustered 1/4-worker results agree.')


if __name__ == '__main__':
    main()

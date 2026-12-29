"""Paired Run 93 tracking tests with fixed geometry and cross-TF background controls.

Both versions run in isolated directories with one worker, no PODIO writer
and no alignment updates. Only the comparison summary survives.
"""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from calibration.alignment.set_intervals import extract, read
from calibration.reconstruction import set_replay
from research_common import digest


def mix(source, output, first, count):
    """Use each layer once from each TF, but never two layers from the same TF."""
    if count < 6:
        raise ValueError('Mixing requires at least six TFs')
    offsets = []
    with source.open('rb') as rows:
        for i in range(count):
            offsets.append(rows.tell())
            row = json.loads(rows.readline())
            if (row['timeframe_id'] != first+i or row.get('active_layer_mask', 63) != 63
                    or any(h[0] not in range(6) for h in row['hits'])):
                raise ValueError('Invalid or incomplete six-layer stream')
        if rows.read(1):
            raise ValueError('Extra TF in set')
        with output.open('x') as out:
            for i in range(count):
                hits = []
                for layer in range(6):
                    rows.seek(offsets[(i + layer*count//6) % count])
                    hits.extend(h for h in json.loads(rows.readline())['hits'] if h[0] == layer)
                print(json.dumps(dict(timeframe_id=first+i, hits=hits), separators=(',', ':')), file=out)


def audit(path, *, residuals):
    """Compare exact sets of measured indices only within the identical child."""
    counts = Counter(events=0, events_with_tracks=0, seeds=0, resolved=0, all_six=0,
                     retry_seeds=0, retry_tracks=0, duplicate_tracks=0, with_outliers=0)
    squared = 0.
    samples = 0
    tracks, children = Counter(), {}
    with path.open() as source:
        for row in map(json.loads, source):
            key = row['tfID'], row['eventID']
            if key in children:
                raise ValueError('Duplicate child in tracking comparison')
            children[key] = row['measurements']
            diag = row['trackingDiagnostics']
            counts.update(events=1, events_with_tracks=int(bool(row['resolvedTracks'])),
                          seeds=diag['seedCount'], retry_seeds=diag.get('tileRetrySeeds', 0))
            for track in row['resolvedTracks']:
                hits = tuple(sorted(track['hitIndices']))
                if len(hits) != len(track['states']) or len(set(hits)) != len(hits):
                    raise ValueError('Inconsistent measurement indices')
                counts.update(resolved=1, all_six=int(len(hits)==6),
                              with_outliers=int(track['outliers']>0),
                              retry_tracks=int(track.get('tileRetry', False)),
                              duplicate_tracks=int(tracks[key, hits]>0))
                tracks[key, hits] += 1
                if residuals:
                    for state in track['states']:
                        u, v = state['residualMM']
                        squared += u*u + v*v
                        samples += 2
    if residuals:
        counts.update(residual_components=samples, residual_sum_sq_um2=squared*1e6)
    return counts, children, tracks


def metrics(counts):
    data = dict(counts)
    n = data.get('residual_components')
    if n:
        data['stable_residual_rms_um'] = math.sqrt(data['residual_sum_sq_um2']/n)
    data['tracks_per_1000_tf'] = 1000 * data['resolved']/data['timeframes']
    return data


def _check_children(path, counts):
    """Lock the comparison to the same ordered input clusters, not just a child count."""
    signatures = {}
    with path.open() as rows:
        for row in map(json.loads, rows):
            key = row['tfID'], row['eventID']
            if key in signatures or len(row['recHits']) != counts.get(key):
                raise ValueError('Inconsistent comparison child')
            data = [row['rawHits'], row['recHits'], [h['parentRecHitIndex'] for h in row['hits']]]
            signatures[key] = hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).digest()
    if signatures.keys() != counts.keys():
        raise ValueError('Incomplete comparison journals')
    return signatures


def paired(wire, temp, mask, row, settings, mixed):
    count = row['last_tf']-row['first_tf']+1
    cfg = dict(run_id=row['run_id'], run_number=row['run_number'], set_id=row['set_id'],
               first_tf=row['first_tf'], count=count, iteration=0, seed_mm=settings['seed_mm'],
               preferred_mm=settings['preferred_mm'], cut=settings['search_cut'])
    results = {}
    # Alternate order by set to reduce first-launch effects. Time includes
    # subprocess startup, XML preparation and journal checks for both modes.
    for enhanced in ([True, False] if row['set_id']%2 else [False, True]):
        with TemporaryDirectory(dir=temp) as work:
            start = monotonic()
            stats = set_replay.replay(work, wire, row['geometry'], mask, **cfg, tracking_variant=enhanced)
            elapsed = monotonic()-start
            counts, children, tracks = audit(Path(work)/'tracks.jsonl',
                                             residuals=not mixed and row['status']=='STABLE')
            if stats['events'] != len(children) or stats['resolved'] != counts['resolved']:
                raise ValueError('Tracking counters do not match')
            counts.update(timeframes=count, replay_seconds=elapsed, accepted=stats['tracks'])
            results[enhanced] = counts, _check_children(Path(work)/'children.jsonl', children), tracks
    old, keys, baseline = results[False]
    new, other, candidate = results[True]
    if keys != other:
        raise ValueError('Different children in paired tracking test')
    return dict(original=old, updated=new, changes=Counter(
        kept=sum((baseline & candidate).values()), missing=sum((baseline-candidate).values()),
        added=sum((candidate-baseline).values())))


def compare(source, output, target):
    """Run after the set workers finish, before the raw wire is compacted."""
    root = output/'set_alignment'
    progress, initial = read(root/'progress.json'), read(root/'initial.json')
    mask = root/'pixel_mask.json'
    if (progress['state'] != 'COMPLETED' or digest(mask) != initial['mask_sha256']
            or not progress['sets'] or target.exists()):
        raise ValueError('Expected completed sets, original mask and a new comparison path')
    totals = {name:{key:Counter() for key in ('original', 'updated', 'changes')}
              for name in ('measured', 'mixed')}
    report = dict(run_id=progress['run_id'], sets=[], mixed_omitted_tfs=0,
                  controls='Different TF per layer, shifted by floor(layer * set size / 6). '
                           'Accidental tracks per 1000 TF, not a truth-based fake rate.',
                  residual='Stable sets only, RMS per smoothed local measurement coordinate in microns.',
                  timing='One worker, replay wall seconds including preparation and checks without PODIO.')
    for entry in progress['sets']:
        i = entry['set_id']
        row = read(root/f'set-{i:06d}'/'calibration.json')
        if (row['geometry_hash'] != set_replay.geometry_hash(row['geometry'])
                or row['run_id'] != progress['run_id'] or row['mask_sha256'] != initial['mask_sha256']
                or any(row[k] != v for k,v in entry.items())):
            raise ValueError('Unverified calibration in tracking comparison')
        item = dict(set_id=i, calibration=row['calibration_id'], status=row['status'],
                    first_tf=row['first_tf'], last_tf=row['last_tf'], wire_sha256=row['wire_sha256'])
        with TemporaryDirectory(dir=output) as tmp:
            wire = Path(tmp)/'wire.jsonl'
            extract(source, row, wire)
            for name in totals:
                mixed = name=='mixed'
                data = wire
                count = row['last_tf']-row['first_tf']+1
                if mixed:
                    if count < 6:
                        report['mixed_omitted_tfs'] += count
                        continue
                    data = Path(tmp)/'mixed.jsonl'
                    mix(wire, data, row['first_tf'], count)
                pair = paired(data, tmp, mask, row, initial['settings'], mixed)
                for key, counts in pair.items():
                    totals[name][key].update(counts)
                item[name] = {k:metrics(v) if k!='changes' else dict(v) for k,v in pair.items()}
                print('Tracking comparison', i, name, 'resolved',
                      pair['original']['resolved'], '->', pair['updated']['resolved'], flush=True)
        report['sets'].append(item)
    for name, pair in totals.items():
        if pair['original']:
            report[name] = {k:metrics(v) if k!='changes' else dict(v) for k,v in pair.items()}
    with target.open('x') as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
    print('Tracking comparison:', target, flush=True)
    return report

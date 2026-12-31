"""Join a finished MOSAIX run and its versioned Pede jobs into a new PODIO file."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from calibration.alignment.mosaix import model, unit
from calibration.alignment.mosaix_approval import read
from geometry.mosaix import LAYERS, MIN_LAYERS, MAX_LAYERS
from research_common import digest


def require(condition, context):
    if not condition:
        raise ValueError(f'Inconsistent or unfinished MOSAIX alignment data: {context}')


def history(box):
    active = read(box/'active.json')
    require(active['eos'], box)
    versions = {}
    applied = {}
    rollbacks = {}
    for i in range(active['version'] + 1):
        v = read(box/f'v{i}.json')
        require(v['version'] == i and all(v[k] == active[k] for k in
                ('identity', 'run_id', 'run_number', 'pid')), f'geometry v{i}')
        if i:
            parent = versions[i-1]
            require(v['parent_version'] == i-1 and v['applied'] and
                    v['parent_snapshot_sha256'] == parent['snapshot_sha256'] and
                    v['first_sequence'] > parent['first_sequence'], f'parent of v{i}')
        if 'restore_version' in v:
            restored = versions[v['restore_version']]
            require(restored['snapshot_sha256'] == v['restore_snapshot_sha256'] and
                    restored['cumulative_mm'] == v['cumulative_mm'], 'rollback target')
            rollbacks[i-1] = {k: v[k] for k in ('parent_version', 'restore_version', 'version',
                                                 'restore_snapshot_sha256', 'rollback_sequence',
                                                 'rollback_unix_ns')}
        elif 'fit_id' in v:
            require(v['fit_id'] not in applied, 'repeated application')
            applied[v['fit_id']] = v
        versions[i] = v
    require(v['snapshot_sha256'] == active['snapshot_sha256'], 'active geometry')
    return versions, applied, rollbacks


def layers(result, output, layer_count=LAYERS):
    # Arrays are global XYZ. Fixed planes and unestimated axes remain null.
    require(MIN_LAYERS <= layer_count <= MAX_LAYERS, 'geometry layer count')
    rows = [dict(layer=i, translation_mm=[None]*3, translation_error_mm=[None]*3,
                 rotation_rad=[None]*3, rotation_error_rad=[None]*3,
                 cumulative_mm=output['cumulative_mm'][str(i)] if output else None)
            for i in range(layer_count)]
    if result['status'] in ('fitted', 'fitted_with_warnings'):
        labels = model(result.get('identity', {}))
        estimates = result['estimates']
        require(len(estimates) == len(labels) and {e['label'] for e in estimates} == labels.keys(),
                'fit labels')
        for e in estimates:
            layer, axis = labels[e['label']]
            require(layer < layer_count, 'fit outside geometry')
            require((layer, axis, unit(axis)) == (e['layer'], e['axis'], e['unit'])
                    and all(type(e[k]) in (int, float) and math.isfinite(e[k]) for k in ('value', 'error'))
                    and e['error'] > 0,
                    'fit estimate')
            j = 'XYZ'.index(axis[-1].upper())
            value, error = (('rotation_rad', 'rotation_error_rad') if e['unit'] == 'rad'
                            else ('translation_mm', 'translation_error_mm'))
            rows[layer][value][j] = e['value']
            rows[layer][error][j] = e['error']
    return rows


def batch_summary(path, m, jobs, versions, applied, rollbacks, layer_count=LAYERS):
    v, n = m['version'], m['batch_sequence']
    stem = f'v{v}-batch-{n}'
    count = len(m['events'])
    full = count == m['batch_size']
    suffix = 'complete' if full else 'incomplete'
    binary = path.with_name(stem + ('.mille.dat' if full else '.incomplete.mille.dat'))
    require(path.name == f'{stem}.{suffix}.json' and 0 < count <= m['batch_size'] and
            m['accepted_tracks'] == count and m['pede_eligible'] == full and
            m['parent_version'] == v and digest(binary) == m['binary_sha256'], path)
    if versions:
        require(all(versions[v][k] == m[k] for k in ('run_id', 'run_number', 'identity',
                                                      'snapshot_sha256')), path)
    result = dict(status='incomplete')
    target = applied.pop(m['fit_id'], None)
    if full:
        job = jobs/stem/'result.json'
        result = read(job)
        require(result['status'] in ('fitted', 'fitted_with_warnings', 'failed') and
                result['receipt_sha256'] == digest(path) and all(result[k] == m[k] for k in
                ('run_id', 'run_number', 'parent_version', 'batch_sequence', 'accepted_tracks',
                 'identity', 'fit_id', 'binary_sha256', 'snapshot_sha256')), job)
        if target:
            require(target['parent_version'] == v and target['result_sha256'] == digest(job)
                    and result['status'] != 'failed', job)
    else:
        require(not target and not (jobs/stem).exists(), stem)
    output = target or versions.get(v)
    out_version = target['version'] if target else v
    return dict(schema='mosaix-alignment-batch-v1', run_id=m['run_id'], run_number=m['run_number'],
                batch_id=m['fit_id'], batch_sequence=n, input_version=v,
                snapshot_sha256=m['snapshot_sha256'], binary_sha256=m['binary_sha256'],
                record_count=count, fit_tracks=count if full else 0, fit_status=result['status'],
                pede_status=result.get('pede_status'), message=result.get('error') or result.get('warning'),
                applied=bool(target), output_version=out_version, layers=layers(result, output, layer_count),
                rollback=rollbacks.get(out_version))


def collect(root, *, fit_only=False):
    directory = root/'mille'
    box = root/'mailbox'
    geometry = root/'geometry.json'
    layer_count = len(read(geometry)['layer_x_mm']) if geometry.exists() else LAYERS
    if fit_only:
        require(not box.exists(), 'fit-only run with mailbox')
        versions, applied, rollbacks = {}, {}, {}
        jobs = root/'jobs'
    else:
        versions, applied, rollbacks = history(box)
        jobs = box/'jobs'
    require(not list(directory.glob('*.partial*')), directory)
    batches, records, events = {}, {}, {}
    snapshots = {}
    counts = Counter()
    for path in directory.glob('v*.stats.json'):
        stats = read(path)
        v = stats['version']
        require(stats['eos'] and path.name == f'v{v}.stats.json', path)
        snapshots[v] = read(directory/f'v{v}.surfaces.json')['snapshot_sha256']
        counts[v] = stats['accepted_tracks']
    for path in sorted(directory.glob('v*-batch-*.json')):
        m = read(path)
        require(m['schema'] == 'mosaix-versioned-mille-batch-v1' and
                snapshots[m['version']] == m['snapshot_sha256'], path)
        counts[m['version']] -= m['accepted_tracks']
        batch = batch_summary(path, m, jobs, versions, applied, rollbacks, layer_count)
        bid = batch['batch_id']
        require(bid and bid not in batches, path)
        batches[bid] = batch
        for i, e in enumerate(m['events']):
            key = m['run_id'], e['run_number'], e['tf_id'], e['event_number'], e['podio_track_index']
            require(key not in records and e['run_number'] == m['run_number'] and
                    e['version'] == m['version'] and e['record'] == i, key)
            records[key] = (bid, e['track_index'], e['input_sequence'], i)
    require(not any(counts.values()), 'missing or extra batch records')
    require(not applied, 'missing applied batch')
    with (directory/'events.jsonl').open() as journal:
        for line in journal:
            event = json.loads(line)
            key = event['run_id'], event['run'], event['tf'], event['event']
            v = event['version']
            seq = event['sequence']
            require(key not in events and v in snapshots, key)
            if versions:
                state = versions[v]
                require(snapshots[v] == state['snapshot_sha256'] and
                        key[:2] == (state['run_id'], state['run_number']) and
                        state['first_sequence'] <= seq and
                        (v+1 not in versions or seq < versions[v+1]['first_sequence']), key)
            tracks = [dict(track_index=i, accepted=False, batch_id=None, record=None)
                      for i in range(event['resolved_tracks'])]
            for selected, t in enumerate(event['tracks']):
                index = t['podio_track_index']
                bid, original, sequence, record = records.pop((*key, index))
                b = batches[bid]
                require(0 <= index < len(tracks) and not tracks[index]['accepted'] and
                        original == selected == t['track'] and seq == sequence and
                        (v, t['batch_sequence'], t['batch_record']) ==
                        (b['input_version'], b['batch_sequence'], record), key)
                tracks[index].update(accepted=True, batch_id=bid, record=record)
            events[key] = v, seq, tracks
    require(not records, 'orphan Mille records')
    return events, batches


def event_key(frame):
    meta = json.loads(str(frame.get_parameter('MosaixPhysicsEvent')))
    key = str(frame.get_parameter('MosaixRunID')), meta['run'], meta['tfID'], meta['eventID']
    return key, meta['alignmentVersion'], meta['inputSequence']


def check_file(path, events, batches):
    from podio import root_io
    reader = root_io.Reader(str(path))
    pending = set(events)
    for frame in reader.get('events'):
        key, version, sequence = event_key(frame)
        pending.remove(key)
        tracks = json.loads(str(frame.get_parameter('MosaixAlignmentTracks')))
        require((version, sequence, tracks) == events[key] and
                frame.get('MosaixTracks').size() == len(tracks), key)
    require(not pending, 'missing PhysicsEvents')
    pending = set(batches)
    if batches:
        for frame in reader.get('alignmentBatches'):
            batch = json.loads(str(frame.get_parameter('MosaixAlignmentBatch')))
            bid = batch['batch_id']
            pending.remove(bid)
            require(batch == batches[bid], bid)
    require(not pending, 'missing alignment batches')


def merge(root, *, fit_only=False):
    import ROOT
    from podio import Frame, root_io

    ROOT.gSystem.Load('libedm4eic')
    output = root/'aligned.root'
    if output.exists():
        raise FileExistsError(output)
    events, batches = collect(root, fit_only=fit_only)
    reader = root_io.Reader(str(root/'reconstructed.root'))
    require(set(reader.categories) == {'events'}, 'unexpected source categories')
    with TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp)/output.name
        # PODIO 1.7's Python Writer finishes at interpreter exit. Use the
        # underlying C++ API so we can reopen and verify before publication.
        writer = ROOT.podio.ROOTWriter(str(path))
        try:
            for frame in reader.get('events'):
                key, version, sequence = event_key(frame)
                v, seq, tracks = events[key]
                require((version, sequence) == (v, seq) and
                        frame.get('MosaixTracks').size() == len(tracks), key)
                frame.put_parameter('MosaixAlignmentTracks', json.dumps(tracks))
                writer.writeFrame(frame._frame, 'events')
            for batch in batches.values():
                frame = Frame()
                frame.put_parameter('MosaixAlignmentBatch', json.dumps(batch, allow_nan=False))
                writer.writeFrame(frame._frame, 'alignmentBatches')
        finally:
            writer.finish()
        check_file(path, events, batches)
        os.link(path, output)
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--fit-only', action='store_true',
                        help='Standalone Pede jobs without a geometry publication mailbox')
    args = parser.parse_args()
    print(merge(args.run, fit_only=args.fit_only))

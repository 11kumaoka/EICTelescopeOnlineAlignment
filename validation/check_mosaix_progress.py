"""Read the merged ROOT and compare track membership with selection and sealed binaries."""
import argparse
import json
from pathlib import Path
import subprocess

from calibration.alignment.mosaix_progress import merge, event_key
from validation.check_mosaix_batches import check_files, worker
from validation.check_mosaix_mille import fixture, replay
from validation.check_mosaix_monitoring_tracking import records
from validation.check_mosaix_podio import verify


def check(root, small=False):
    from podio import root_io
    path = merge(root, fit_only=small)
    stats = verify(root, path.name)
    reader = root_io.Reader(str(path))
    _, receipts = check_files(root)
    pending = {}
    batches = []
    for frame in reader.get('alignmentBatches'):
        batch = json.loads(str(frame.get_parameter('MosaixAlignmentBatch')))
        batches.append(batch)
        v, n = batch['input_version'], batch['batch_sequence']
        m = receipts.pop((v, n))
        assert m['fit_id'] == batch['batch_id'] and m['snapshot_sha256'] == batch['snapshot_sha256']
        assert m['accepted_tracks'] == batch['record_count']
        if m['pede_eligible']:
            assert batch['fit_tracks'] == (3 if small else 1000)
            jobs = root/'jobs' if small else root/'mailbox/jobs'
            fit = json.loads((jobs/f'v{v}-batch-{n}/result.json').read_text())
            assert batch['fit_status'] == fit['status']
            for e in fit['estimates']:
                layer = batch['layers'][e['layer']]
                axis = 'XYZ'.index(e['axis'])
                assert layer['translation_mm'][axis] == e['value']
                assert layer['translation_error_mm'][axis] == e['error']
        else:
            assert batch['fit_status'] == 'incomplete' and batch['fit_tracks'] == 0
            assert not batch['applied']
        for row in batch['layers']:
            assert row['rotation_rad'] == row['rotation_error_rad'] == [None]*3
            assert row['translation_mm'][0] is row['translation_error_mm'][0] is None
        for i, e in enumerate(m['events']):
            key = m['run_id'], e['run_number'], e['tf_id'], e['event_number'], e['podio_track_index']
            assert key not in pending
            pending[key] = v, batch['batch_id'], i
    assert not receipts and len(pending) == stats['selected']
    audits = {(e['tfID'], e['eventID']): e for e in records(root, 'tracks')}
    multi = False
    for frame in reader.get('events'):
        key, version, _ = event_key(frame)
        audit = audits.pop(key[2:])
        tracks = json.loads(str(frame.get_parameter('MosaixAlignmentTracks')))
        multi |= len(tracks) > 1
        for i, (track, decision) in enumerate(zip(tracks, audit['alignmentDecisions'], strict=True)):
            assert track['track_index'] == i and track['accepted'] == (decision == 'accepted')
            if track['accepted']:
                assert pending.pop((*key, i)) == (version, track['batch_id'], track['record'])
            else:
                assert track['batch_id'] is track['record'] is None
    assert not pending and not audits
    if small:
        assert multi and any(b['fit_status'] == 'failed' for b in batches)
    else:
        assert stats['tracks'] > stats['selected'] and stats['v0'] and stats['v1']
        applied, = [b for b in batches if b['applied']]
        assert applied['input_version'] == 0 and applied['output_version'] == 1
        state = json.loads((root/'mailbox/v1.json').read_text())
        assert state['fit_id'] == applied['batch_id']
        assert [r['cumulative_mm'] for r in applied['layers']] == [state['cumulative_mm'][str(i)] for i in range(6)]
        if (root/'mailbox/v3.json').exists():
            assert any(b['rollback'] and b['rollback']['restore_version'] == 1 for b in batches)
        else:
            assert sorted(b['fit_tracks'] for b in batches) == [0, 0, 1000, 1000, 1000, 1000]
    print(root, [(b['input_version'], b['record_count'], b['fit_status']) for b in batches])


def multi_track(root):
    build = Path('build/step1').resolve()
    provider = Path('result/libalgorithms_tracking.so').resolve()
    fixture(root, 0, None)
    for threads in (1, 4):
        out = root/f'workers-{threads}'
        replay(root, build, provider, threads, 0, True, 2, podio=True,
               extra=['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=3'])
        subprocess.run(worker(out, build, 3)+['--once'], check=True)
        check(out, small=True)
        if threads == 1:
            # The last child crosses the seal boundary in serial replay.
            journal = (out/'mille/events.jsonl').read_text().splitlines()
            last = next(e for e in map(json.loads, journal) if e['tf'] == 4)
            assert [(t['podio_track_index'], t['batch_sequence'], t['batch_record'])
                    for t in last['tracks']] == [(0, 0, 2), (1, 1, 0)]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--multi', action='store_true')
    args = parser.parse_args()
    (multi_track if args.multi else check)(args.root.resolve())

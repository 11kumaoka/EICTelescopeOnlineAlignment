"""Stream frozen MOSAIX frames into versioned files alongside independent Pede workers."""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from calibration.alignment.mille import records
from research_common import digest, write_json
from validation.check_mosaix_closure import reconstruct
from validation.check_mosaix_mille import fixture, replay


def load(path):
    return json.loads(path.read_text())


def worker(folder, build, size, timeout=120):
    return [sys.executable, '-B', '-m', 'calibration.alignment.versioned_pede', '--mosaix',
            '--batches', str(folder/'mille'), '--jobs', str(folder/'jobs'), '--build', str(build),
            '--tracks', str(size), '--timeout', str(timeout)]


def run(args, folder, threads, size, timeout=120):
    folder.mkdir()
    count = 7200
    shutil.copyfile(args.step3/'combined/reconstruction.xml', folder/'reconstruction.xml')
    stream = args.step3/'input.jsonl'
    if size != 1000:
        count = 1000
        stream = folder/'input.jsonl'
        with (args.step3/'input.jsonl').open() as source, stream.open('x') as target:
            for _ in range(count):
                target.write(next(source))
            print('EOS', count, file=target)
    command = worker(folder, args.build, size, timeout)
    write_json(folder/'worker.json', command)
    with subprocess.Popen(command) as proc:
        try:
            reconstruct(args.build, args.provider, folder, stream, count, 15, workers=threads,
                        frames_per_second=args.frames_per_second,
                        extra=['-PMosaixMille:versioned=1', f'-PMosaixMille:acceptedTracksPerBatch={size}'])
            deadline = time.monotonic()+120
            for receipt in (folder/'mille').glob('*.complete.json'):
                result = folder/'jobs'/receipt.name.removesuffix('.complete.json')/'result.json'
                while not result.exists() or load(result)['status'] == 'running':
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('Worker failed to drain')
                    time.sleep(.1)
                print(folder.name, result.parent.name, load(result)['status'], flush=True)
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def check_files(folder):
    directory = folder/'mille'
    journal = {}
    for event in map(json.loads, (directory/'events.jsonl').read_text().splitlines()):
        for t in event['tracks']:
            key = event['run'], event['tf'], event['event'], t['track']
            assert key not in journal
            journal[key] = event['version'], t['batch_sequence'], t['batch_record']
    by_key, batches = {}, {}
    for path in sorted(directory.glob('v*-batch-*.json')):
        m = load(path)
        version, ordinal = m['version'], m['batch_sequence']
        batches[version, ordinal] = m
        blocks = list(records(Path(m['mille'])))
        assert len(blocks) == len(m['events']) == m['accepted_tracks']
        complete = len(blocks) == m['batch_size']
        assert complete == m['pede_eligible'] == path.name.endswith('.complete.json')
        for i, (e, block) in enumerate(zip(m['events'], blocks)):
            key = e['run_number'], e['tf_id'], e['event_number'], e['track_index']
            assert e['version'] == version and e['record'] == i
            assert journal.pop(key) == (version, ordinal, i)
            by_key[key] = block
    assert not journal and not list(directory.glob('*.partial*'))
    return by_key, batches


def check_replay(folder, failure=False):
    by_key, batches = check_files(folder)
    expected = set()
    decisions = Counter()
    for event in map(json.loads, (folder/'tracks.jsonl').read_text().splitlines()):
        decisions.update(event['alignmentDecisions'])
        for i in range(len(event['alignmentTracks'])):
            expected.add((42, event['tfID'], event['eventID'], i))
    stats = load(folder/'mille/v0.stats.json')
    assert expected == by_key.keys() and stats['eos']
    assert stats['resolved_tracks'] == sum(decisions.values())
    assert stats['accepted_tracks'] == decisions.pop('accepted') == len(by_key)
    assert Counter(stats['rejected']) == decisions
    assert len(batches) == stats['batch_sequence'] + bool(stats['batch_tracks'])
    assert len(list((folder/'jobs').iterdir())) == stats['batch_sequence']
    overlap = []
    for i in range(stats['batch_sequence']):
        result = load(folder/f'jobs/v0-batch-{i}/result.json')
        assert result['applied'] is False
        if failure:
            assert result['status'] == 'failed' and 'TimeoutExpired' in result['error']
        else:
            assert result['status'] in ('fitted', 'fitted_with_warnings')
            assert result['rank'] == len(result['estimates']) == 8
            assert result['binary_sha256'] == digest(batches[0, i]['mille'])
        if (0, i+1) in batches:
            # Require observed child liveness, excluding startup, profiling and exit polling.
            start = result['fit_finished_unix_ns'] if failure else result['pede_started_unix_ns']
            end = stats['updated_unix_ns'] if failure else result['pede_alive_unix_ns']
            targets = range(i+1, len(batches)) if failure else [i+1]
            subsequent = [e for j in targets for e in batches[0, j]['events']
                          if start < e['committed_unix_ns'] < end]
            overlap.append(dict(batch=i, start=start, end=end, count=len(subsequent),
                                first=subsequent[:1], last=subsequent[-1:]))
    assert any(item['count'] for item in overlap)
    (folder/'concurrency.json').write_text(json.dumps(overlap, indent=2))
    return by_key


def check_small(root, build):
    for threads in (1, 4):
        folder = root/'multi'/f'workers-{threads}'
        tracks, batches = check_files(folder)
        assert len(tracks) == 5 and set(batches) == {(0, 0), (1, 0), (1, 1)}
        for (version, _), m in batches.items():
            assert all((e['input_sequence'] >= 2) == bool(version) for e in m['events'])
        if threads == 1:
            assert {i for (_, i), m in batches.items() for e in m['events'] if e['tf_id'] == 4} == {0, 1}
        # Start only after EOS. Two competing workers, then restart with the same job root.
        cmd = worker(folder, build, 3)+['--once']
        with subprocess.Popen(cmd) as other:
            subprocess.run(cmd, check=True)
            assert other.wait(timeout=60) == 0
        job, = (folder/'jobs').iterdir()
        assert job.name == 'v1-batch-0'
        assert load(job/'result.json')['status'] == 'failed'  # Three tracks are insufficient for Pede.
        before = digest(job/'result.json')
        subprocess.run(cmd, check=True)
        assert digest(job/'result.json') == before
    check_replay(root/'failure', failure=True)


def check_full(root, step3):
    a = check_replay(root/'w1')
    b = check_replay(root/'w4')
    assert a == b
    original = step3/'combined/mille'
    blocks = list(records(original/'v0.bin'))
    reference = {(e['run'], e['tf'], e['event'], t['track']): blocks[t['record']]
                 for e in map(json.loads, (original/'events.jsonl').read_text().splitlines())
                 for t in e['tracks']}
    assert a == reference and len(a) >= 3000
    print('Matched all identities and equations:', len(a))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('build', 'provider', 'step3', 'output'):
        parser.add_argument('--'+name, required=True, type=lambda x: Path(x).resolve())
    parser.add_argument('--frames-per-second', type=int, default=0)
    parser.add_argument('--small', action='store_true')
    args = parser.parse_args()
    args.output.mkdir()
    if args.small:
        root = args.output/'multi'
        fixture(root, 0, None)
        for threads in (1, 4):
            replay(root, args.build, args.provider, threads, 0, True, 2,
                   extra=['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=3'])
        run(args, args.output/'failure', 1, 50, .001)
        check_small(args.output, args.build)
    else:
        for threads in (1, 4):
            run(args, args.output/f'w{threads}', threads, 1000)
        check_full(args.output, args.step3)


if __name__ == '__main__':
    main()

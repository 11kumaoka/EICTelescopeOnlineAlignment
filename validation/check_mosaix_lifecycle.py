"""Controlled TF boundaries for convergence and isolated detector-fault replay."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from calibration.alignment.mosaix_approval import read, publish
from calibration.alignment.mosaix_lifecycle import verify_pool
from calibration.alignment.mosaix_quality import WARNING
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest
from validation.mosaix_stream import transport, check_stream, receiver_capture
from validation.check_mosaix_batches import worker, check_files
from validation.check_mosaix_closure import frame


def prepare(root, mxtf=False, pool=None):
    inputs = root/'inputs'
    inputs.mkdir()
    if mxtf:
        from validation.check_mosaix_closure import CASES, reconstruction_config, reconstruction_geometry
        shutil.copyfile(root/'full/built/frames.jsonl', inputs/'training.jsonl')
        source = root/'geometry.json' if (root/'geometry.json').is_file() else None
        publish(inputs/'base.json', reconstruction_config(CASES['combined'], source))
        reconstruction_geometry(CASES['combined'], inputs/'startup.xml', source)
        if pool:
            samples = read(pool)
            verify_pool(inputs/'training.jsonl', samples)
            publish(inputs/'samples.json', samples)
            return
    else:
        for name in ('training.jsonl','startup.xml','base.json'):
            shutil.copyfile(Path('result/step5c/inputs')/name, inputs/name)
    samples = []
    roles = ['quality','post','quality','convergence','quality','convergence',
             'post','quality','convergence','post']
    for group in ('evaluation','second'):
        raw = root/group
        src = raw/'digi/digitization_qa.json'
        events = read(src)['events']
        argv = read(raw/'sim/command.json')['argv']
        seed = int(argv[argv.index('--random.seed')+1])
        beam = read(raw/'beam/beam_profile.json')['seed']
        for start in range(0, len(events), 2400):
            run = 50+len(samples)
            path = inputs/f'run{run}.jsonl'
            with path.open('x') as out:
                for i, event in enumerate(events[start:start+2400]):
                    row = frame(i, event['hits'])
                    row['run'] = run
                    print(json.dumps(row, separators=(',', ':')), file=out)
                assert i == 2399
                print('EOS', 2400, file=out)
            samples.append(dict(path=str(path), role=roles[len(samples)], run=run, beam_seed=beam,
                                geant4_seed=seed, first=start, stop=start+2400,
                                source_sha256=digest(src), sha256=digest(path)))
    assert len(samples) == len(roles)
    verify_pool(inputs/'training.jsonl', samples)
    publish(inputs/'samples.json', samples)
    if mxtf:
        return
    # Repeated probes are only used in the dedicated rollback fixture.
    events = read(Path('result/step3/large/digi/digitization_qa.json'))['events']
    with (inputs/'probes.jsonl').open('x') as out:
        for i, event in enumerate(events[:7200]):
            if 6000 <= i < 6400:
                event = events[i-3400]
            print(json.dumps(frame(i, event['hits']), separators=(',', ':')), file=out)
        print('EOS', 7200, file=out)


def exercise(args):
    root = args.output
    root.mkdir()
    box = root/'mailbox'
    inputs = getattr(args, 'five_inputs', None) or args.root/'inputs'
    fault = args.mode == 'rollback'
    stream = inputs/('probes.jsonl' if fault else 'training.jsonl')
    base = inputs/'base.json'
    mode = 'five_yz' if getattr(args, 'five_inputs', None) else 'yz'
    if args.rx_mrad:
        from calibration.alignment.mosaix import geometry
        from validation.check_mosaix_rotations import startup
        mode = 'yzrx'
        base = root/'base.json'
        publish(base, startup(mode, args.rx_mrad/1000))
        geometry(read(base)).write_xml(root/'reconstruction.xml', acts_metadata=True)
    else:
        shutil.copyfile(inputs/'startup.xml', root/'reconstruction.xml')
    if getattr(args, 'reference_control', False):
        mode = 'inner'
    config = Path('calibration/alignment/config').resolve()
    rules = read(config/'mosaix_quality.json')
    rules.update(allowed_warning=None if mode == "inner" else WARNING, lifecycle=read(config/'mosaix_lifecycle.json'),
                 samples=read(inputs/'samples.json'))
    if args.short_post:
        # Reserve a disjoint 700-primary subset in place of the last full sample.
        sample = rules['samples'].pop()
        short = root/'short.jsonl'
        short.write_bytes(b''.join(Path(sample['path']).read_bytes().splitlines(keepends=True)[:700])+b'EOS 700\n')
        rules['samples'].insert(0, dict(sample, path=str(short), sha256=digest(short), stop=sample['first']+700))
    publish(root/'policy.json', rules)
    params = ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
              f'-PMosaixSplitting:alignmentConfig={config}/mosaix_{mode}.json',
              f'-Ptelescope_zmq_source:alignment_mailbox={box}',
              f'-Ptelescope_zmq_source:run_id=simulation-{root.name}',
              f'-Ptelescope_zmq_source:progress_file={root}/progress.json',
              '-Ptelescope_zmq_source:progress_interval_events=50',
              f'-Ptelescope_zmq_source:mosaix_quality_policy={root}/policy.json',
              '-Ptelescope_zmq_source:mosaix_simulation=1',
              f'-Ptelescope_zmq_source:allow_simulation_warning={int(mode != "inner")}']

    if getattr(args, 'five_inputs', None):
        params.append('-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask=31')
    if args.stream_podio:
        params += receiver_capture(root, f'simulation-{root.name}')
        params += ['-PMosaixSplitting:MosaixHitReconstruction:enableClustering=1',
                   f'-PMosaixMonitoring:acquisitionLog={root}/builder/acquisition.jsonl',
                   '-Pmosaix_child_audit:check_seeds=1']

        params += [f'-Pstage:output={root}/done.txt', '-Pstage:fit=1']

    def live(proc, sender):
        cmd = worker(root, args.build, 1000)
        cmd[cmd.index('--jobs')+1] = str(box/'jobs')
        gate = [sys.executable, '-B', '-m', 'calibration.alignment.mosaix_lifecycle',
                '--mailbox', str(box), '--batches', str(root/'mille'), '--policy', str(root/'policy.json'),
                '--training', str(stream), '--base-config', str(base)]
        with subprocess.Popen(cmd) as fit, subprocess.Popen(gate) as quality, \
                transport(args, sender) as command, subprocess.Popen(command, stdin=subprocess.PIPE) as tx:
            publish(root/'workers.json', dict(pede=cmd, quality=gate, eicrecon_pid=proc.pid,
                                              quality_pid=quality.pid, fit_pid=fit.pid, sender_pid=tx.pid))
            data = None if args.stream_podio else stream.read_bytes().splitlines(keepends=True)
            index = 0
            peaks = dict(eic_kib=0, replayer_kib=0)

            def wait(condition):
                from validation.check_direct_mxcr import peak_kib
                deadline = time.monotonic()+240
                transient_reads = 0
                while True:
                    # A bind mount can briefly expose inconsistent bytes across
                    # a status-file replacement. Never accept a partial receipt.
                    try:
                        if condition():
                            return
                        transient_reads = 0
                    except json.JSONDecodeError:
                        transient_reads += 1
                        if transient_reads >= 5:
                            raise
                    if args.stream_podio:
                        peaks['eic_kib'] = max(peaks['eic_kib'], peak_kib(proc.pid))
                        peaks['replayer_kib'] = max(peaks['replayer_kib'], peak_kib(tx.pid))
                    if (time.monotonic() > deadline or any(p.poll() is not None for p in (proc, fit, quality, tx))):
                        raise RuntimeError(f'Timed out or worker exited at TF {index}')
                    time.sleep(.05)

            def send(stop):
                nonlocal index
                if args.stream_podio:
                    tx.stdin.write(f'{stop}\n'.encode())
                    index = stop
                while index < stop:
                    tx.stdin.write(data[index])
                    index += 1
                    if 1550 <= index <= 1700:
                        tx.stdin.flush()
                        time.sleep(.015)
                tx.stdin.flush()
                wait(lambda: (root/'progress.json').exists() and
                     read(root/'progress.json')['data_messages_emitted'] == stop)

            def state():
                return read(box/'lifecycle.json')['state'] if (box/'lifecycle.json').exists() else None

            try:
                send(1900)
                wait(lambda: state() == 'validating' or (box/'parent-0.json').exists())
                send(2100)
                wait(lambda: (box/'parent-0.json').exists())
                send(3100)
                wait(lambda: (box/'post-v1.json').exists())
                assert read(box/'post-v1.json')['confirmed']
                if fault:
                    (box/'test-displacement').touch()
                    send(5000)
                    wait(lambda: (box/'parent-2.json').exists())
                    send(5500)
                    wait(lambda: state() == 'rolled_back')
                    # Recovery can precede the first complete v2 batch.
                    publish(box/'parent-3.json', read(box/'parent-2.json'), exclusive=True)
                    send(5600)
                    assert (box/'rejection-0.json').exists() and read(box/'active.json')['version'] == 3
                else:
                    send(4200)
                    wait(lambda: state() in ('no_significant_improvement','insufficient_statistics','rejected'))
                    send(5800)
                    wait(lambda: state() in ('converged','insufficient_statistics','rejected') or
                         (state() == 'no_significant_improvement' and read(box/'lifecycle.json')['no_gain'] >= 2))
                publish(root/'boundary.json', dict(sequence=index, status=read(box/'lifecycle.json')))
                send(7200)
                if args.short_post:
                    assert any(read(p)['state'] == 'insufficient_statistics' for p in box.glob('state-*.json'))
                    wait(lambda: (root/'mille/v1-batch-2.complete.json').exists())
                    active = read(box/'active.json')
                    publish(box/'resume-v1.json', dict(version=1, snapshot_sha256=active['snapshot_sha256']))
                    wait(lambda: state() == 'collecting')
                    publish(root/'resumed.json', read(box/'lifecycle.json'))
                if args.stream_podio:
                    publish(root/'memory.json', peaks)
                tx.stdin.write(b'EOS\n' if args.stream_podio else data[7200])
                tx.stdin.close()
                if tx.wait(timeout=60) or proc.wait(timeout=120):
                    raise RuntimeError('Stream failed')
                for receipt in (root/'mille').glob('*.complete.json'):
                    fit_path = box/'jobs'/receipt.name.removesuffix('.complete.json')/'result.json'
                    deadline = time.monotonic()+120
                    while not fit_path.exists() or read(fit_path)['status'] == 'running':
                        if time.monotonic() > deadline or fit.poll() is not None:
                            raise RuntimeError('Pede drain failed')
                        time.sleep(.05)
            finally:
                for child in (fit, quality, tx):
                    if child.poll() is None:
                        child.terminate()

    reconstruct(args.build, Path('result/libalgorithms_tracking.so').resolve(), root, stream, 7200, 15,
                workers=args.workers, extra=params, live=live, stage_timer=args.stream_podio, monitor=args.monitor, mxtf=args.mxtf,
                source_plugin='MosaixRollbackTestSource' if fault else 'TelescopeStreaming')


def verify(root, fault):
    box = root/'mailbox'
    active = read(box/'active.json')
    state = read(box/'lifecycle.json')
    assert active['eos'] and active['pid'] == read(root/'workers.json')['eicrecon_pid']
    keys, _ = check_files(root)
    versions = [read(box/f'v{i}.json') for i in range(active['version']+1)]
    assert all(v['pid'] == active['pid'] for v in versions)
    if (root/'base.json').exists():
        from calibration.alignment.mosaix_holdout import restore
        from validation.check_mosaix_rotations import check_surfaces
        for snapshot in versions:
            config = read(root/'base.json')
            restore(config, snapshot)
            check_surfaces(root/'mille', snapshot['version'], config)
    assert versions[1]['automatic_approval'] and not versions[1]['manual_approval']
    assert read(box/'post-v1.json')['confirmed']
    for event in map(json.loads, (root/'mille/events.jsonl').read_text().splitlines()):
        assert event['version'] == max(v['version'] for v in versions if v['first_sequence'] <= event['tf'])
    boundary = read(root/'boundary.json')
    after = sum(k[1] >= boundary['sequence'] for k in keys)
    if (root/'resumed.json').exists():
        assert state['reason'] == 'Explicit resume' and state['skip_through'] == 2
        state = boundary['status']
    assert after and state['state'] == boundary['status']['state']
    proof = dict(records=len(keys), after=after, pid=active['pid'], state=state['state'],
                 boundaries=[s['first_sequence'] for s in versions])
    if fault:
        assert state['state'] == 'rolled_back' and active['version'] == 3 and active['restore_version'] == 1
        assert read(box/'post-v2.json')['degradation'] and not (box/'parent-3.json').exists()
        assert active['cumulative_mm'] == versions[1]['cumulative_mm']
        assert read(box/'rejection-0.json')['applied'] is False
        for result in (box/'jobs').glob('v2-batch-*/result.json'):
            assert read(result)['applied'] is False and not (result.parent/'quality').exists()
        surfaces = [read(root/f'mille/v{i}.surfaces.json') for i in (1,2,3)]
        for version, snapshot in enumerate(surfaces, 1):
            assert snapshot['snapshot_sha256'] == versions[version]['snapshot_sha256']
        a, b, c = [sorted(s['positions'], key=lambda t: t['volume']) for s in surfaces]
        assert len(a) == 72 and a == c
        assert sum(x['transform'] != y['transform'] for x, y in zip(a,b)) == 12
        events = [json.loads(line) for line in (root/'tracks.jsonl').read_text().splitlines()]
        def probes(start):
            return {(e['tfID']-start, e['eventID']): {k:v for k,v in e.items() if k != 'tfID'}
                    for e in events if start <= e['tfID'] < start+400}
        original = probes(2600)
        assert original and original == probes(6000)
        proof.update(surfaces=len(a), events=len(original), tracks=sum(len(e['resolvedTracks']) for e in original.values()))
    else:
        assert active['version'] == 1 and state['state'] == 'converged'
        assert not (box/'parent-1.json').exists()
    publish(root/'proof.json', proof)
    print(proof, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('result/step5c2'))
    parser.add_argument('--rx-mrad', type=float, default=0.)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--mode', choices=['prepare','convergence','rollback'], required=True)
    parser.add_argument('--workers', type=int, choices=(1,4), default=4)
    parser.add_argument('--short-post', action='store_true')
    parser.add_argument('--pool', type=Path, help='Reuse a frozen evaluation manifest for MXTF preparation')
    parser.add_argument('--mxtf', action='store_true', help='Use MXTF training input')
    parser.add_argument('--monitor', action='store_true', help='Compare ROOT statistics with the tracking audit')
    parser.add_argument('--hit-planes', type=Path, help='Trigger-free simulation directory for --stream-podio')
    parser.add_argument('--stream-podio', action='store_true',
                        help='Run active plane streams via TempTF and standard PODIO output')
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--five-inputs', type=Path, help='Projected references for the five-plane streaming trial')
    args = parser.parse_args()
    if args.five_inputs:
        if not args.stream_podio or args.rx_mrad:
            parser.error('--five-inputs requires streaming Y/Z alignment')
        args.five_inputs = args.five_inputs.resolve()
    if args.hit_planes and not args.stream_podio:
        parser.error('--hit-planes requires --stream-podio')
    if args.stream_podio and (not args.monitor or not args.mxtf or args.mode != 'convergence' or args.short_post):
        parser.error('--stream-podio requires --monitor --mxtf --mode convergence without --short-post')
    if args.short_post and args.mode != 'convergence':
        parser.error('--short-post requires convergence')
    if args.pool and not (args.mxtf and args.mode == 'prepare'):
        parser.error('--pool requires --mxtf --mode prepare')
    if args.mxtf and args.mode == 'rollback':
        parser.error('The isolated rollback probes require the original training format')
    args.root = args.root.resolve()
    if args.mode == 'prepare':
        prepare(args.root, args.mxtf, args.pool)
    else:
        args.build = Path('build/step1').resolve()
        args.output = args.output.resolve()
        if not args.verify_only:
            exercise(args)
        verify(args.output, args.mode == 'rollback')
        if args.monitor:
            from validation.check_mosaix_integration import verify_monitor
            verify_monitor(args.output)
        if args.stream_podio:
            check_stream(args)

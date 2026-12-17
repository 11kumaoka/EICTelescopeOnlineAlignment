"""Fixed 2 GeV simulation, with independent worker processes and a paced sender."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read, publish
from calibration.alignment.mosaix_quality import WARNING
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest, write_json
from validation.check_mosaix_batches import worker, check_files
from validation.check_mosaix_closure import frame


def prepare(root):
    root.mkdir()
    seeds = {}
    for name, raw, run, count in [('training','result/step3/large',42,7200),
                                  ('holdout','result/step4/holdout',43,2400),
                                  ('test','result/step5c/evaluation',44,3600)]:
        src = Path(raw)
        beam = read(src/'beam/beam_profile.json')['seed']
        argv = read(src/'sim/command.json')['argv']
        g4 = int(argv[argv.index('--random.seed')+1])
        source = src/'digi/digitization_qa.json'
        events = read(source)['events']
        assert len(events) >= count
        path = root/(name+'.jsonl')
        with path.open('x') as out:
            for i, event in enumerate(events[:count]):
                row = frame(i, event['hits'])
                row['run'] = run
                print(json.dumps(row, separators=(',', ':')), file=out)
            print('EOS', count, file=out)
        seeds[name] = dict(beam=beam, geant4=g4, run=run, count=count, input_sha256=digest(path),
                           digitization_sha256=digest(source))
    assert digest(root/'training.jsonl') == digest('result/step3/final/input.jsonl')
    for key in ('beam', 'geant4', 'digitization_sha256'):
        assert len({s[key] for s in seeds.values()}) == 3
    write_json(root/'samples.json', seeds)
    # Extract only the startup pose. No Pede result or truth offset enters the evaluator.
    config = read(Path('result/step4/pass1/v1/config.json'))
    config['updates'] = config['updates'][:1]
    write_json(root/'base.json', config)
    geometry(config).write_xml(root/'startup.xml', acts_metadata=True)
    assert digest(root/'startup.xml') == digest('result/step3/final/combined/reconstruction.xml')


def exercise(args):
    root = args.output
    root.mkdir()
    inputs = args.inputs
    box = root/'mailbox'
    batches = root/'mille'
    training = inputs/'training.jsonl'
    shutil.copyfile(inputs/'startup.xml', root/'reconstruction.xml')
    policy = read(Path('calibration/alignment/config/mosaix_quality.json'))
    if args.mode != 'default':
        policy['allowed_warning'] = WARNING
    if args.mode == 'limit':
        policy['max_increment_mm'] = .0001
    write_json(root/'policy.json', policy)
    params = ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
              f'-PMosaixSplitting:alignmentConfig={Path("calibration/alignment/config/mosaix_yz.json").resolve()}',
              f'-Ptelescope_zmq_source:alignment_mailbox={box}',
              f'-Ptelescope_zmq_source:run_id=simulation-{root.name}',
              f'-Ptelescope_zmq_source:progress_file={root}/progress.json',
              f'-Ptelescope_zmq_source:mosaix_quality_policy={root}/policy.json',
              '-Ptelescope_zmq_source:mosaix_simulation=1']
    if args.mode != 'default':
        params.append('-Ptelescope_zmq_source:allow_simulation_warning=1')

    def live(proc, sender):
        cmd = worker(root, args.build, 1000)
        cmd[cmd.index('--jobs')+1] = str(box/'jobs')
        gate = [sys.executable, '-B', '-m', 'calibration.alignment.mosaix_quality',
                '--mailbox', str(box), '--batches', str(batches), '--policy', str(root/'policy.json'),
                '--training', str(training), '--holdout', str(inputs/'holdout.jsonl'),
                '--base-config', str(inputs/'base.json'), '--provider', str(args.provider),
                '--build', str(root/'missing-plugins' if args.mode == 'failure' else args.build)]
        with subprocess.Popen(cmd) as fit, subprocess.Popen(gate) as quality, \
                subprocess.Popen(sender, stdin=subprocess.PIPE) as tx:
            publish(root/'workers.json', dict(pede=cmd, quality=gate, eicrecon_pid=proc.pid,
                                              quality_pid=quality.pid, fit_pid=fit.pid))
            try:
                with training.open('rb') as source:
                    for i, data in enumerate(source):
                        if fit.poll() is not None or quality.poll() is not None:
                            raise RuntimeError('Worker exited')
                        tx.stdin.write(data)
                        if i % 10 == 0:
                            tx.stdin.flush()
                            if 1600 <= i < 7100:
                                # Constant rate during validation, no wait for a decision.
                                time.sleep(.20 if args.mode == 'auto' else .035)
                tx.stdin.close()
                if tx.wait(timeout=60) or proc.wait(timeout=120):
                    raise RuntimeError('Streaming failed')
                deadline = time.monotonic()+240
                for receipt in batches.glob('*.complete.json'):
                    decision = box/'jobs'/receipt.name.removesuffix('.complete.json')/'quality/decision.json'
                    while not decision.exists() or read(decision)['status'] == 'checking':
                        if time.monotonic() >= deadline or quality.poll() is not None:
                            raise RuntimeError('Quality worker stalled')
                        time.sleep(.1)
            finally:
                for child in (fit, quality, tx):
                    if child.poll() is None:
                        child.terminate()

    reconstruct(args.build, args.provider, root, training, 7200, 15, workers=4, extra=params, live=live)
    verify(root, args.mode)


def verify(root, mode):
    box = root/'mailbox'
    state = read(box/'active.json')
    assert state['eos'] and state['pid'] == read(root/'workers.json')['eicrecon_pid']
    by_key, batches = check_files(root)
    decision = read(box/'jobs/v0-batch-0/quality/decision.json')
    end = decision['finished_unix_ns']
    after = sum(e['committed_unix_ns'] > end for m in batches.values() for e in m['events'])
    assert after > 0
    proof = dict(records=len(by_key), records_after_first_decision=after, version=state['version'])
    if mode == 'auto':
        assert state['version'] >= 1
        first = read(box/'v1.json')
        assert first['automatic_approval'] and first['holdout_validated'] and not first['manual_approval']
        assert first['quality_sha256'] == digest(box/'jobs/v0-batch-0/quality/decision.json')
        assert all(decision['checks'].values()) and decision['status'] == 'quality_approved'
        overlap = [e for m in batches.values() for e in m['events']
                   if decision['holdout_started_unix_ns'] < e['committed_unix_ns'] < decision['holdout_finished_unix_ns']]
        assert overlap
        proof.update(during_holdout=len(overlap), first=overlap[0], last=overlap[-1])
    else:
        assert state['version'] == 0 and not (box/'parent-0.json').exists()
        assert decision['status'] == 'rejected'
        if mode == 'failure':
            assert 'holdout_started_unix_ns' in decision and 'holdout_finished_unix_ns' not in decision
        else:
            assert decision['checks']['warning' if mode == 'default' else 'increment_limit'] is False
    print(proof, flush=True)
    publish(root/'evidence.json', proof)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', required=True, choices=['prepare','auto','default','limit','failure'])
    parser.add_argument('--inputs', type=Path, default=Path('result/step5c/inputs'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    args.inputs = args.inputs.resolve()
    if args.mode == 'prepare':
        prepare(args.inputs)
    else:
        args.build = Path('build/step1').resolve()
        args.provider = Path('result/libalgorithms_tracking.so').resolve()
        args.output = args.output.resolve()
        if args.verify_only:
            verify(args.output, args.mode)
        else:
            exercise(args)

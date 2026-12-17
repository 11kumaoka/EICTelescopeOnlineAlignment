"""Replay a real fit in an isolated mailbox and change its parent during reconstruction."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import time

from calibration.alignment.mosaix_approval import publish, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--inputs', type=Path, default=Path('result/step5c/inputs'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    box = args.output
    box.mkdir()
    source = args.run/'mailbox'
    job = box/'jobs/v0-batch-0'
    job.mkdir(parents=True)
    for name in ('result.json', 'mille.dat', 'millepede.res', 'millepede.end', 'millepede.log'):
        shutil.copyfile(source/'jobs'/job.name/name, job/name)
    publish(box/'active.json', read(source/'v0.json'))
    quality = job/'quality'
    with subprocess.Popen([sys.executable, '-B', '-m', 'calibration.alignment.mosaix_quality',
                           '--once', '--mailbox', box, '--batches', args.run/'mille',
                           '--policy', args.run/'policy.json', '--training', args.inputs/'training.jsonl',
                           '--holdout', args.inputs/'holdout.jsonl', '--base-config', args.inputs/'base.json']) as proc:
        while not (quality/'before/ready.json').exists():
            assert proc.poll() is None
            time.sleep(.02)
        publish(box/'active.json', read(source/'v1.json'))
        changed = time.time_ns()
        assert proc.wait() == 0
    decision = read(quality/'decision.json')
    assert decision['holdout_started_unix_ns'] < changed < decision['holdout_finished_unix_ns']
    assert decision['status'] == 'stale' and not (box/'parent-0.json').exists()
    assert [k for k, ok in decision['checks'].items() if not ok] == ['snapshot_before_publication']
    publish(box/'transition.json', dict(changed_unix_ns=changed, status=decision['status']))


if __name__ == '__main__':
    main()

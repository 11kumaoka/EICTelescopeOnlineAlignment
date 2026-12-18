"""Post-run controls only. Never write to the mailbox or refit any globals."""
import argparse
import csv
from pathlib import Path

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_holdout import disjoint, evaluate
from calibration.alignment.mosaix_quality import physics_checks
from research_common import write_json


def residual_table(box, output):
    job = box/'jobs/v0-batch-0/quality/decision.json'
    samples = {'holdout': read(job)['holdout']}
    for name in ('independent', 'reversed'):
        samples[name] = read(output/name/'metrics.json')['metrics']
    with (output/'residuals.csv').open('x', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['sample', 'geometry', 'tracks', 'n_tracks', 'layer', 'axis',
                         'mean_um', 'sigma_um', 'rms_um'])
        for name, metrics in samples.items():
            for pose in ('before', 'after'):
                for group in ('all', 'common'):
                    stats = metrics[pose][group]
                    for layer in range(6):
                        for j, axis in enumerate('YZ'):
                            writer.writerow([name, pose, group, stats['n'], layer, axis] +
                                            [stats[k+'_yz_um'][layer][j] for k in ('mean', 'sigma', 'rms')])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--inputs', type=Path, default=Path('result/step5c/inputs'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir()
    args.inputs = args.inputs.resolve()
    args.base_config = args.inputs/'base.json'
    args.build = Path('build/step1').resolve()
    args.provider = Path('result/libalgorithms_tracking.so').resolve()
    rules = read(args.run/'policy.json')
    box = args.run/'mailbox'
    source = read(box/'v0.json')
    active = read(box/'active.json')
    assert active['eos'] and active['version'] == 1 and active['automatic_approval']
    # The third sample is never supplied to the quality worker.
    disjoint(args.inputs/'holdout.jsonl', args.inputs/'test.jsonl')
    for name, sample, scale in [('independent','test',1.), ('reversed','holdout',-1.)]:
        folder = args.output/name
        folder.mkdir()
        clean, inputs = disjoint(args.inputs/'training.jsonl', args.inputs/(sample+'.jsonl'))
        trial = dict(estimates=[dict(e, value=scale*e['value']) for e in active['estimates']])
        metrics = evaluate(folder, args, source, trial, args.inputs/(sample+'.jsonl'), clean, inputs['particles'])
        checks = physics_checks(metrics, rules)
        write_json(folder/'metrics.json', dict(inputs=inputs, scale=scale, metrics=metrics, checks=checks))
        print(name, checks, metrics['paired'], flush=True)
        if name == 'reversed':
            assert not checks['bias_gain'] and not checks['chi2_gain'] and not checks['all_tracks']
    residual_table(box, args.output)


if __name__ == '__main__':
    main()

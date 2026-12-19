"""Simulation quality worker with one-use validation samples and snapshot recovery."""
import argparse
from collections import defaultdict
import fcntl
import math
from pathlib import Path
import time

from calibration.alignment.mosaix_approval import publish, read, Stale, build_candidate
from calibration.alignment.mosaix_holdout import disjoint, evaluate, frames, input_mask
from calibration.alignment.mosaix_quality import assess, physics_checks, policy
from research_common import digest


class Exhausted(RuntimeError):
    pass


def validate_policy(rules):
    limits = rules['lifecycle']
    for key in ('consecutive', 'min_pairs'):
        if type(limits[key]) is not int or limits[key] < 2:
            raise ValueError(key)
    for key in ('max_error_rad', 'max_correction_bound_rad'):
        if key not in limits and not rules.get('max_increment_rad'):
            continue
        if type(limits[key]) not in (float, int) or not math.isfinite(limits[key]) or limits[key] <= 0:
            raise ValueError(key)
    for key in ('max_error_mm', 'max_correction_bound_mm', 'max_bias_um', 'max_chi2_ndf',
                'max_bias_se_um', 'max_chi_se', 'max_post_chi_se', 'max_remaining_bias_gain_um',
                'max_remaining_chi_gain', 'degradation_z', 'min_bias_loss_um', 'min_chi_loss'):
        v = limits[key]
        if type(v) not in (float, int) or not math.isfinite(v) or v <= 0:
            raise ValueError(key)


def sufficient(m, rules, *, post=False):
    p, limits = m['paired'], rules['lifecycle']
    return (m['before']['common']['n'] >= max(limits['min_pairs'], rules['min_common'])
            and p['bias_se_um'] <= limits['max_bias_se_um'] and p['chi_se'] <= limits['max_post_chi_se' if post else 'max_chi_se'])


def within_target(metrics, limits):
    return all(metrics[g]['mean_rms_um'] <= limits['max_bias_um'] and
               metrics[g]['chi2_ndf'] <= limits['max_chi2_ndf'] for g in ('all', 'common'))


def convergence(metrics, estimates, rules):
    limits, z = rules['lifecycle'], rules['noninferiority_z']
    if not sufficient(metrics, rules) or any(
            e['error'] > limits['max_error_'+e.get('unit', 'mm')] for e in estimates):
        return 'insufficient_statistics'
    p = metrics['paired']
    checks = physics_checks(metrics, rules)
    # The current pose must already be good. Bound the remaining plausible
    # improvement on independent pairs even if a null test fails to reject.
    if (not checks['bias_gain'] and not checks['chi2_gain']
            and within_target(metrics['before'], limits)
            and all(abs(e['value'])+z*e['error'] <= limits['max_correction_bound_'+e.get('unit', 'mm')]
                    for e in estimates)
            and p['bias_gain_um']+z*p['bias_se_um'] <= limits['max_remaining_bias_gain_um']
            and p['chi_gain']+z*p['chi_se'] <= limits['max_remaining_chi_gain']):
        return 'precise_plateau'
    return 'no_significant_improvement'


def degradation(m, rules):
    if not sufficient(m, rules, post=True):
        return []
    p, limits = m['paired'], rules['lifecycle']
    z = limits['degradation_z']
    a, b = m['before']['all'], m['after']['all']
    losses = dict(
        bias=(p['bias_gain_um']+z*p['bias_se_um'] < -limits['min_bias_loss_um']
              and b['mean_rms_um'] > a['mean_rms_um']),
        chi2=(p['chi_gain']+z*p['chi_se'] < -limits['min_chi_loss']
              and b['chi2_ndf'] > a['chi2_ndf']),
        acceptance=p['acceptance_change']+z*p['acceptance_se'] < -rules['max_acceptance_loss'],
        outliers=(p['outliers_per_resolved_change']-z*p['outliers_per_resolved_se']
                  > rules['max_outlier_rate_increase']))
    return [key for key, bad in losses.items() if bad]


def verify_pool(training, pool):
    mask = input_mask(training)
    # Detect shared active-layer tracks even in renumbered multi-hit events.
    seen, pixels = set(), defaultdict(set)
    for sample in [dict(path=training, sha256=digest(training))]+pool:
        path = Path(sample['path'])
        if digest(path) != sample['sha256']:
            raise ValueError('Changed sample')
        runs, additions = set(), defaultdict(set)
        for run, tf, layers in frames(path, mask):
            runs.add(run)
            if all(layers):
                matches = []
                for layer, hits in enumerate(layers):
                    matches.append(set().union(*(pixels.get((layer, hit), ()) for hit in hits)))
                    for hit in hits:
                        additions[layer, hit].add((run, tf))
                if set.intersection(*matches):
                    raise ValueError('Shared six-layer combination across samples')
        if not additions or len(runs) != 1 or seen & runs or ('run' in sample and runs != {sample['run']}):
            raise ValueError('Invalid or repeated sample run')
        seen.update(runs)
        for key, ids in additions.items():
            pixels[key].update(ids)


class Worker:
    def __init__(self, args):
        self.args, self.box = args, args.mailbox
        self.path = self.box/'lifecycle.json'
        args.managed_policy = digest(args.policy)
        self.rules = policy(args.policy)
        validate_policy(self.rules)
        if digest(args.policy) != args.managed_policy:
            raise ValueError("Policy changed during initialization")
        self.pool = self.rules['samples']
        self.training = digest(args.training)
        verify_pool(args.training, self.pool)
        self.state = read(self.path) if self.path.exists() else dict(version=-1, last_good_version=None)

    def log(self, state, reason, **fields):
        self.state.update(state=state, reason=reason, updated_unix_ns=time.time_ns(), **fields)
        publish(self.path, self.state)
        publish(self.box/f"state-{self.state['updated_unix_ns']}.json", self.state, exclusive=True)

    def reserve(self, role, folder):
        for sample in self.pool:
            if sample['role'] != role:
                continue
            claim = self.box/('used-'+sample['sha256']+'.json')
            try:
                publish(claim, dict(sample=sample, purpose=folder.name, time_ns=time.time_ns()), exclusive=True)
            except FileExistsError:
                continue
            if digest(sample['path']) != sample['sha256']:
                raise ValueError('Reserved sample changed')
            return sample
        raise Exhausted('No unused '+role+' sample')

    def check_parent(self, active):
        if read(self.box/'active.json') != active or active.get('eos'):
            raise Stale('Snapshot changed or EOS')
        if (digest(self.args.policy) != self.args.managed_policy or
                active.get('quality_policy_sha256') != self.args.managed_policy or
                digest(self.args.training) != self.training or
                read(self.args.batches.parent/'replay.json')['sha256'] != self.training):
            raise ValueError('Changed policy or training stream')

    def compare(self, role, folder, active, base, candidate=None):
        self.check_parent(active)
        sample = self.reserve(role, folder)
        folder.mkdir()
        path = Path(sample['path'])
        clean, ids = disjoint(self.args.training, path)
        if ids['training_run'] != active['run_number'] or ids['holdout_sha256'] != sample['sha256']:
            raise ValueError('Stream identity mismatch')
        self.log('validating', role, sample=sample)
        metrics = evaluate(folder, self.args, base, candidate, path, clean, ids['particles'],
                           target=active if role == 'post' else None)
        self.check_parent(active)
        if digest(path) != sample['sha256']:
            raise ValueError('Changed evaluation stream')
        report = dict(metrics=metrics, sample=sample, inputs=ids, version=active['version'],
                      snapshot_sha256=active['snapshot_sha256'], sufficient=sufficient(metrics, self.rules, post=role == 'post'))
        publish(folder/'metrics.json', report)
        return report

    def post(self, active):
        v = active['version']
        report_path = self.box/f'post-v{v}.json'
        if report_path.exists():
            report = read(report_path)
        else:
            parent = active['parent_version']
            base = read(self.box/f'v{parent}.json')
            if base['snapshot_sha256'] != active['parent_snapshot_sha256']:
                raise Stale('Wrong comparison parent')
            prior = self.box/f'post-v{parent}.json'
            if parent:
                good = read(prior)
                if not good['confirmed'] or good['snapshot_sha256'] != base['snapshot_sha256']:
                    raise Stale('Unconfirmed parent')
            folder = self.box/f'post-v{v}-{time.time_ns()}'
            report = self.compare('post', folder, active, base)
            m = report['metrics']
            losses = degradation(m, self.rules)
            confirmed = report['sufficient'] and all(physics_checks(m, self.rules).values())
            report.update(degradation=losses, confirmed=confirmed, parent_version=parent,
                          state='improving' if confirmed else 'insufficient_statistics',
                          last_good_version=v if confirmed else self.state['last_good_version'])
            if losses:
                report['state'] = 'degraded'
                # Bootstrap v0 only if the paired baseline itself meets the absolute targets.
                if parent or within_target(m['before'], self.rules['lifecycle']):
                    request = {key: active[key] for key in ('run_id','run_number','identity','snapshot_sha256')}
                    request.update(schema='mosaix-rollback-v1', parent_version=v, restore_version=parent,
                                   restore_snapshot_sha256=base['snapshot_sha256'], applied=False,
                                   policy_sha256=self.args.managed_policy, reason=losses)
                    report.update(rollback=request, last_good_version=parent,
                                  prior_sha256=digest(prior) if parent else None)
            publish(folder/'assessment.json', report)
            if not losses and not confirmed:
                self.log('insufficient_statistics', 'Post-update improvement unconfirmed', post=str(folder))
                return
            publish(report_path, report, exclusive=True)
        if 'rollback' in report:
            self.log('degraded', 'Significant paired deterioration', rollback=report['rollback'],
                     post=str(report_path), last_good_version=report['last_good_version'])
            self.check_parent(active)
            publish(self.box/f'parent-{v}.json', dict(report['rollback'], post_sha256=digest(report_path)),
                    exclusive=True)
        elif report['confirmed']:
            self.log('improving', 'Independent post-update check passed', last_good_version=v,
                     post=str(report_path))
        else:
            self.log('degraded', 'No verified restore point', post=str(report_path))

    def judge(self, active, job):
        self.check_parent(active)
        sample = self.reserve('quality', job)
        self.args.holdout, self.args.reserved_hash = Path(sample['path']), sample['sha256']
        self.log('validating', 'Candidate quality', sample=sample, job=job.name)
        assess(self.args, job)
        d = read(job/'quality/decision.json')
        if d['status'] == 'quality_approved':
            self.log('improving', 'Awaiting TF admission', consecutive=0, no_gain=0)
            return
        self.check_parent(active)
        if 'holdout' not in d or not d['checks'].get('snapshot_before_publication') or not d['checks'].get('inputs_unchanged'):
            state = 'insufficient_statistics' if d['checks'].get('track_count') is False else 'rejected'
            self.log(state, d['reason'], consecutive=0, no_gain=0)
            return
        if not sufficient(d['holdout'], self.rules):
            self.log('insufficient_statistics', 'Too few pairs or imprecise gains', consecutive=0, no_gain=0)
            return
        if d['checks']['bias_gain'] or d['checks']['chi2_gain']:
            self.log('rejected', d['reason'], consecutive=0, no_gain=0)
            return
        self.state['no_gain'] += 1
        tentative = convergence(d['holdout'], d['estimates'], self.rules)
        if tentative != 'precise_plateau':
            self.log(tentative, 'Quality evidence cannot establish a precise plateau', consecutive=0)
            return
        candidate = build_candidate(self.box, self.args.batches, active['version'], d['batch_sequence'])
        report = self.compare('convergence', job/'confirmation', active, active, candidate)
        outcome = convergence(report['metrics'], d['estimates'], self.rules)
        count = self.state['consecutive']+1 if outcome == 'precise_plateau' else 0
        if count >= self.rules['lifecycle']['consecutive']:
            self.log('converged', 'Consecutive independently confirmed precise plateaus', consecutive=count)
        else:
            self.log('no_significant_improvement' if count else outcome, outcome, consecutive=count)

    def tick(self, active):
        v = active['version']
        if self.state['version'] != v:
            self.check_parent(active)
            good = self.state['last_good_version']
            self.state = dict(version=v, snapshot_sha256=active['snapshot_sha256'], last_good_version=good,
                              no_gain=0, consecutive=0, skip_through=-1, run_id=active['run_id'])
            if active.get('schema') == 'mosaix-rollback-v1':
                # A restored version inherits the exact verified payload. Bind the
                # new version hash so later updates can use it as a restore point.
                original = read(self.box/f"v{active['restore_version']}.json")
                evidence = self.box/f"post-v{active['parent_version']}.json"
                if (digest(evidence) != active['post_sha256'] or
                        original['snapshot_sha256'] != active['restore_snapshot_sha256'] or
                        original['cumulative_mm'] != active['cumulative_mm'] or
                        original.get('rotation_history_rad', []) != active.get('rotation_history_rad', [])):
                    raise ValueError('Invalid restored snapshot evidence')
                publish(self.box/f'post-v{v}.json', dict(version=v, confirmed=True, state='rolled_back',
                        snapshot_sha256=active['snapshot_sha256'], restore_version=active['restore_version'],
                        post_sha256=active['post_sha256'], last_good_version=v))
                self.log('rolled_back', active['reason'], last_good_version=v, restore_version=active['restore_version'],
                         previous_version=active['parent_version'], rollback_unix_ns=active['rollback_unix_ns'],
                         rollback_sequence=active['rollback_sequence'])
            else:
                self.log('collecting', 'New snapshot')
        if (self.box/f'parent-{v}.json').exists():
            return
        if self.state['state'] in ('converged', 'rolled_back'):
            resume = self.box/f'resume-v{v}.json'
            if not resume.exists() or read(resume) != dict(version=v, snapshot_sha256=active['snapshot_sha256']):
                return
            # Do not reconsider fits accumulated during the pause.
            sealed = self.args.batches.glob(f'v{v}-batch-*.complete.json')
            skip = max((read(f)['batch_sequence'] for f in sealed), default=-1)
            resume.rename(self.box/f'resumed-{time.time_ns()}.json')
            self.log('collecting', 'Explicit resume', consecutive=0, no_gain=0, skip_through=skip)
        if v and self.state['last_good_version'] != v:
            if self.state['state'] != 'degraded':
                self.post(active)
            return
        jobs = sorted((self.box/'jobs').glob(f'v{v}-batch-*/result.json'),
                      key=lambda path: int(path.parent.name.split('-')[-1]))
        for path in jobs:
            job = path.parent
            if (job/'quality').exists() or int(job.name.split('-')[-1]) <= self.state['skip_through']:
                continue
            if read(path)['status'] == 'running':
                if self.state['state'] != 'fitting':
                    self.log('fitting', job.name)
                return
            self.judge(active, job)
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in [('build','build/step1'), ('provider','result/libalgorithms_tracking.so'),
                          ('mailbox',None), ('batches',None), ('training',None), ('policy',None), ('base-config',None)]:
        parser.add_argument('--'+name, type=lambda p: Path(p).resolve(), default=default, required=not default)
    args = parser.parse_args()
    with (args.mailbox/'lifecycle.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker = Worker(args)
        path = args.mailbox/'active.json'
        while True:
            if path.exists():
                active = read(path)
                if active.get('eos'):
                    return
                try:
                    worker.tick(active)
                except Stale as exc:
                    worker.log('stale', str(exc), consecutive=0)
                except Exception as exc:
                    state = 'insufficient_statistics' if isinstance(exc, Exhausted) else 'failed'
                    reason = f'{type(exc).__name__}: {exc}'
                    if worker.state.get('reason') != reason:
                        worker.log(state, reason, consecutive=0)
                    time.sleep(1)
            time.sleep(.1)


if __name__ == '__main__':
    main()

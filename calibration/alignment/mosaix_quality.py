"""Independent MOSAIX simulation quality worker. Only a passing paired replay can publish."""
import argparse
import math
from pathlib import Path
import time

import numpy as np

from calibration.alignment.mosaix import model, unit
from calibration.alignment.mosaix_approval import build_candidate, publish, read, Stale
from calibration.alignment.mosaix_holdout import disjoint, evaluate
from calibration.alignment.versioned_pede import independent_solution, pede_errors
from research_common import digest

WARNING = 'Ended with warnings (bad measurements)'


def policy(path):
    rules = read(path)
    # Legacy translation-only policies give no permission for angular steps.
    rules.setdefault('max_increment_rad', 0.)
    if rules['schema'] != 'mosaix-quality-v1' or rules['allowed_warning'] not in (None, WARNING):
        raise ValueError('Unsupported policy or warning')
    for key in ('min_tracks', 'min_common'):
        if type(rules[key]) is not int or rules[key] < 2:
            raise ValueError(key)
    for key in ('max_increment_mm', 'max_increment_rad', 'min_bias_gain_um', 'min_significance', 'noninferiority_z',
                'max_acceptance_loss', 'max_outlier_rate_increase', 'max_residual_rms_increase_um',
                'max_reversal_fraction'):
        if type(rules[key]) not in (float, int) or not math.isfinite(rules[key]) or rules[key] < 0:
            raise ValueError(key)
    return rules


def physics_checks(metrics, rules):
    p = metrics['paired']
    a, b = (metrics[k]['all'] for k in ('before', 'after'))
    z = rules['noninferiority_z']
    return dict(
        common_count=metrics['before']['common']['n'] >= rules['min_common'],
        bias_gain=p['bias_gain_um'] > max(rules['min_bias_gain_um'], rules['min_significance']*p['bias_se_um']),
        chi2_gain=p['chi_gain'] > rules['min_significance']*p['chi_se'],
        all_tracks=(b['mean_rms_um'] < a['mean_rms_um'] and b['chi2_ndf'] < a['chi2_ndf']
                    and b['residual_rms_um']-a['residual_rms_um'] <= rules['max_residual_rms_increase_um']),
        acceptance=p['acceptance_change']-z*p['acceptance_se'] >= -rules['max_acceptance_loss'],
        outliers=(p['outliers_per_resolved_change']+z*p['outliers_per_resolved_se']
                  <= rules['max_outlier_rate_increase']),
        reversal=p['projection'] >= -rules['max_reversal_fraction'])


def fit_checks(fit, rules):
    estimates = fit.get('estimates', [])
    identity = fit.get('identity', {})
    mapping = model(identity)
    code = fit.get('pede_status')
    return dict(
        pede_exit=fit.get('exit_code') == 0 and code in ('0', '1') and
                  fit.get('status') == ('fitted' if code == '0' else 'fitted_with_warnings'),
        warning=(code == '0' or (code == '1' and rules['allowed_warning'] == WARNING
                                  and fit.get('warning') == WARNING)),
        labels=[e['label'] for e in estimates] == list(mapping),
        rank=fit.get('rank') == len(mapping),
        automatic_mode=identity.get('mode', 'yz') in ('yz', 'yzrx'),
        finite=bool(estimates) and all(math.isfinite(e['value']) and math.isfinite(e['error'])
                                       and e['error'] > 0 for e in estimates),
        track_count=fit.get('accepted_tracks', 0) >= rules['min_tracks'],
        increment_limit=bool(estimates) and all(
            abs(e['value']) <= rules['max_increment_'+unit(axis)]
            for e, (_, axis) in zip(estimates, mapping.values())))


def require(checks):
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        raise ValueError('Failed checks: '+', '.join(failed))


def assess(args, job):
    # Directory creation claims this fit once. Never replace a published decision.
    folder = job/'quality'
    try:
        folder.mkdir()
    except FileExistsError:
        return
    started = time.monotonic()
    checks = {}
    record = dict(status='checking', started_unix_ns=time.time_ns(), checks=checks,
                  automatic_approval=False, manual_approval=False, applied=False)
    path = folder/'decision.json'
    publish(path, record)

    def finish():
        record.update(finished_unix_ns=time.time_ns(), seconds=time.monotonic()-started)
        publish(path, record)

    try:
        fit = read(job/'result.json')
        parent, batch = fit['parent_version'], fit['batch_sequence']
        record.update(parent_version=parent, proposed_version=parent+1, batch_sequence=batch,
                      fit_id=fit.get('fit_id'), snapshot_sha256=fit.get('snapshot_sha256'),
                      run_id=fit.get('run_id'), run_number=fit.get('run_number'),
                      pede_status=fit.get('pede_status'), warning=fit.get('warning'),
                      pede_error=fit.get('error'), accepted_tracks=fit.get('accepted_tracks'))
        active = read(args.mailbox/'active.json')
        policy_hash = digest(args.policy)
        rules = policy(args.policy)
        if 'lifecycle' in rules and getattr(args, 'managed_policy', None) != policy_hash:
            raise ValueError('Managed runs require the lifecycle worker')
        record.update(policy=rules, policy_sha256=policy_hash)
        checks['policy'] = active.get('quality_policy_sha256') == policy_hash == digest(args.policy)
        checks['active_snapshot'] = (not active.get('eos') and active['version'] == parent and
                                     active['snapshot_sha256'] == fit.get('snapshot_sha256'))
        if not checks['active_snapshot']:
            raise Stale('Parent changed or EOS')
        checks.update(fit_checks(fit, rules))
        if checks['finite']:
            record['estimates'] = fit['estimates']
        require(checks)
        candidate = build_candidate(args.mailbox, args.batches, parent, batch)
        if job.name != f'v{parent}-batch-{batch}' or candidate['result_sha256'] != digest(job/'result.json'):
            raise ValueError('Job identity mismatch')
        checks['independent_solution'] = False
        values, normal = independent_solution(
            job/'mille.dat', list(model(fit['identity'])), fit['accepted_tracks'], True,
            len(fit['identity'].get('active_layers', range(6))), fit['identity'].get('min_layers'),
            fit['identity'].get('require_endpoints', False))
        errors = pede_errors(normal, fit['identity'])
        if not np.isfinite(values).all() or not np.isfinite(errors).all():
            raise ValueError('Non-finite independent solution')
        legacy = 'mode' not in fit['identity']
        record['independent_mm' if legacy else 'independent_values'] = values.tolist()
        record['independent_errors_mm' if legacy else 'independent_errors'] = errors.tolist()
        checks['independent_solution'] = bool(
            np.allclose(values, [e['value'] for e in candidate['estimates']], rtol=1e-4, atol=2e-8)
            and np.allclose(errors, [e['error'] for e in candidate['estimates']], rtol=1e-4, atol=0)
            and 'No rank defect of the symmetric matrix' in (job/'millepede.log').read_text())
        if fit['pede_status'] == '1':
            checks['warning'] &= ' '.join((job/'millepede.end').read_text().split()[1:]) == WARNING
        require(checks)
        checks['disjoint'] = False
        clean, inputs = disjoint(args.training, args.holdout)
        record['inputs'] = inputs
        checks['disjoint'] = (inputs['holdout_sha256'] == getattr(args, 'reserved_hash', inputs['holdout_sha256']) and
                              inputs['training_run'] == fit['run_number'] and
                              inputs['training_sha256'] == read(args.batches.parent/'replay.json')['sha256'])
        require(checks)
        record['holdout_started_unix_ns'] = time.time_ns()
        publish(path, record)
        metrics = evaluate(folder, args, active, candidate, args.holdout, clean, inputs['particles'])
        record.update(holdout=metrics, holdout_finished_unix_ns=time.time_ns())
        checks.update(physics_checks(metrics, rules))
        checks['snapshot_before_publication'] = False
        if build_candidate(args.mailbox, args.batches, parent, batch) != candidate:
            raise Stale('Candidate changed during validation')
        checks['snapshot_before_publication'] = True
        checks['inputs_unchanged'] = (digest(args.holdout) == inputs['holdout_sha256'] and
                                      digest(args.training) == inputs['training_sha256'] and
                                      digest(args.policy) == policy_hash)
        require(checks)
        candidate.update(status='quality_approved', automatic_approval=True, holdout_validated=True,
                         allow_simulation_warning=fit['pede_status'] == '1', approved_unix_ns=time.time_ns())
        record.update(status='quality_approved', automatic_approval=True,
                      reason='All fit and paired holdout checks passed', approved_candidate=candidate)
        finish()
        approved = dict(candidate, quality_sha256=digest(path))
        if read(args.mailbox/'active.json') != active:
            raise Stale('Active snapshot changed before publication')
        publish(args.mailbox/f'parent-{parent}.json', approved, exclusive=True)
    except Exception as exc:
        stale = isinstance(exc, (Stale, FileExistsError))
        if stale:
            checks['snapshot_before_publication'] = False
        record.pop('approved_candidate', None)
        record.update(status='stale' if stale else 'rejected', automatic_approval=False,
                      reason=f'{type(exc).__name__}: {exc}')
        finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in [('build','build/step1'), ('provider','result/libalgorithms_tracking.so'),
                          ('mailbox',None), ('batches',None), ('training',None), ('holdout',None),
                          ('base-config',None), ('policy','calibration/alignment/config/mosaix_quality.json')]:
        parser.add_argument('--'+name, type=lambda p: Path(p).resolve(), default=default, required=not default)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    if 'lifecycle' in policy(args.policy):
        parser.error('Use calibration.alignment.mosaix_lifecycle for managed runs')
    while True:
        for result in sorted((args.mailbox/'jobs').glob('v*-batch-*/result.json')):
            if (result.parent/'quality').exists():
                continue
            try:
                if read(result).get('status') == 'running':
                    continue
            except (ValueError, AttributeError):
                pass  # assess records malformed results as rejected
            assess(args, result.parent)
        if args.once:
            return
        time.sleep(.1)


if __name__ == '__main__':
    main()

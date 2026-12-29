"""Measured MOSAIX feedback from disjoint, sealed Mille batches.

Use a later sample of full-layer tracks. Refit the four local parameters on
each track for both poses, with the same measurements, weights and linearized
derivatives. This tests out-of-sample residuals, not tracking efficiency or
reconstruction under a new pattern-recognition hypothesis. The coordinator
owns sample reservation, current-version verification and publication.
"""
from collections import defaultdict
import json
import math
from pathlib import Path
import struct

import numpy as np

from calibration.alignment import mosaix, mosaix_gauge, versioned_pede
from calibration.alignment.mille import profile, records
from research_common import digest


# Commissioning limits for the measured path. Distances in mm, angles in rad.
# Warning acceptance for simulation is intentionally not configurable here.
DEFAULT_POLICY = dict(
    min_common=15, min_significance=3., min_chi_gain=.01, max_condition_number=1e8,
    max_increment=dict(X=.5, Y=.01, Z=.01, Rx=.006, Ry=.006, Rz=.006),
    max_error=dict(X=.1, Y=.005, Z=.005, Rx=.003, Ry=.003, Rz=.003),
    max_plateau_bound=dict(X=.02, Y=.0025, Z=.0025, Rx=.0005, Ry=.0005, Rz=.0005),
    max_chi2_ndf=1.25, consecutive=2)


def _positive(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def validate_policy(policy):
    """Validate and expand overrides, including individual per-axis cuts."""
    if policy is None:
        policy = {}
    if not isinstance(policy, dict) or policy.keys() - DEFAULT_POLICY.keys():
        raise ValueError('Unknown measured quality policy setting')
    out = {}
    for key, default in DEFAULT_POLICY.items():
        item = policy.get(key, default)
        if isinstance(default, dict):
            if (not isinstance(item, dict) or item.keys() - default.keys()
                    or not all(_positive(x) for x in item.values())):
                raise ValueError(key)
            item = {**default, **item}
        elif isinstance(default, int):
            if type(item) is not int or item < 2:
                raise ValueError(key)
        elif not _positive(item):
            raise ValueError(key)
        out[key] = item
    return out


def _receipt(path):
    path = Path(path)
    fingerprint = digest(path)
    doc = json.loads(path.read_text())
    v, n = doc['version'], doc['batch_sequence']
    stem = f'v{v}-batch-{n}'
    binary = path.with_name(stem + '.mille.dat')
    if (path.name != stem + '.complete.json' or Path(doc['mille']).name != binary.name
            or doc['schema'] != 'mosaix-versioned-mille-batch-v1'
            or doc['status'] != 'pending' or doc['pede_eligible'] is not True
            or doc['applied'] is not False or v != doc['parent_version']
            or doc['accepted_tracks'] != doc['batch_size'] or len(doc['events']) != doc['batch_size']
            or any(type(i) is not int or i < 0 for i in (v, n, doc['run_number']))
            or not doc['events'] or fingerprint != digest(path) or digest(binary) != doc['binary_sha256']):
        raise ValueError('Invalid sealed measured batch')
    versioned_pede.mosaix_batch_policy(doc)
    seen = set()
    for i, e in enumerate(doc['events']):
        key = (e['tf_id'], e['event_number'], e['track_index'])
        if (e['version'] != v or e['record'] != i or e['run_number'] != doc['run_number']
                or any(type(k) is not int or k < 0 for k in (*key, e['input_sequence'])) or key in seen):
            raise ValueError('Invalid measured event identity')
        seen.add(key)
    return doc, binary, fingerprint


def _paired(doc, binary, mapping, delta):
    """One sample per independent parent TF, even if several tracks share it."""
    active = sorted(doc['identity'].get('active_layers', range(6)))
    per_tf = defaultdict(list)
    total = np.zeros((len(mapping), len(mapping)))
    for block, event in zip(records(binary), doc['events'], strict=True):
        if doc['identity'].get('max_outliers'):
            mosaix.check_measurement_layers(event, block, mapping)
        if len(block) != 2*len(active):
            if doc['identity'].get('min_layers') == 5 and len(active) == 6 and len(block) == 10:
                continue
            raise ValueError('Unexpected measured layer count')
        for i, (value, sigma, local, cols) in enumerate(block):
            if (not _positive(sigma) or not all(math.isfinite(x) for x in (value, *local.values(), *cols.values()))
                    or any(k not in range(1, 5) for k in local)
                    or any(mapping[k][0] != active[i//2] for k in cols)):
                raise ValueError('Invalid measured equation')
        normal, rhs, current = profile(block, list(mapping), require_global_rank=False)
        alternative = current - 2*delta@rhs + delta@normal@delta
        if not all(math.isfinite(x) and x >= -1e-8 for x in (current, alternative)):
            raise ValueError('Invalid profiled chi square')
        dof = len(block)-4
        per_tf[event['tf_id']].append((max(current, 0.)/dof, max(alternative, 0.)/dof))
        total += normal
    metrics = dict(common_tracks=sum(map(len, per_tf.values())), common_tfs=len(per_tf))
    if len(per_tf) >= 2:
        current, alternative = np.array([np.mean(pairs, axis=0) for pairs in per_tf.values()]).T
        gain = current - alternative
        metrics.update(current_chi2_ndf=float(current.mean()), alternative_chi2_ndf=float(alternative.mean()),
                       gain=float(gain.mean()), gain_se=float(gain.std(ddof=1)/math.sqrt(len(gain))))
    return metrics, total


def _confirm_fit(doc, binary, fit, labels, delta):
    """Re-solve the training equations without relying on the job's diagnostics."""
    identity = doc['identity']
    q = None
    if identity.get('fixed_layers') == []:
        if fit['gauge']['layer_x_mm'] != doc['layer_x_mm']:
            raise ValueError('Fit and training gauge centers differ')
        q = mosaix_gauge.basis(identity, doc['layer_x_mm'])
    values, normal = versioned_pede.independent_solution(
        binary, labels, doc['accepted_tracks'], True, len(identity.get('active_layers', range(6))),
        identity.get('min_layers'), identity.get('require_endpoints', False),
        identity=identity, projection=q)
    errors = versioned_pede.pede_errors(normal, identity, q)
    sigma = np.sqrt(versioned_pede._covariance(normal, q).diagonal())
    condition = versioned_pede.normalized_spectrum(normal)['condition_number']
    return bool(np.allclose(delta, values, rtol=1e-4, atol=2e-8)
                and np.allclose([e['error'] for e in fit['estimates']], errors, rtol=1e-4, atol=0)
                and np.allclose(fit['data_only_errors'], sigma, rtol=1e-5, atol=0)
                and math.isclose(fit['normalized_normal']['condition_number'], condition, rel_tol=1e-5))


def _condition(normal, doc):
    """Test all observable directions in the holdout's own constrained basis."""
    identity = doc['identity']
    q = mosaix_gauge.basis(identity, doc.get('layer_x_mm'))
    reduced = q.T @ normal @ q
    if not np.isfinite(reduced).all():
        return None
    try:
        value = versioned_pede.normalized_spectrum(reduced)['condition_number']
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def assess(training_receipt, holdout_receipt, fit, *, post=False, consecutive=0, policy=None):
    """Evaluate a proposed increment or assess its inverse after activation.

    A positive gain favors the proposed geometry in pre-checks and the last
    verified geometry in post-checks. Rollback must restore that snapshot,
    never integrate the linear approximation used here as an inverse pose.
    """
    rules = validate_policy(policy)
    checks = {}
    metrics = dict(method='linearized_local_refit', post=post)

    def decision(status, reason, count=0):
        return dict(status=status, reason=reason, checks=checks, metrics=metrics, consecutive=count,
                    holdout_validated=status in ('quality_approved', 'retained', 'rollback'))

    try:
        if type(consecutive) is not int or consecutive < 0 or type(post) is not bool:
            raise ValueError('Invalid convergence history')
        a, train, ah = _receipt(training_receipt)
        b, test, bh = _receipt(holdout_receipt)
        metrics.update(training_receipt_sha256=ah, holdout_receipt_sha256=bh,
                       holdout_version=b['version'], holdout_batch=b['batch_sequence'])
        checks['lineage'] = (
            ah == fit['receipt_sha256']
            and all(fit[k] == a[k] for k in ('identity', 'run_id', 'run_number', 'parent_version',
                                             'batch_sequence', 'accepted_tracks', 'fit_id',
                                             'snapshot_sha256', 'binary_sha256'))
            and all(a[k] == b[k] for k in ('identity', 'run_id', 'run_number'))
            and versioned_pede.mosaix_batch_policy(a) == versioned_pede.mosaix_batch_policy(b)
            and b['version'] == a['version'] + int(post)
            and (a['snapshot_sha256'] != b['snapshot_sha256']) == post
            and (post or (b['batch_sequence'] > a['batch_sequence']
                          and a.get('layer_x_mm') == b.get('layer_x_mm'))))
        checks['disjoint'] = (
            a['fit_id'] != b['fit_id'] and a['binary_sha256'] != b['binary_sha256']
            and ('last_window' not in a or a['last_window'] < b['first_window'])
            and all(max(e[k] for e in a['events']) < min(e[k] for e in b['events'])
                    for k in ('tf_id', 'input_sequence')))
        if not all(checks.values()):
            return decision('rejected', 'Incompatible or overlapping measured batches')

        checks['pede_exit'] = (fit.get('exit_code') == 0 and fit['status'] in ('fitted', 'fitted_with_warnings')
                               and fit.get('applied') is False and fit.get('holdout_validated') is False)
        checks['warning_free'] = (fit['status'] == 'fitted' and fit.get('pede_status') == '0'
                                  and fit.get('warning') is None
                                  and 'warn' not in str(fit.get('pede_message', '')).lower())
        if not checks['pede_exit']:
            return decision('rejected', 'Missing or unsuccessful Pede fit')
        mapping = mosaix.model(a['identity'])
        labels = list(mapping)
        items, errors = fit['estimates'], fit['data_only_errors']
        if ([e['label'] for e in items] != labels or len(errors) != len(labels)
                or any((e['layer'], e['axis']) != mapping[e['label']] or e['unit'] != mosaix.unit(e['axis'])
                       or type(e['value']) not in (int, float) or not math.isfinite(e['value'])
                       or not _positive(e['error']) or not _positive(s) for e, s in zip(items, errors))):
            raise ValueError('Invalid measured fit parameters or uncertainties')
        condition = fit['normalized_normal']['condition_number']
        checks['rank'] = fit['rank'] == mosaix.fit_rank(a['identity'])
        checks['conditioning'] = _positive(condition) and condition <= rules['max_condition_number']
        checks['increment'] = all(abs(e['value']) <= rules['max_increment'][e['axis']] for e in items)
        checks['uncertainty'] = all(max(e['error'], s) <= rules['max_error'][e['axis']]
                                    for e, s in zip(items, errors))
        delta = np.array([e['value'] for e in items], dtype=float)
        checks['independent_solution'] = _confirm_fit(a, train, fit, labels, delta)
        paired, normal = _paired(b, test, mapping, -delta if post else delta)
        metrics.update(paired)
        checks['artifacts'] = (digest(train) == a['binary_sha256'] and digest(test) == b['binary_sha256']
                               and ah == digest(training_receipt) and bh == digest(holdout_receipt))
        failed = [k for k, ok in checks.items() if not ok]
        if failed:
            return decision('rejected', 'Failed measured checks: ' + ', '.join(failed))
        checks['common_count'] = metrics['common_tfs'] >= rules['min_common']
        if not checks['common_count']:
            return decision('insufficient_statistics', 'Too few independent full-layer TFs')
        cond = _condition(normal, b)
        metrics['holdout_condition_number'] = cond
        checks['holdout_observable'] = cond is not None and cond <= rules['max_condition_number']
        if not checks['holdout_observable']:
            return decision('insufficient_statistics', 'Unresolved directions in measured holdout')

        gain, se = metrics['gain'], metrics['gain_se']
        bound = rules['min_significance'] * se
        if gain - bound > rules['min_chi_gain']:
            if post:
                return decision('rollback', 'Post-update sample significantly favors the previous pose')
            return decision('quality_approved', 'Independent full-layer TFs favor the proposed pose')
        if post:
            if gain + bound <= rules['min_chi_gain']:
                return decision('retained', 'Post-update deterioration bounded by independent TFs')
            return decision('insufficient_statistics', 'Inconclusive post-update comparison')

        # A null result alone is insufficient to establish convergence.
        if (metrics['current_chi2_ndf'] <= rules['max_chi2_ndf']
                and abs(gain) + bound <= rules['min_chi_gain']
                and all(abs(e['value']) + 1.96*max(e['error'], s) <= rules['max_plateau_bound'][e['axis']]
                        for e, s in zip(items, errors))):
            consecutive += 1
            return decision('converged' if consecutive >= rules['consecutive'] else 'plateau',
                            'Independent sample bounds the remaining improvement', consecutive)
        return decision('rejected', 'Insufficient evidence of out-of-sample improvement')
    except (AssertionError, KeyError, OSError, TypeError, ValueError, ArithmeticError, IndexError,
            struct.error, np.linalg.LinAlgError) as exc:
        checks['valid_inputs'] = False
        return decision('rejected', f'{type(exc).__name__}: {exc}')

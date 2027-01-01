#!/usr/bin/env python3
"""Run a frozen-geometry diagnostic on whole parent TF samples from saved MOSAIX final fits.

Use next to fit_scan.py and run from the project root, with NumPy. Example:
  python3 -B studies/offline_alignment/fixed_scan.py CAPTURE/set_alignment fixed_chi.csv \
      --final .../set-000000/final .../set-000001/final

Definitions for each draw (rep=-1 is the full set). All costs use the original
measurement errors. By default no external solver is executed. --pede-iterations invokes
Pede only for a separate stage probe. It never changes the geometry. Calculations use one linearization, and the
same tracks for fitting and evaluation; this is not a validation sample.

* chi2_before: sum of profiled Mille costs at the recorded final geometry.
  ndf_before = sum(2 * number of measured hits - 4 local parameters).
  chi2_ndf_before matches fit.metrics.chi2_ndf for the full set.
* chi2_after: minimum of the same linearized quadratic after a single direct
  constrained X/Y/Z/Rx solve. ndf_after = ndf_before - rank of free globals.
  The already-frozen geometry is treated as given in counting dimensions.
  chi2_ndf_after uses ndf_after, chi2_after_fixed_ndf uses ndf_before.
* weighted_*: same calculation with the algorithm's track-wise Huber weights
  computed once at the frozen pose and held fixed. The minimizer differs.
  NDF is nominal; this robust objective is not a chi-square random variable.
  chi2_after_robust_step is the unweighted objective at the weighted solution.
* acts_mean_chi2_ndf: arithmetic mean of individual accepted-track ACTS
  chi2/ndf, matching calibration.final.chi2_ndf. acts_chi2_ndf instead uses
  the ratio of sums. Both use the stored ACTS ndf and are pre-solve only.

Replicas are overlapping subsamples, not independent runs. Sampling matches
fit_scan.py including TF shuffling and overshoot handling. Track populations
and the starting alignment can differ across sets. Never pool the sets.
"""
import argparse
from collections import defaultdict
from contextlib import ExitStack
from unittest.mock import patch
from time import perf_counter
from timed_replay import parse_log, steering_override

import csv
import hashlib
import json
import math
from pathlib import Path
import random
import numpy as np

from fit_scan import study, select, read, require, sf, mosaix, replay, digest


def acts_by_tf(data):
    result = defaultdict(list)
    with (data / 'tracks.jsonl').open('rb') as stream:
        for event in map(json.loads, stream):
            for t in event['alignmentTracks']:
                require(t['ndf'] > 0 and math.isfinite(t['chi2']), 'Invalid ACTS track')
                result[event['tfID']].append((t['chi2'], t['ndf']))
    return result


def objective(rows, keys, q, limit):
    """Minimize C - 2 b^T d + d^T A d in the same gauge as the set fit."""
    matrix = sum(r[2] for r in rows)[np.ix_(keys, keys)]
    rhs = sum(r[3] for r in rows)[keys]
    before = math.fsum(r[4] for r in rows)
    delta, _, condition = sf._solve(matrix, rhs, q, limit)
    after = float(before - 2 * (rhs @ delta) + delta @ matrix @ delta)
    require(0 <= after <= before + 1.e-7 and
            math.isclose(after, before - rhs @ delta, rel_tol=1.e-10, abs_tol=1.e-8),
            'Invalid minimum of profiled quadratic')
    return before, after, delta, condition, matrix, rhs


def one_stage(rows, identity, mapping, x, rules, pede_setting):
    """Benchmark the same four-axis equations, without changing any geometry."""
    from calibration.alignment import versioned_pede as vp
    output = sf._result(sf.FOUR_AXIS, rows, None, len(x), len(identity["active_layers"]))
    trace = {}
    original = vp.run_pede
    def observe(binary, before, job, *args, **kwargs):
        values = original(binary, before, job, *args, **kwargs)
        trace.update(parse_log((job/"millepede.log").read_text(errors="replace")))
        if not trace["trace"] or trace["log_limit"] != pede_setting:
            raise ValueError("Missing or incompatible Pede trace")
        trace.update(pede_seconds=values[2],input_sha256=before)
        return values
    build = Path("build/step1").resolve() if pede_setting else None
    with ExitStack() as stack:
        if pede_setting:
            stack.enter_context(patch.object(vp,"_steering",steering_override(vp._steering,pede_setting)))
            stack.enter_context(patch.object(vp,"run_pede",observe))
        t0=perf_counter()
        try:
            sf._stage(rows, identity, mapping, x, build, 120, rules, output)
        except sf._Weak as err:
            output["reason"] = str(err)
        stage_ms=(perf_counter()-t0)*1000
    m=output["metrics"]
    return dict(stage_ms=stage_ms, stage_status=output['status'], stage_reason=output['reason'],
                pede_setting=pede_setting, pede_status=m.get('pede_status'), sigma_scale=m.get("sigma_scale"),
                pede_s=trace.get('pede_seconds'),pede_hash=trace.get("input_sha256"),
                trace=json.dumps(trace.get("trace",[]),allow_nan=False,separators=(',',':')))


def trial_record(root,data,sid,k,seed):
    """Use an actual saved debug pass; verify both the pose and ACTS fingerprint."""
    initial=read(root/'initial.json')
    c=read(root/f'set-{sid:06d}'/'calibration.json')
    require(c['set_id']==sid and c['run_id']==read(root/'progress.json')['run_id'] and
            c['mask_sha256']==initial['mask_sha256'] and 0<=k<len(c['history']),'Missing or foreign pass')
    if c['initial_id']==initial['calibration_id']:
        pose=initial['geometry']
    else:
        previous=[r for r in read(root/'progress.json')['sets'] if
                  r.get('calibration_id')==c['initial_id'] and r['status']=='STABLE' and r['last_tf']<c['first_tf']]
        require(len(previous)==1,'Cannot identify starting geometry')
        pose=read(root/('set-%06d'%previous[0]['set_id'])/'calibration.json')['geometry']
    identity=mosaix.settings(data/'alignment.json')
    for step in c['history'][:k]:
        require(replay.geometry_hash(pose)==step['geometry_hash'] and step['status']=='update','Pose mismatch')
        pose=replay.compose(pose,step['delta'],target_layers=identity['target_layers'])
    step=c['history'][k]
    require(replay.geometry_hash(pose)==step['geometry_hash'] and step['iteration']==k and
            step['stage']==sf.FOUR_AXIS and step.get('proposal') is not None,'Need verified 4-axis trial')
    stats=replay._statistics(data,c['last_tf']-c['first_tf']+1,c['run_number'],
                             layer_count=len(pose['layer_x_mm']),alignment=identity)
    require(all(stats[t]==step[t] for t in ('accepted_digest','tracks','events','resolved')),
            'Trial track journal differs')
    mapping=mosaix.model(identity)
    labels=sf._model(identity,replay.layer_x_mm(pose),mapping,sf.FOUR_AXIS)[1]
    full=dict(run=c['run_number'],set_id=sid,source_run=c['run_id'],receipt_run=c['run_id'],
              geometry_hash=step['geometry_hash'],mille_sha256=digest(data/'mille/v0.bin'),
              total=step['tracks'],seed=seed)
    # Normalise the fields used below without writing a calibration.
    return full,dict(geometry=pose,history=[step],final=step,
                     fit=dict(step,axes=list(sf.STAGES[sf.FOUR_AXIS]),labels=labels))


def analyse(root, data, sizes, repeats, seed, pede_setting, outer=None, set_id=None):
    # fit_scan.study validates the cross-capture identity, journal, binary,
    # geometry, uncertainties and model rank before yielding its first row.
    if outer is not None:
        full,receipt=trial_record(root,data,set_id,outer,seed)
    else:
        full=next(study(root,data,[],0,seed))
        receipt=read(root/('set-%06d'%full['set_id'])/'calibration.json')
    sid=full['set_id']
    policy = sf.validate_policy(read(root / 'initial.json')['settings']['policy'])
    identity = mosaix.settings(data / 'alignment.json')
    mapping = mosaix.model(identity)
    x = replay.layer_x_mm(receipt['geometry'])
    keys, labels, q, _ = sf._model(identity, x, mapping, sf.FOUR_AXIS)
    require(receipt['fit']['axes'] == list(sf.STAGES[sf.FOUR_AXIS]) and
            receipt['fit']['labels'] == labels, 'Expected final X/Y/Z/Rx fit')
    rows, _ = sf._sample(data, identity, mapping)
    require(digest(data / 'mille/v0.bin') == full['mille_sha256'], 'Mille data changed')
    spatial = [sf._spatial_model(row[1], labels, row[5]) for row in rows]
    acts = acts_by_tf(data)
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        groups[row[0]].append(i)
    require(groups.keys() == acts.keys() and
            all(len(group) == len(acts[tf]) for tf, group in groups.items()),
            'Parent TF membership differs across journals')
    limit = policy['max_condition_number']
    rank = q.shape[1]
    common = {k: full[k] for k in ('run', 'set_id', 'source_run', 'receipt_run',
                                   'geometry_hash', 'mille_sha256', 'total', 'seed')}

    common['outer_it']=receipt['history'][-1]['iteration']
    def record(indices, rep):
        n = len(indices)
        sample = [rows[i] for i in indices]
        tfs = sorted({r[0] for r in sample})
        tracks = [t for tf in tfs for t in acts[tf]]
        require(len(tracks) == n, 'Partial TF sampled')
        tf_hash = hashlib.sha256(json.dumps(tfs, separators=(',', ':')).encode()).hexdigest()
        d0 = sum(len(r[1]) - 4 for r in sample)
        d1 = d0 - rank
        require(d1 > 0, 'Insufficient NDF')
        weighted = list(sf._weighted_rows(sample, [spatial[i] for i in indices]))
        c0, c1, _, cond, matrix, rhs = objective(sample, keys, q, limit)
        w0, w1, robust_delta, wcond, _, _ = objective(weighted, keys, q, limit)
        cross = float(c0 - 2 * (rhs @ robust_delta) + robust_delta @ matrix @ robust_delta)
        require(cross >= c1 - 1.e-7, 'Inconsistent least-squares solution')
        down = sum(a[4] < b[4] for a, b in zip(weighted, sample, strict=True))
        acts_mean = math.fsum(c / d for c, d in tracks) / n
        acts_ndf = sum(d for _, d in tracks)
        acts_sum = math.fsum(c for c, _ in tracks)
        if rep == -1:
            m = receipt['fit']['metrics']
            require(d0 == m['mille_ndf_sum'] and rank == m['rank'] and
                    len(tfs) == m['parent_tfs'] and down == m['downweighted_tracks'] and
                    acts_ndf == receipt['final']['acts_ndf_sum'] and
                    math.isclose(c0 / d0, m['chi2_ndf'], rel_tol=1.e-10) and
                    math.isclose(acts_mean, receipt['final']['chi2_ndf'], rel_tol=1.e-10) and
                    math.isclose(wcond, m['condition_number'], rel_tol=1.e-7),
                    'Full-set diagnostic mismatch')
            ref = [receipt['fit']['proposal'][layer][mosaix.AXES.index(axis)]
                   for layer, axis in (mapping[k] for k in labels)]
            require(np.allclose(robust_delta, ref, rtol=1.e-4, atol=2.e-8),
                    'Weighted solution differs from full Pede proposal')
            print(f'Set {sid}: verified N={n}, rank={rank}, NDF={d0}, '
                  f'Mille chi2/NDF={c0/d0:.9g}, ACTS mean(chi2/NDF)={acts_mean:.9g}', flush=True)
        stage = one_stage(sample,identity,mapping,x,policy,pede_setting)
        return dict(**common, **stage, rep=rep, n=n, parent_tfs=len(tfs), local_tf_sha256=tf_hash,
                    rank=rank, ndf_before=d0, ndf_after=d1, condition=cond,
                    chi2_before=c0, chi2_after=c1, chi2_ndf_before=c0/d0,
                    chi2_ndf_after=c1/d1, chi2_after_fixed_ndf=c1/d0,
                    downweighted_tracks=down, weighted_condition=wcond,
                    weighted_chi2_before=w0, weighted_chi2_after=w1,
                    weighted_chi2_ndf_before=w0/d0, weighted_chi2_ndf_after=w1/d1,
                    weighted_chi2_after_fixed_ndf=w1/d0, chi2_after_robust_step=cross,
                    acts_ndf=acts_ndf, acts_chi2=acts_sum, acts_chi2_ndf=acts_sum/acts_ndf,
                    acts_mean_chi2_ndf=acts_mean)
    yield record(range(len(rows)), -1)
    for rep in range(repeats):
        order = sorted(groups)
        random.Random(f'{seed}/{sid}/{rep}').shuffle(order)
        for n in sizes:
            if n <= len(rows):
                yield record(select(groups, n, order), rep)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('alignment', type=Path)
    p.add_argument('output', type=Path)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument('--final', nargs='+', type=Path)
    group.add_argument('--outer',type=int,help='Fixed zero-based saved debug iteration k')
    p.add_argument('--set-id',type=int,default=0)
    p.add_argument('--sizes', nargs='+', type=int, default=[50, 100, 500, 1000, 1500])
    p.add_argument('--repeats', type=int, default=50)
    p.add_argument('--pede-iterations',type=int,default=0,help='0 runs the Python four-axis diagnostic. A positive value invokes external Pede.')
    p.add_argument('--seed', type=int, default=93)
    a = p.parse_args()
    if a.pede_iterations<0 or min(a.sizes) < 1 or len(set(a.sizes)) != len(a.sizes) or a.repeats < 1 or a.output.exists():
        p.error('Use unique positive sizes, positive repeats and a fresh output path')
    require(read(a.alignment / 'progress.json')['state'] == 'COMPLETED',
            'Reference capture is incomplete')
    if a.outer is not None:
        a.final=[a.alignment/'debug'/f'set-{a.set_id:06d}'/f'iteration-{a.outer}']
        ids=[a.set_id]
    else:
        ids=[read(d / 'set.json')['trackSetID'] for d in a.final]
    require(len(ids) == len(set(ids)), 'Duplicate set')
    records = [item for d in a.final
               for item in analyse(a.alignment, d, sorted(a.sizes), a.repeats, a.seed,a.pede_iterations,a.outer,a.set_id)]
    if not any(item['rep']>=0 for item in records):
        p.error("No requested size available at this iteration")
    for sid in ids:
        available={r['n'] for r in records if r['rep']>=0 and r['set_id']==sid}
        skipped=sorted(set(a.sizes)-available)
        if skipped:
            print(f'Set {sid}: skipped insufficient statistics at',skipped)
        print('Set    k      N   draws   ACTS mean chi2 (median)   stage ms (median)  Pede traces')
        for n in sorted(available):
            draws=[r for r in records if r['rep']>=0 and r['set_id']==sid and r['n']==n]
            # Report the same median as make_plots.py. Each row is one sampled subset.
            chi=np.median([r['acts_chi2']/n for r in draws])
            ms=np.median([r['stage_ms'] for r in draws])
            traces=sum(bool(json.loads(r['trace'])) for r in draws)
            print(f"{sid:3d} {draws[0]['outer_it']:4d} {n:6d} {len(draws):7d} {chi:25.3f} {ms:19.3f} {traces:12d}")
    with a.output.open('x', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print('Saved', len(records), 'records to', a.output)


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""Subsample frozen, final MOSAIX Mille records by whole parent TF. Read-only.

Run from the integrated project root, with Python 3.10+ and numpy. Requires
saved final replay directories (set_alignment/debug/set-*/final) including
mille/v0.bin, not just a compact capture or acquisition batches. A second,
matching set_alignment directory can supply the verified calibration JSON.
The linear diagnostic never runs Pede, updates a pose, or reruns tracking.
"""
import argparse
import csv
from collections import defaultdict
import json
import math
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from calibration.alignment import set_fit as sf, mosaix
from calibration.reconstruction import set_replay as replay
from research_common import digest


def read(file):
    return json.loads(file.read_bytes())


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def select(groups, target, order):
    """Use the same TF permutation across N. Skip any group that would overshoot."""
    result = []
    for tf in order:
        group = groups[tf]
        if len(result) + len(group) <= target:
            result.extend(group)
        if len(result) == target:
            return sorted(result)
    raise ValueError(f'Cannot reach {target} tracks with intact parent TFs. Try a different N.')


def evaluate(rows, identity, mapping, x, policy, stage):
    out = sf._result(stage, rows, None, len(x), len(identity['active_layers']))
    try:
        sf._stage(rows, identity, mapping, x, None, None, policy, out)
    except sf._Weak as error:
        out['reason'] = str(error)
    return out


def check_full(actual, ref):
    expected = ref['metrics'] if 'metrics' in ref else ref
    got = actual['metrics']
    for k in ('rank', 'parent_tfs', 'common_tfs', 'downweighted_tracks'):
        require(got.get(k) == expected.get(k), f'Full-set {k} mismatch')
    for k, v in expected['max_error_by_axis'].items():
        require(math.isclose(got['max_error_by_axis'][k], v, rel_tol=1.e-7),
                f'Full-set {k} uncertainty mismatch')


def study(root, data, sizes, repeats, seed):
    initial = read(root/'initial.json')
    policy = sf.validate_policy(initial['settings']['policy'])
    meta = read(data/'set.json')
    sid = meta['trackSetID']
    receipt = read(root/f'set-{sid:06d}'/'calibration.json')
    for key, other in [('acceptedDigest','accepted_digest'),('geometryHash','geometry_hash'),
                       ('sourceWireSHA256','wire_sha256'),('maskSHA256','mask_sha256'),
                       ('acceptedTracks','tracks'),('firstTF','first_tf'),('runNumber','run_number'),
                       ('alignmentStatus','status'),('trackSetID','set_id')]:
        require(meta[key] == receipt[other], f'Replay vs receipt mismatch: {key}')
    require(receipt['status']=='STABLE' and receipt['last_tf']-receipt['first_tf']+1==meta['count'],
            'Expected a verified STABLE interval')
    require(replay.geometry_hash(receipt['geometry'])==meta['geometryHash'], 'Geometry changed')
    identity = mosaix.settings(data/'alignment.json')
    mapping = mosaix.model(identity)
    x = replay.layer_x_mm(receipt['geometry'])
    stats = replay._statistics(data, meta['count'], meta['runNumber'],
                               layer_count=len(x), alignment=identity)
    for k in ('accepted_digest','tracks','events','resolved'):
        require(stats[k]==receipt['final'][k], f'Track journal mismatch: {k}')
    sha = digest(data/'mille/v0.bin')
    rows, rms = sf._sample(data, identity, mapping)
    require(digest(data/'mille/v0.bin')==sha and len(rows)==meta['acceptedTracks']
            and math.isclose(rms*1000, receipt['final']['residual_um'],rel_tol=1.e-8),
            'Mille or residual mismatch')
    groups = defaultdict(list)
    for i,row in enumerate(rows):
        groups[row[0]].append(i)
    print(f'Set {sid}, {len(rows)} tracks in {len(groups)} parent TFs. Checking full fit.',flush=True)
    full = {k:evaluate(rows,identity,mapping,x,policy,k) for k in (sf.FOUR_AXIS,sf.SIX_AXIS)}
    for trial in receipt['fit']['trials']:
        check_full(full[trial['stage']],trial)
    def record(n, rep, both):
        four, six = both[sf.FOUR_AXIS], both[sf.SIX_AXIS]
        m=four['metrics']
        result=dict(run=meta['runNumber'],set_id=sid,source_run=meta['sourceRunID'],
                    receipt_run=receipt['run_id'],geometry_hash=meta['geometryHash'],
                    mille_sha256=sha,seed=seed,rep=rep,n=n,total=len(rows),
                    parent_tfs=m['parent_tfs'],four_axis=four['status'],four_reason=four['reason'],
                    cv_gain_um=m.get('cv_rms_gain_um'),cv_se_um=m.get('cv_rms_se_um'),
                    six_axis_probe=six['status'],six_reason=six['reason'])
        for label,item in [('four',four),('six',six)]:
            for a in sf.STAGES[item['stage']]:
                v=item['metrics'].get('max_error_by_axis',{}).get(a)
                result[label+'_max_sigma_'+a+('_mrad' if a.startswith('R') else '_um')] = (
                    None if v is None else 1000*v)
        return result
    yield record(len(rows),-1,full)
    for n in sizes:
        if n>len(rows):
            print(f'Set {sid}: N={n} unavailable, skipping.',flush=True)
    for rep in range(repeats):
        order = sorted(groups)
        random.Random(f'{seed}/{sid}/{rep}').shuffle(order)
        for n in sizes:
            if n>=len(rows):
                continue
            indices = select(groups,n,order)
            sample = [rows[i] for i in indices]
            both = {k:evaluate(sample,identity,mapping,x,policy,k) for k in full}
            yield record(n,rep,both)
        if (rep+1)%10==0:
            print(f'Set {sid}: {rep+1}/{repeats} draws.',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('alignment',type=Path,help='Verified set_alignment with initial.json and receipts')
    p.add_argument('output',type=Path,help='New CSV, never overwritten')
    p.add_argument('--final',nargs='+',type=Path,help='One or more final replay directories')
    p.add_argument('--sizes',nargs='+',type=int,default=[100,200,300,500,750,1000,1500,2000])
    p.add_argument('--repeats',type=int,default=50)
    p.add_argument('--seed',type=int,default=93)
    a=p.parse_args()
    if min(a.sizes)<1 or a.repeats<1 or len(set(a.sizes))!=len(a.sizes):
        p.error('Specify positive, unique sizes and a positive repeat count')
    progress=read(a.alignment/'progress.json')
    require(progress['state']=='COMPLETED','Incomplete reference alignment')
    dirs=a.final or [a.alignment/'debug'/f"set-{s['set_id']:06d}"/'final'
                     for s in progress['sets'] if s['status']=='STABLE']
    ids=[read(d/'set.json')['trackSetID'] for d in dirs]
    require(ids and len(set(ids))==len(ids),'Missing or duplicate final sets')
    writer=None
    if a.output.exists():
        p.error('Output must be a fresh file')
    records=[]
    for d in dirs:
        records.extend(study(a.alignment,d,sorted(a.sizes),a.repeats,a.seed))
    with a.output.open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print('Saved',len(records),'diagnostics to',a.output)


if __name__=='__main__':
    main()

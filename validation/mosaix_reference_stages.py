"""Offline staged Coarse trials with a sealed 1000-track Fine diagnostic per stage."""
import argparse
from pathlib import Path
from time import perf_counter

import numpy as np

from calibration.alignment.mosaix import settings, layer_sets
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import reference_pairs, reference_quality, rotation, batch
from calibration.alignment.mosaix_quality import fit_checks, policy
from research_common import digest, write_json
from validation.check_mosaix_coarse import values
from validation.check_mosaix_integrated import CONFIG, samples, coarse_gate
from validation.mosaix_reference_scan import parent_events
from validation.mosaix_references import closure, run, solve


def stages(plan):
    config = read(plan)
    if config['schema'] != 'mosaix-offline-stages-v1' or not config['stages']:
        raise ValueError('Invalid schedule')
    used = {42}
    for row in config['stages']:
        cfg = (plan.parent/row['alignment']).resolve()
        ids = {row['training'],row['holdout']}
        if len(ids)!=2 or ids & used or settings(cfg).get('mode')!='yzrx':
            raise ValueError('Repeated input or invalid staged mode')
        used.update(ids)
        yield cfg,row['holdout'],row['training']


def propose(events, state, identity):
    fixed,targets = layer_sets(identity)
    turns = [rotation(v[2]) for v in state]
    def moved(h):
        i = h['layer']
        x,*yz = h['xyz']
        return dict(h,xyz=[x,*(turns[i]@yz+state[i,:2])])
    data = [dict(hits=[moved(h) for h in event['hits']]) for event in events]
    refs,pairs = reference_pairs(data,identity)
    if len(refs)<1000 or set(pairs)!=set(targets):
        raise ValueError('Incomplete stage')
    stop = int(refs[999,0])+1
    fits = batch(pairs,[[0.,*v[:2]] for v in state],0)
    trial = state.copy()
    for i in targets:
        trial[i] += values(fits[str(i)])
    return trial, stop, fits, reference_quality(refs[:1000],fixed,fits)


def execute(root, plan, *, endpoint_fault=False):
    pool = samples()
    events = parent_events()
    rules = policy(CONFIG/'mosaix_quality.json')
    limits = read(CONFIG/'mosaix_lifecycle.json')
    # All six layers shifted, including a shared 100 um coordinate offset.
    state = np.array([[.1,-.1,0],[5.,5.,-.005],[10.,-10.,.005],
                      [-10.,10.,.005],[-5.,-5.,-.005],[.1,-.1,0]])
    start = version = 0
    schedule = list(stages(plan))
    for index,(cfg,holdout,training) in enumerate(schedule):
        fault = endpoint_fault and index==1
        if fault:
            # New simulated hardware shift between completed stages only.
            state = state.copy()
            state[0] += [10.,-10.,.005]
            state[5] -= [10.,-10.,.005]
            version += 1
        folder = root/f'stage{index}'
        folder.mkdir(parents=True)
        identity = settings(cfg)
        key = digest(cfg)
        begin = perf_counter()
        trial,n,fits,checks = propose(events[start:], state,identity)
        elapsed = perf_counter()-begin
        before = run(folder,pool[holdout],state,cfg)
        after = run(folder,pool[holdout],trial,cfg)
        checks['holdout'] = coarse_gate(before,after,limits)
        accepted = all(checks.values())
        current = trial if accepted else state
        fine = solve(folder,pool[training],current,cfg)
        if digest(cfg)!=key or fine['sample']['xml_sha256']!=(after if accepted else before)['xml_sha256']:
            raise ValueError('Alignment changed during stage')
        report = dict(stage=index,endpoint_fault=fault,version=version,config_sha256=key,plan_sha256=digest(plan),
                      first_tf=start,stop_tf=start+n,seconds=elapsed,proposal=fits,
                      before=before,after=after,checks=checks,accepted=accepted,
                      applied=(1000*(current-state)).tolist(),final=closure(current),
                      next_version=version+int(accepted),fine_checks=fit_checks(fine['fit'],rules),
                      fine_applied=False,fit_id=fine['fit']['fit_id'])
        write_json(folder/'stage.json',report)
        state = current
        version += int(accepted)
        start += n
        print(index,checks,max(report['final']['relative_edge_um']),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--plan',type=Path,default=CONFIG/'mosaix_schedule.json')
    parser.add_argument('--endpoint-fault',action='store_true')
    args = parser.parse_args()
    execute(args.root.resolve(),args.plan,endpoint_fault=args.endpoint_fault)

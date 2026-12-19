"""Step 2.4. Static, disjoint samples only. No publication or online switches."""
import argparse
from itertools import product
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from calibration.alignment.mosaix import geometry, layer_sets, layer_moves, settings
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import rotation
from calibration.alignment.mosaix_holdout import frames, paired, read_tracks
from calibration.alignment.mosaix_lifecycle import convergence, sufficient, validate_policy, degradation
from calibration.alignment.mosaix_quality import fit_checks, physics_checks, policy
from research_common import digest, write_json
from validation.check_mosaix_coarse import injected, values
from validation.check_mosaix_integrated import CONFIG, DATA, replay, fit_batch

CONFIGS = [CONFIG/f'mosaix_{name}.json' for name in ('yzrx','inner','ends')]
CORNERS = np.array(list(product([-13.0284,13.0284], [-10.1176,10.1176])))


def closure(state):
    def edge(v):
        return float(1000*np.linalg.norm(CORNERS @ rotation(v[2]).T+v[:2]-CORNERS, axis=1).max())
    x = np.arange(6)-2.5
    relative = state-state.mean(axis=0)
    relative[:,:2] -= np.outer(x, x @ state[:,:2])/(x @ x)
    return dict(absolute=(1000*state).tolist(), relative=(1000*relative).tolist(),
                edge_um=list(map(edge,state)), relative_edge_um=list(map(edge,relative)))


def samples():
    low = read(DATA/'sync/hit/scan.json')['sample']
    assert low['sha256'] == read(DATA/'sync/periodic/scan.json')['sample']['sha256']
    high = read(DATA/'positive/high.json')['runs']
    pool = {s['run']:s for s in [low]+high}
    for s in pool.values():
        if digest(Path(s['path'])) != s['sha256']:
            raise ValueError('Changed sample')
    return pool


def run(root, sample, state, config):
    root.mkdir(exist_ok=True,parents=True)
    offsets = dict(enumerate(state))
    path, stats = replay(root, sample, offsets, mxtf=sample['run']==42, alignment=config)
    clean = {tf for _,tf,layers in frames(Path(sample['path'])) if all(len(h)==1 for h in layers)}
    candidates, selected = set(),set()
    with (path/'tracks.jsonl').open() as stream:
        for row in map(json.loads,stream):
            candidates.add(row['tfID'])
            if row['alignmentTracks']:
                selected.add(row['tfID'])
    fixed, targets = layer_sets(settings(config))
    stats.update(fixed_layers=fixed, target_layers=targets, alignment_config_sha256=digest(config),
                 candidate_efficiency=len(candidates & clean)/len(clean),
                 selection_efficiency=len(selected & clean)/len(clean),
                 closure=closure(state), path=str(path))
    return stats


def solve(root, sample, state, config):
    stats = run(root, sample, state, config)
    path = Path(stats['path'])/'mille'
    out = root/'fit'
    if (out/'record.json').exists():
        previous = read(out/'record.json')
        if previous['sample']['path'] != stats['path']:
            raise ValueError('Changed fit parent')
        return previous
    out.mkdir()
    start = perf_counter()
    fit, proposal = fit_batch(out,path,0,stats['xml_sha256'],set(),run=sample['run'],alignment=config)
    receipt = read(path/'v0-batch-0.complete.json')
    delta = np.zeros_like(state)
    for i, change in layer_moves(fit['estimates']).items():
        delta[int(i)] = values(change)
    record = dict(sample=stats, fit=fit, proposal=proposal, trial=closure(state+delta),
                  particles=max(e['tf_id'] for e in receipt['events'])+1, seconds=perf_counter()-start)
    write_json(out/'record.json',record)
    print(root, fit['pede_status'],fit['rank'],stats['efficiency'],flush=True)
    return record


def controls(root):
    pool = samples()
    state = np.zeros((6,3))
    state[0] = [.003,-.003,.00015]
    state[5] = [-.003,.003,-.00015]
    for key in (42,60):
        for cfg in CONFIGS:
            solve(root/f'{key}-{cfg.stem}',pool[key],state,cfg)


def evaluate(root, sample, parent, trial, cfg):
    clean = {tf for _,tf,layers in frames(Path(sample['path'])) if all(len(h)==1 for h in layers)}
    evidence = []
    for state in (parent,trial):
        stats = run(root,sample,state,cfg)
        geo = geometry(injected(dict(enumerate(state))))
        evidence.append(read_tracks(Path(stats['path']),geo,sample['count'],stats))
    return paired(*evidence, clean)


def positive(root):
    from calibration.alignment.mosaix_lifecycle import verify_pool
    from calibration.alignment.mosaix_approval import build_candidate
    cfg = CONFIGS[1]
    pool = samples()
    verify_pool(Path(pool[60]['path']),[pool[i] for i in range(61,68)])
    rules = policy(CONFIG/'mosaix_quality.json')
    rules['lifecycle'] = read(CONFIG/'mosaix_lifecycle.json')
    validate_policy(rules)
    if rules['allowed_warning'] is not None:
        raise ValueError('Unexpected warning policy')
    parent = root/'60-mosaix_inner'
    record = read(parent/'fit/record.json')
    checks = fit_checks(record['fit'],rules)
    start = np.array(record['sample']['closure']['absolute'])/1000
    trial = np.array(record['trial']['absolute'])/1000
    out = root/'positive'
    metrics = []
    for key in (61,62):
        m = evaluate(out,pool[key],start,trial,cfg)
        metrics.append(m)
        checks[str(key)] = (all(physics_checks(m,rules).values()) and sufficient(m,rules,post=key==62)
                            and (key==61 or not degradation(m,rules)))
        print(key, checks, m['paired'],flush=True)
    if build_candidate(parent/'fit',Path(record['sample']['path'])/'mille',0,0)!=record['proposal']:
        raise ValueError('Stale candidate')
    accepted = all(checks.values())
    write_json(out/'decision.json',dict(accepted=accepted, checks=checks, metrics=metrics,
               applied=closure(trial if accepted else start)))
    if not accepted:
        return
    training = run(out,pool[63],trial,cfg)
    if training['xml_sha256'] != metrics[-1]['after']['stats']['xml_sha256']:
        raise ValueError('Unexpected applied geometry')
    used, evidence = set(),[]
    for seq in range(2):
        fit, candidate = fit_batch(out,Path(training['path'])/'mille',seq,training['xml_sha256'],used,
                                   run=63,alignment=cfg)
        pose = trial.copy()
        for i,move in layer_moves(fit['estimates']).items():
            pose[int(i)] += values(move)
        reports = [evaluate(out,pool[i],trial,pose,cfg) for i in (64+2*seq,65+2*seq)]
        outcomes = [convergence(m,fit['estimates'],rules) for m in reports]
        evidence.append(dict(candidate=candidate,trial=closure(pose),checks=fit_checks(fit,rules),
                             metrics=reports, outcomes=outcomes))
        print(seq,outcomes,flush=True)
    passed = all(all(e['checks'].values()) and e['outcomes']==['precise_plateau']*2 for e in evidence)
    write_json(out/'convergence.json',dict(converged=passed,evidence=evidence,sample=training))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('mode',choices=['controls','positive'])
    args = parser.parse_args()
    dict(controls=controls,positive=positive)[args.mode](args.root.resolve())

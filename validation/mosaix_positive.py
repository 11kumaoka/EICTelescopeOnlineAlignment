"""Simulation-only positive control, frozen policy, independent static replays."""
import argparse
import json
from pathlib import Path
import re

import numpy as np

from calibration.alignment.mosaix import layer_moves
from calibration.alignment.mosaix_approval import build_candidate, read
from calibration.alignment.mosaix_lifecycle import (
    convergence, degradation, sufficient, validate_policy, verify_pool)
from calibration.alignment.mosaix_quality import fit_checks, physics_checks, policy
from research_common import digest, write_json
from validation.check_mosaix_closure import frame
from validation.mosaix_warning import projection
from geometry.mosaix import decode
from validation.check_mosaix_integrated import (
    CONFIG, DATA, compare, fit_batch, poses, replay, samples, shifts, values, verify_output)


def high_energy(root, extension=False):
    src = root/'digi/digitization_qa.json'
    events = read(src)['events']
    profile = read(root/'beam/beam_profile.json')
    sizes = [2400, 2100, 2100] if extension else [2400, 4800, 4800, 3600, 2100, 2100, 2100, 2100]
    if profile['momentum_gev'] != 20 or len(events) != sum(sizes):
        raise ValueError('Unexpected high energy control')
    runs, first = [], 0
    for run, size in enumerate(sizes, 68 if extension else 60):
        path = root/f'run{run}.jsonl'
        with path.open('x') as out:
            for i, event in enumerate(events[first:first+size]):
                row = frame(i, event['hits'])
                row['run'] = run
                print(json.dumps(row, separators=(',', ':')), file=out)
            print('EOS', size, file=out)
        runs.append(dict(path=str(path), run=run, count=size, first=first, sha256=digest(path)))
        first += size
    write_json(root/'high.json', dict(source=digest(src), profile=profile, runs=runs))


def transport(root):
    # Compare nominal digitized tracks with their continuous Geant4 positions.
    high = root/'strict'
    info = read(high/'nominal/fit-0.json')['sample']
    receipt = high/('run60-'+info['xml_sha256'])/'mille/v0-batch-0.complete.json'
    sim = read(root/'sim/simulation_qa.json')['event_details']
    digi = read(root/'digi/digitization_qa.json')
    if digest(root/'sim/events.edm4hep.root') not in digi['input_sha256'].values():
        raise ValueError('Wrong simulation')
    cells = {tf: {hit['cell_id'] for hit in event['hits']}
             for tf, event in enumerate(digi['events'][:info['particles']])}
    clean = {tf: ids for tf, ids in cells.items()
             if len(ids) == 6 and len({decode(i)[0] for i in ids}) == 6}
    return projection(sim, clean, read(receipt)['events'])


def initial():
    coarse = read(DATA/'integrated/multi-10000-5.json')
    if not coarse['accepted'] or coarse['version'] != 1:
        raise ValueError('Need an accepted coarse pose')
    extra = shifts(3, -3, .15, False)
    return {i: values(coarse['current'][str(i)])+extra[i] for i in extra}


def solve(root, sample, offsets, version, seq, used):
    path, stats = replay(root, sample, offsets)
    box = root/version
    box.mkdir(exist_ok=True)
    fit, proposal = fit_batch(box, path/'mille', seq, stats['xml_sha256'], used, run=sample['run'])
    log = (box/'jobs'/f'v0-batch-{seq}'/'millepede.log').read_text()
    ratio = re.search(r'Sum\(Chi\^2\)/Sum\(Ndf\).*?\n.*?\n\s*=\s*([\d.E+-]+)', log)
    result = dict(version=version, sample=stats, fit=fit, pede_chi2_ndf=float(ratio.group(1)),
                  candidate=proposal, proposed=layer_moves(fit['estimates']))
    write_json(box/f'fit-{seq}.json', result)
    print(version, seq, fit['pede_status'], result['pede_chi2_ndf'], flush=True)
    return result


def trial_pose(parent, record):
    return {i: v+values(record['proposed'][str(i)]) for i, v in parent.items()}


def quality(m, rules, post=False):
    return dict(physics_checks(m, rules), statistics=sufficient(m, rules, post=post))


def diagnostic_pose(trial):
    # Never approve these trials. Tiny nominally identical Rx were lost on
    # alternating tiles in the compact replay. Keep all 12 tiles rigid.
    out = {i: v.copy() for i, v in trial.items()}
    for v in out.values():
        if abs(v[2]) < 1.e-6:
            v[2] = 0.
    return out


def control(root, high):
    runs = samples()
    if high:
        pool = read(root/'high.json')['runs']
        verify_pool(Path(runs[42]['path']), [runs[43], *pool])
    else:
        pool = [runs[44]]
    out = root/('strict' if high else 'low')
    out.mkdir()
    rules = policy(CONFIG/'mosaix_quality.json')
    rules['lifecycle'] = read(CONFIG/'mosaix_lifecycle.json')
    validate_policy(rules)
    if rules['allowed_warning'] is not None:
        raise ValueError('The positive control requires strict warning rejection')
    current = initial()
    write_json(out/'setup.json', dict(rules=rules, inputs=pool, coarse_version=1,
               injection=poses(shifts(3, -3, .15, False)), v2=poses(current)))
    solve(out, pool[0], shifts(0, 0, 0, False), 'nominal', 0, set())
    parent = solve(out, pool[0], current, 'v2', 0, set())
    checks = fit_checks(parent['fit'], rules)
    if not all(checks.values()):
        write_json(out/'decision.json', dict(approved=False, checks=checks, applied=False))
        return
    if not high:
        raise ValueError('Unexpected clean low energy fit. Reserve independent validation first.')
    trial = trial_pose(current, parent)
    metrics = compare(out, pool[1], current, trial)
    checks.update(quality(metrics, rules))
    print(checks, metrics['paired'], flush=True)
    approved = all(checks.values())
    if approved:
        post = compare(out, pool[2], current, trial)
        write_json(out/'post.json', post)
        approved = all(quality(post, rules, post=True).values()) and not degradation(post, rules)
    path = out/('run60-'+parent['sample']['xml_sha256'])
    if build_candidate(out/'v2', path/'mille', 0, 0) != parent['candidate']:
        raise ValueError('Stale proposal')
    write_json(out/'decision.json', dict(checks=checks, quality=metrics, approved=approved,
               absolute_pose=poses(trial if approved else current), increment=parent['proposed'] if approved else None))
    if not approved:
        return
    used, evidence = set(), []
    for seq in range(2):
        follow = solve(out, pool[3], trial, 'v3', seq, used)
        if follow['sample']['xml_sha256'] != post['after']['stats']['xml_sha256']:
            raise ValueError('Applied geometry differs from approved trial')
        raw = trial_pose(trial, follow)
        next_pose = diagnostic_pose(raw)
        results = [compare(out, sample, trial, next_pose) for sample in pool[4+2*seq:6+2*seq]]
        outcomes = [convergence(m, follow['fit']['estimates'], rules) for m in results]
        evidence.append(dict(raw=poses(raw), tested=poses(next_pose), outcomes=outcomes,
                             metrics=results, checks=fit_checks(follow['fit'], rules)))
        print(seq, outcomes, flush=True)
    passed = all(all(r['checks'].values()) and r['outcomes'] == ['precise_plateau']*2 for r in evidence)
    write_json(out/'convergence.json', dict(evidence=evidence, plateau=passed,
               converged=passed and all(r['raw'] == r['tested'] for r in evidence), final=poses(trial)))


def confirm(root):
    """One preallocated replacement for the non-rigid diagnostic, with no rounding."""
    folder = root/'extension'
    high_energy(folder, extension=True)
    extra = read(folder/'high.json')['runs']
    runs = samples()
    verify_pool(Path(runs[42]['path']), [runs[43], *read(root/'high.json')['runs'], *extra])
    base = root/'strict'
    decision = read(base/'decision.json')
    previous = read(base/'convergence.json')
    rules = read(base/'setup.json')['rules']
    if not decision['approved'] or previous['final'] != decision['absolute_pose']:
        raise ValueError('Parent not approved')
    current = {int(i): values(v) for i, v in previous['final'].items()}
    fit = solve(folder, extra[0], current, 'v3', 0, set())
    if fit['sample']['xml_sha256'] != read(base/'v3/fit-1.json')['sample']['xml_sha256']:
        raise ValueError('Geometry changed')
    raw = trial_pose(current, fit)
    metrics = [compare(folder, sample, current, raw) for sample in extra[1:]]
    outcomes = [convergence(m, fit['fit']['estimates'], rules) for m in metrics]
    record = dict(outcomes=outcomes, metrics=metrics, raw=poses(raw), tested=poses(raw),
                  checks=fit_checks(fit['fit'], rules))
    sequence = previous['evidence']+[record]
    consecutive = 0
    for item in sequence:
        exact = item['raw'] == item['tested']
        plateau = all(item['checks'].values()) and item['outcomes'] == ['precise_plateau']*2
        consecutive = consecutive+1 if exact and plateau else 0
    write_json(folder/'convergence.json', dict(replacement=record, consecutive=consecutive,
               converged=consecutive >= rules['lifecycle']['consecutive'], final=poses(current)))
    write_json(folder/'podio.json', verify_output(folder))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['low', 'split', 'high', 'verify', 'confirm'])
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.stage == 'confirm':
        confirm(root)
    elif args.stage == 'verify':
        write_json(root/'verification.json', dict(transport=transport(root),
                   podio={k: verify_output(root/k) for k in ('low', 'strict')}))
    elif args.stage == 'split':
        high_energy(root)
    else:
        control(root, args.stage == 'high')

"""Offline MOSAIX simulation study. No live worker or publication."""
import argparse
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import numpy as np

from calibration.alignment.mosaix import geometry, layer_moves, model, settings
from calibration.alignment.mosaix_approval import build_candidate, read
from calibration.alignment.mosaix_coarse import batch, prepare
from calibration.alignment.mosaix_holdout import frames, paired, read_tracks, summarize
from calibration.alignment.mosaix_lifecycle import (
    convergence, degradation, sufficient, validate_policy, verify_pool)
from calibration.alignment.mosaix_quality import fit_checks, physics_checks, policy
from calibration.alignment.versioned_pede import fit_mosaix, independent_solution, pede_errors
from calibration.reconstruction.mosaix import PODIO_COLLECTIONS, reconstruct
from research_common import digest, write_json
from validation.check_mosaix_coarse import injected, move, shifts, transformed, values
from validation.check_mosaix_rotations import check_surfaces

CONFIG = Path('calibration/alignment/config').resolve()
BUILD = Path('build/step1').resolve()
DATA = Path('result').resolve()


def samples():
    base = DATA/'inputs'
    runs = {}
    for name, item in read(base/'samples.json').items():
        runs[item['run']] = dict(run=item['run'], path=str(base/(name+'.jsonl')),
                                 sha256=item['input_sha256'], count=item['count'])
    for item in read(DATA/'step5c2/inputs/samples.json'):
        runs[item['run']] = dict(item, count=item['stop']-item['first'])
    training = Path(runs[42]['path'])
    if digest(training) != runs[42]['sha256']:
        raise ValueError('Changed training stream')
    verify_pool(training, [r for k, r in runs.items() if k != 42])
    return runs


def poses(offsets):
    return {str(i): move(v) for i, v in offsets.items()}


def propose(offsets, pairs):
    # Canonical absolute poses at 1 nm and 0.1 microrad resolution.
    start = perf_counter()
    moved = {i: transformed(p, offsets[i]) for i, p in pairs.items()}
    geo = geometry(injected(offsets))
    fit = batch(moved, [geo.layer_pose(i).translation for i in range(6)], 0)
    candidate = {}
    for i, v in offsets.items():
        y, z, r = v + values(fit[str(i)])
        candidate[i] = np.array([round(y, 6), round(z, 6), round(r, 7)])
    return candidate, fit, perf_counter()-start


def replay(root, sample, offsets, *, mxtf=False, alignment=CONFIG/"mosaix_yzrx.json"):
    config = injected(offsets)
    geo = geometry(config)
    xml = root/'pending.xml'
    geo.write_xml(xml, acts_metadata=True)
    key = digest(xml)
    run = sample['run']
    if alignment != CONFIG/'mosaix_yzrx.json':
        root = root/digest(alignment)
        root.mkdir(exist_ok=True)
    folder = root/f'run{run}-{key}'
    stream = Path(sample['path'])
    n = sample['count']
    if not (folder/'summary.json').exists():
        folder.mkdir()
        xml.rename(folder/'reconstruction.xml')
        start = perf_counter()
        reconstruct(BUILD, DATA/'libalgorithms_tracking.so', folder, stream, n, 15, mxtf=mxtf, extra=[
            '-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
            f'-PMosaixSplitting:alignmentConfig={alignment}'])
        elapsed = perf_counter()-start
        six = set()
        with (folder/'tracks.jsonl').open() as src:
            for event in map(json.loads, src):
                if any(t['measurements'] == 6 and not t['outliers'] for t in event['tracks']):
                    six.add(event['tfID'])
        stats = folder/'mille/v0.stats.json'
        if stats.exists():
            check_surfaces(folder/'mille', 0, config)
        accepted = read(stats)['accepted_tracks'] if stats.exists() else 0
        selected = read_tracks(folder, geo, n, {})[2] if accepted else []
        clean = {tf for _, tf, layers in frames(stream) if all(len(h) == 1 for h in layers)}
        report = dict(run=run, xml_sha256=key, input_sha256=sample['sha256'], particles=n,
                      seconds=elapsed, clean=len(clean), ckf6=len(six & clean),
                      efficiency=len(six & clean)/len(clean), accepted=accepted,
                      selected=summarize(selected) if selected else None)
        write_json(folder/'summary.json', report)
        print(folder.name[:15], report['ckf6'], accepted, round(elapsed, 2), flush=True)
    else:
        xml.unlink()
    report = read(folder/'summary.json')
    if (digest(folder/'reconstruction.xml') != key or report['input_sha256'] != sample['sha256']
            or read(folder/'replay.json')['sha256'] != sample['sha256']):
        raise ValueError('Replay identity mismatch')
    return folder, report


def coarse_gate(before, after, limits):
    t = after['selected']
    if (before['run'], before['input_sha256'], before['clean']) != (
            after['run'], after['input_sha256'], after['clean']):
        raise ValueError('Unpaired Coarse validation')
    return bool(t and after['ckf6'] >= limits['min_pairs'] and t['n'] >= limits['min_pairs'] and t['mean_rms_um'] <= limits['max_bias_um']
                and t['chi2_ndf'] <= limits['max_chi2_ndf']
                and after['efficiency']-before['efficiency'] > .015)


def scan(root):
    root.mkdir()
    runs = samples()
    write_json(root/'samples.json', runs)
    manifest, refs, pairs = prepare(DATA/'coarse/base')
    if manifest['stream_sha256'] != runs[42]['sha256'] or len(refs) < 1000:
        raise ValueError('Invalid parent RecHits')
    write_json(root/'references.json', dict(manifest=manifest, lines=refs[:1000].tolist()))
    limits = read(CONFIG/'mosaix_lifecycle.json')
    for multi in (False, True):
        for d in (0, 100, 1000, 5000, 10000):
            for angle in (0, 5):
                if multi and not d and not angle:
                    continue
                case = f'{"multi" if multi else "single"}-{d}-{angle}'
                initial = shifts(d, -d, angle, multi)
                candidate, fit, seconds = propose(initial, pairs)
                _, before = replay(root, runs[43], initial)
                _, after = replay(root, runs[43], candidate)
                ok = coarse_gate(before, after, limits)
                current = candidate if ok else initial
                _, training = replay(root, runs[44], current)
                out = dict(case=case, initial=poses(initial), proposal=fit, seconds=seconds,
                           before=before, trial=after, accepted=ok, version=int(ok),
                           applied=poses({i: current[i]-initial[i] for i in current}),
                           current=poses(current), training=training)
                write_json(root/(case+'.json'), out)
                print(case, ok, flush=True)


def compare(folder, sample, current, trial):
    stream = Path(sample['path'])
    clean = {tf for _, tf, layers in frames(stream) if all(len(h) == 1 for h in layers)}
    results = []
    for state in (current, trial):
        path, info = replay(folder, sample, state)
        results.append(read_tracks(path, geometry(injected(state)), sample['count'], info))
    return paired(*results, clean)


def fit_batch(folder, batches, seq, key, used, *, run=44, alignment=CONFIG/"mosaix_yzrx.json"):
    stem = f'v0-batch-{seq}'
    receipt = batches/(stem+'.complete.json')
    m = read(receipt)
    ids = {e['tf_id'] for e in m['events']}
    if (ids & used or m['run_number'] != run or m['identity'] != dict(
            **settings(alignment), base_geometry_sha256=key,
            alignment_config_sha256=digest(alignment))):
        raise ValueError('Overlapping batches or wrong snapshot')
    used.update(ids)
    if seq == 0:
        write_json(folder/'active.json', dict(version=0, eos=False, **{
            k:m[k] for k in ('identity', 'snapshot_sha256', 'run_id', 'run_number')}))
    job = folder/'jobs'/stem
    job.mkdir(parents=True)
    fit_mosaix(SimpleNamespace(tracks=1000, build=BUILD, timeout=120), receipt, job)
    fit = read(job/'result.json')
    if fit['status'] == 'failed':
        raise ValueError(fit)
    proposal = build_candidate(folder, batches, 0, seq)
    x, normal = independent_solution(job/'mille.dat', list(model(fit['identity'])), 1000, True)
    errors = pede_errors(normal, fit['identity'])
    np.testing.assert_allclose(x, [e['value'] for e in proposal['estimates']], rtol=1e-4, atol=2e-8)
    np.testing.assert_allclose(errors, [e['error'] for e in proposal['estimates']], rtol=1e-4, atol=0)
    if 'No rank defect of the symmetric matrix' not in (job/'millepede.log').read_text():
        raise ValueError('Rank check failed')
    return fit, proposal


def eligible(checks, metrics, confirm, rules):
    return (all(checks.values()) and all(
        sufficient(m, rules) and all(physics_checks(m, rules).values())
        for m in (metrics, confirm)))


def fine(root, runs, case):
    key = case['training']['xml_sha256']
    parent = root/('run44-'+key)
    folder = root/('fine-'+key)
    folder.mkdir()
    start = perf_counter()
    current = {int(i): values(e) for i, e in case['current'].items()}
    geometry(injected(current)).write_xml(folder/'parent.xml', acts_metadata=True)
    if (digest(folder/'parent.xml') != key
            or digest(parent/'reconstruction.xml') != key
            or read(parent/'replay.json')['sha256'] != runs[44]['sha256']):
        raise ValueError('Wrong Fine training geometry or input')
    rules = policy(CONFIG/'mosaix_quality.json')
    rules['lifecycle'] = read(CONFIG/'mosaix_lifecycle.json')
    validate_policy(rules)
    used, results, consecutive = set(), [], 0
    for seq, (quality, confirmation, post) in enumerate([(50, 53, 51), (52, 55, 56)]):
        fit, proposal = fit_batch(folder, parent/'mille', seq, key, used)
        checks = fit_checks(fit, rules)
        # Diagnostic trials may measure a warning-bearing proposal, never activate it.
        checks['warning'] = fit['pede_status'] == '0'
        delta = layer_moves(fit['estimates'])
        trial = {i: v+values(delta[str(i)]) for i, v in current.items()}
        metrics = compare(folder, runs[quality], current, trial)
        confirm = compare(folder, runs[confirmation], current, trial)
        outcomes = [convergence(m, fit['estimates'], rules) for m in (metrics, confirm)]
        plateau = outcomes == ['precise_plateau']*2
        consecutive = consecutive+1 if plateau else 0
        evidence = physics_checks(metrics, rules)
        apply = not plateau and eligible(checks, metrics, confirm, rules)
        record = dict(batch=seq, fit=fit, checks=checks, quality=metrics, confirmation=confirm,
                      outcomes=outcomes, physics=evidence, proposal=delta)
        if apply:
            check = compare(folder, runs[post], current, trial)
            record['post'] = check
            apply = (sufficient(check, rules, post=True) and not degradation(check, rules)
                     and all(physics_checks(check, rules).values()))
        if build_candidate(folder, parent/'mille', 0, seq) != proposal:
            raise ValueError('Changed proposal')
        record.update(accepted=apply, applied=delta if apply else poses(shifts(0, 0, 0, True)))
        results.append(record)
        print(key[:8], seq, checks, outcomes, evidence, flush=True)
        if apply:
            current = trial
            break  # All remaining receipts refer to the superseded parent.
    _, final = replay(folder, runs[59], current)
    plateau = consecutive >= rules['lifecycle']['consecutive']
    report = dict(parent_xml=key, rules=rules, batches=results, final=final, final_offsets=poses(current),
                  diagnostic_plateau=plateau, converged=plateau and all(all(r['checks'].values()) for r in results),
                  seconds=perf_counter()-start)
    write_json(folder/'report.json', report)
    return report


def finish(root):
    runs = samples()
    if {str(i): r for i, r in runs.items()} != read(root/'samples.json'):
        raise ValueError('Changed sample split')
    parents = {}
    for case in cases(root):
        parents[case['training']['xml_sha256']] = case
    for case in parents.values():
        fine(root, runs, case)
    collect(root)


def cases(root):
    files = sorted([*root.glob('single-*.json'), *root.glob('multi-*.json')])
    if len(files) != 19:
        raise ValueError('Incomplete scan')
    return [read(path) for path in files]


def collect(root):
    rows = []
    for case in cases(root):
        key = case['training']['xml_sha256']
        report = read(root/('fine-'+key)/'report.json')
        limits = report['rules']['lifecycle']
        ok = coarse_gate(case['before'], case['trial'], limits)
        actual = case['trial'] if ok else case['before']
        if (case['accepted'] != ok or key != actual['xml_sha256'] or key != report['parent_xml']
                or report['final']['run'] != 59):
            raise ValueError('Incorrect Coarse decision or Fine parent')
        for record in report['batches']:
            if record['accepted'] and (
                    record['fit']['pede_status'] != '0' or not eligible(
                        record['checks'], record['quality'], record['confirmation'], report['rules'])):
                raise ValueError('Unapproved Fine step')
        rows.append(dict(case=case['case'], coarse_version=case['version'],
                         fine_version=case['version']+sum(r['accepted'] for r in report['batches']),
                         initial=case['initial'], after_coarse=case['current'], final=report['final_offsets'],
                         fine_parent=report['parent_xml'], evaluation=report['final']))
    write_json(root/'results.json', rows)
    write_json(root/'podio.json', verify_output(root))


def verify_output(root, pattern="summary.json"):
    import ROOT
    from podio import root_io

    ROOT.gSystem.Load('libedm4eic')
    counts = {}
    for summary in sorted(root.rglob(pattern)):
        path = summary.parent
        with (path/'tracks.jsonl').open() as src:
            count = sum(1 for line in src if line.strip())
        output = path/'reconstructed.root'
        if count:
            reader = root_io.Reader(str(output))
            events = reader.get('events')
            if len(events) != count or set(next(iter(events)).getAvailableCollections()) != set(PODIO_COLLECTIONS):
                raise ValueError(f'PODIO mismatch {path}')
        elif not output.stat().st_size:
            raise ValueError('Missing empty ROOT output')
        counts[str(path.relative_to(root))] = count
    return counts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    root = parser.parse_args().output.resolve()
    scan(root)
    finish(root)

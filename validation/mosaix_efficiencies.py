"""Match six-plane paths to strict single-primary truth, then count distinct TFs."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_holdout import frames
from geometry.mosaix import decode, encode
from research_common import digest, write_json


def denominator(inputs):
    primary = read(inputs/'primary.json')
    digi = read(inputs/'digitization_qa.json')
    assert primary['sha256'] in digi['input_sha256'].values()
    reference = {}
    for _, tf, layers in frames(inputs/'training.jsonl'):
        cells = {encode(i, *hit) for i, layer in enumerate(layers) for hit in layer}
        assert cells == {h['cell_id'] for h in digi['events'][tf]['hits']}
        truth = primary['events'][tf]
        if len(truth) == 6 and all(len(layer) == 1 for layer in layers) and set(truth) == cells:
            reference[tf] = cells
    assert tf+1 == len(primary['events']) == 7200
    return reference


def analyse(root, truth):
    directory = root/'mille'
    stats = read(directory/'v0.stats.json')
    assert stats['eos'] and read(root/'eos.json')['data_messages_emitted'] == 7200
    seen = defaultdict(set)
    children = {}
    decisions = Counter()
    l2 = Counter()
    for row in (root/'children.jsonl').open():
        c = json.loads(row)
        tf = c['tfID']
        if tf not in truth:
            continue
        cells = [h['cellID'] for h in c['recHits']]
        assert set(cells) <= truth[tf]
        children[tf, c['eventID']] = cells
        seen['candidate'].add(tf)
        if c['seedPaths']:
            seen['seed'].add(tf)
        if set(cells) == truth[tf]:
            seen['candidate6'].add(tf)
        if any(len(path) == 6 for path in c['seedPaths']):
            seen['seed6'].add(tf)
    for row in (root/'tracks.jsonl').open():
        e = json.loads(row)
        tf = e['tfID']
        if tf not in truth:
            continue
        cells = children.pop((tf, e['eventID']))
        decisions.update(e['alignmentDecisions'])
        for stage, name in [('ckf','tracks'), ('resolved','resolvedTracks'), ('selected','alignmentTracks')]:
            for t in e[name]:
                hits = {cells[i] for i in t['hitIndices']}
                seen[stage].add(tf)
                if hits == truth[tf]:
                    seen[stage+'6'].add(tf)
                if stage == 'ckf':
                    l2['used' if any(decode(c)[0]==2 for c in hits) else 'missing'] += 1
    assert not children
    for row in (directory/'events.jsonl').open():
        e = json.loads(row)
        if e['tracks'] and e['tf'] in truth:
            seen['written'].add(e['tf'])
    fits = []
    for receipt in sorted(directory.glob('*.complete.json')):
        m = read(receipt)
        fit = read(root/receipt.name.split('.')[0]/'result.json')
        assert m['accepted_tracks'] == 1000 and all(e['version'] == 0 for e in m['events'])
        item = dict(status=fit['status'], error=fit.get('error'))
        if fit['status'] in ('fitted','fitted_with_warnings'):
            assert fit['binary_sha256'] == m['binary_sha256']
            seen['pede'].update(e['tf_id'] for e in m['events'] if e['tf_id'] in truth)
            item['L2'] = [e for e in fit['estimates'] if e['layer']==2]
        fits.append(item)
    keys = 'candidate candidate6 seed seed6 ckf ckf6 resolved resolved6 selected6 written pede'.split()
    counts = {k: len(seen[k]) for k in keys}
    assert seen['pede'] <= seen['written'] <= seen['selected6'] <= seen['resolved6'] <= seen['ckf6']
    return dict(n=len(truth), counts=counts, efficiency={k:v/len(truth) for k,v in counts.items()},
                decisions=dict(decisions), l2=dict(l2), inclusive=stats, fits=fits)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--mode', choices=['standard', 'relaxed'], required=True)
    args = parser.parse_args()
    truth = denominator(args.root/'inputs')
    source = digest(args.root/'inputs/training.jsonl')
    print('truth', len(truth))
    report = {}
    mode = args.mode
    for folder in sorted((args.root/mode).glob('[YZ]*')):
        assert read(folder/'replay.json')['sha256'] == source
        r = analyse(folder, truth)
        report[mode+'/'+folder.name] = r
        print(mode, folder.name, *r['counts'].values(), r['decisions'], flush=True)
    assert len(report) == 12
    write_json(args.root/(mode+'-efficiencies.json'), report)

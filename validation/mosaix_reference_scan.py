"""Per-layer closure and reference quality on synchronized parent samples."""
import argparse
from itertools import combinations, product
from pathlib import Path
from time import perf_counter

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import estimate, reference_pairs, reference_quality
from research_common import digest, write_json
from validation.check_mosaix_coarse import ANGLES, SHIFTS, transformed, values
from validation.mosaix_coarse_metrics import association
from validation.mosaix_references import DATA, closure
from validation.mosaix_robustness import overlay
from validation.mosaix_sync import read_parents


def parent_events():
    root = DATA/'sync'
    for mode in ('hit','periodic'):
        manifest = read(root/mode/'manifest.json')
        if digest(root/mode/'windows.jsonl') != manifest['windows_sha256']:
            raise ValueError('Parent audit mismatch')
    if read(root/'hit/manifest.json')['stream_sha256'] != manifest['stream_sha256']:
        raise ValueError('Different synchronizations')
    data = read_parents(root/'hit/windows.jsonl',7200)
    return [data[i] for i in range(4800)]


def inputs():
    data = parent_events()
    root = DATA/'sync'
    primary = read(root/'primary.json')
    if digest(root/'events.edm4hep.root') != primary['sha256']:
        raise ValueError('Different truth sample')
    return data, list(map(set,primary['events']))


def fit_one(p, layer, v):
    moved = transformed(p, v)
    start = perf_counter()
    fit, used = estimate(moved,v[:2])
    elapsed = perf_counter()-start
    state = np.zeros((6,3))
    state[layer] = v+values(fit)
    c = closure(state)
    return dict(injection=(1000*v).tolist(), fit=fit, seconds=elapsed,
                closure=c['absolute'][layer], edge_um=c['edge_um'][layer]), used


def study(data, truth, fixed, count=1000):
    refs, pairs = reference_pairs(data,dict(fixed_layers=list(fixed)))
    row = dict(fixed=fixed, references=len(refs), count=count, layers={})
    if len(refs)<count:
        return dict(row,rejected='incomplete')
    n = int(refs[count-1,0]+1)
    row['particles'] = n
    for i,p in pairs.items():
        part = p.subset(p.window<count)
        try:
            r, used = fit_one(part,i,np.array([10.,-10.,.005]))
            r['association'] = association(truth[:n], refs, part, i, used, fixed)
            r['extrapolated'] = not fixed[0]<i<fixed[1]
            row['layers'][i] = r
        except ValueError as exc:
            row['rejected'] = str(exc)
    row['quality'] = reference_quality(refs[:count],fixed,{i:r['fit'] for i,r in row['layers'].items()})
    return row


def compare(root):
    data, truth = inputs()
    results = [study(data,truth,pair) for pair in combinations(range(6),2)]
    for n in (100,250,500,2000,3000):
        results.append(study(data,truth,(1,4),n))
    for noise,loss in ((.2,0),(0,.2),(.2,.2)):
        events,_ = overlay(data,0,noise,loss,423)
        results.append(dict(study(events,truth,(1,4)),noise=noise,loss=loss))
    for stride in (10,2,1):
        events = [dict(hits=[dict(h,start=[h['start'][0]+h['duration'][0],h['start'][1]])
                             if h['layer']==1 and j%stride==0 else h for h in e['hits']])
                  for j,e in enumerate(data)]
        results.append(dict(study(events,truth,(1,4)),slip_stride=stride))
    write_json(root/'comparison.json',results)


def grid(root):
    data, truth = inputs()
    for layer in range(6):
        fixed = [1,5] if layer==0 else [0,4] if layer==5 else [0,5]
        refs, pairs = reference_pairs(data,dict(fixed_layers=fixed,target_layers=[layer]))
        p = pairs[layer]
        p = p.subset(p.window<1000)
        n = int(refs[999,0])+1
        rows = []
        for move in product(SHIFTS,SHIFTS,ANGLES):
            r, used = fit_one(p,layer,.001*np.array(move))
            r['wrong'] = sum(not {refs[j,1],refs[j,2],cell} <= truth[refs[j,0]]
                             for j,cell in zip(p.window[used],p.cell[used]))
            rows.append(r)
        write_json(root/f'grid{layer}.json',dict(fixed=fixed,layer=layer,particles=n,cases=rows))
        print(layer, n, len(rows), max(r['edge_um'] for r in rows),flush=True)


def extreme(root):
    from validation.mosaix_references import run, samples
    from validation.check_mosaix_integrated import coarse_gate, CONFIG
    sample = samples()[42]
    limits = read(CONFIG/'mosaix_lifecycle.json')
    for layer in (0,5,1,2,3,4):
        grid = read(root/f'grid{layer}.json')
        row, = [r for r in grid['cases'] if r['injection']==[10000.,-10000.,5.]]
        folder = root/'extreme'/str(layer)
        folder.mkdir(parents=True,exist_ok=True)
        config = folder/'alignment.json'
        if not config.exists():
            write_json(config,dict(schema='mosaix-layer-rigid-v1',mode='yzrx',
                       fixed_layers=grid['fixed'],target_layers=[layer]))
        results = []
        for key in ('injection','closure'):
            state = np.zeros((6,3))
            state[layer] = np.array(row[key])/1000
            results.append(run(folder,sample,state,config))
        write_json(folder/'comparison.json',dict(before=results[0],trial=results[1],
                   eligible=coarse_gate(*results,limits),fit=row['fit']))
        print(layer,results[1]['efficiency'],flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--extreme',action='store_true')
    args = parser.parse_args()
    if args.extreme:
        extreme(args.root.resolve())
    else:
        compare(args.root)
        grid(args.root)

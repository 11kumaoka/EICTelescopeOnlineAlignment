"""Independent Coarse batches and paired gated vs forced reference changes."""
import argparse
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import settings, layer_sets
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import reference_pairs, estimate, reference_quality
from calibration.alignment.mosaix_holdout import frames
from geometry.mosaix import Geometry, encode
from research_common import write_json
from validation.check_mosaix_coarse import transformed, values
from validation.check_mosaix_integrated import CONFIG, samples, coarse_gate, verify_output
from validation.mosaix_reference_stages import propose
from validation.mosaix_references import CONFIGS, closure, run


def events(pool, runs):
    geo = Geometry()
    rows = []
    for key in runs:
        for _,tf,layers in frames(Path(pool[key]['path'])):
            hits = [dict(layer=i,cell=encode(i,*pixel),xyz=geo.pixel_global(i,*pixel),
                         start=[0,1],duration=[1,20000])
                    for i,layer in enumerate(layers) for pixel in layer]
            rows.append(dict(run=key,tf=tf,hits=hits))
    return rows


def precision(root,pool):
    data = events(pool,range(50,60))
    results = []
    for cfg in CONFIGS[:2]:
        identity = settings(cfg)
        fixed, targets = layer_sets(identity)
        refs,pairs = reference_pairs(data,identity)
        for n in (500,1000,1500,2000,3000):
            rows = []
            for start in range(0,len(refs)-n+1,n):
                state = np.zeros((6,3))
                fits = {}
                for i in targets:
                    p = pairs[i]
                    v = np.array([10.,-10.,.005])*(-1)**i
                    part = transformed(p.subset((p.window>=start)&(p.window<start+n)),v)
                    fits[i],_ = estimate(part,v[:2])
                    state[i] = v+values(fits[i])
                first = int(refs[start-1,0])+1 if start else 0
                stop = int(refs[start+n-1,0])+1
                rows.append(dict(first=first,stop=stop,fit=fits,closure=closure(state),
                                 checks=reference_quality(refs[start:start+n],fixed,fits)))
            edges = [max(r['closure']['edge_um']) for r in rows]
            result = dict(fixed=fixed,n=n,batches=len(rows),median=float(np.median(edges)),
                          worst=max(edges),below3=sum(e<=3 for e in edges),rows=rows)
            results.append(result)
            print(fixed,n,len(rows),round(result['median'],3),round(max(edges),3),result['below3'],flush=True)
    write_json(root/'coarse.json',results)


def drift(root,pool):
    data = events(pool,range(50,55))
    limits = read(CONFIG/'mosaix_lifecycle.json')
    state = np.array([[0.,0,0],[5,5,-.005],[10,-10,.005],[-10,10,.005],[-5,-5,-.005],[0,0,0]])
    forced = state.copy()
    start = version = 0
    results = []
    for j,holdout in enumerate((55,56,57,58,59,43,44)):
        cfg = CONFIGS[j%2]
        identity = settings(cfg)
        window = data[start:start+1700]
        trial,n,fit,checks = propose(window,state,identity)
        forced,m,_,_ = propose(window,forced,identity)
        if n!=m:
            raise ValueError('Different exposure for forced control')
        folder = root/f'step{j}'
        before,after = [run(folder,pool[holdout],pose,cfg) for pose in (state,trial)]
        checks['holdout'] = coarse_gate(before,after,limits)
        accepted = all(checks.values())
        if accepted:
            version += 1
            state = trial
        result = dict(version=version,first=start,stop=start+n,checks=checks,accepted=accepted,
                      fit=fit,before=before,after=after,final=closure(state),forced=closure(forced))
        write_json(folder/'decision.json',result)
        results.append(result)
        print(j,accepted,max(result['final']['edge_um']),max(result['forced']['edge_um']),flush=True)
        start += n
    write_json(root/'drift.json',dict(steps=results,podio=verify_output(root,'reconstructed.root')))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir()
    pool = samples()
    precision(root,pool)
    drift(root,pool)

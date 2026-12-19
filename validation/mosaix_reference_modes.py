"""All-six diagnostic from one sealed batch's ACTS equations, never a Pede input."""
import argparse
import json
from pathlib import Path

import numpy as np

from calibration.reconstruction.mosaix import reconstruct
from research_common import write_json
from validation.mosaix_references import CONFIGS, DATA, closure, samples
from validation.check_mosaix_integrated import BUILD, injected, geometry, check_surfaces


def normal(folder):
    info = np.zeros((18,18))
    rhs = np.zeros(18)
    seen = set()
    with (folder/'events.jsonl').open() as src:
        for event in map(json.loads,src):
            for track in event['tracks']:
                if track.get('batch_sequence') != 0:
                    continue
                seen.add(track['batch_record'])
                a,b,r = np.zeros((12,4)),np.zeros((12,18)),np.zeros(12)
                for eq in track['equations']:
                    i = eq['layer']
                    rows = slice(2*i,2*i+2)
                    w = np.linalg.inv(np.linalg.cholesky(eq['covariance']))
                    a[rows] = w @ eq['local']
                    b[rows,3*i:3*i+3] = w @ np.array(eq['global'])[:,1:4]
                    r[rows] = w @ (np.ravel(eq['measurement'])-np.ravel(eq['prediction']))
                q,_ = np.linalg.qr(a)
                design = b-q@(q.T@b)
                info += design.T@design
                rhs += design.T@r
    if seen!=set(range(1000)):
        raise ValueError('Incomplete diagnostic')
    return info,rhs


def spectrum(info):
    scale = np.sqrt(info.diagonal())
    vals,vecs = np.linalg.eigh(info/np.outer(scale,scale))
    keep = vals>vals[-1]*1e-10
    return dict(rank=int(keep.sum()),eigenvalues=vals.tolist(),eigenvectors=vecs.T.tolist(),
                condition=float(vals[-1]/vals[0]) if keep.all() else None,
                observable_condition=float(vals[-1]/vals[keep][0]))


def diagnostic(info,rhs,state):
    # Remove the two offsets and slopes plus the common infinitesimal Rx.
    gauge = np.zeros((18,5))
    for i in range(6):
        gauge[3*i:3*i+3,:3] = np.eye(3)
        gauge[3*i:3*i+2,3:] = (i-2.5)*np.eye(2)
        gauge[3*i:3*i+2,2] = [-state[i,1],state[i,0]]
    q = np.linalg.qr(gauge,mode='complete')[0][:,5:]
    results = dict(free=spectrum(info),labels=[800002+i*100+j for i in range(6) for j in range(3)])
    for name,basis in [('minimal',q),('outer',np.eye(18)[:,3:15]),
                       ('inner',np.eye(18)[:,np.repeat([True,False,True,True,False,True],3)])]:
        h = basis.T@info@basis
        cov = basis@np.linalg.inv(h)@basis.T
        sigma = np.sqrt(cov.diagonal())
        denom = np.outer(sigma,sigma)
        change = (cov@rhs).reshape(6,3)
        results[name] = dict(spectrum=spectrum(h),errors=sigma.tolist(),basis=basis.tolist(),
            correlation=np.divide(cov,denom,out=np.zeros_like(cov),where=denom>0).tolist(),
            correction=change.tolist(),closure=closure(state+change))
    return results


def test(root, sample):
    state = np.zeros((6,3))
    state[0] = [.003,-.003,.00015]
    state[5] = -state[0]
    config = injected(dict(enumerate(state)))
    folder = root/str(sample['run'])
    if not folder.exists():
        folder.mkdir(parents=True)
        geometry(config).write_xml(folder/'reconstruction.xml',acts_metadata=True)
        reconstruct(BUILD,DATA/'libalgorithms_tracking.so',folder,Path(sample['path']),sample['count'],15,
                    mxtf=sample['run']==42, extra=['-PMosaixMille:versioned=1','-PMosaixMille:diagnostics=1',
                    '-PMosaixMille:acceptedTracksPerBatch=1000',f'-PMosaixSplitting:alignmentConfig={CONFIGS[1]}'])
    check_surfaces(folder/'mille',0,config)
    report = diagnostic(*normal(folder/'mille'),state)
    write_json(folder/'modes.json',report)
    print(sample['run'],report['free']['rank'],report['free']['eigenvalues'][:7],flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    pool = samples()
    for key in (42,60):
        test(args.root.resolve(),pool[key])

"""Measured pair screening, frozen choice and independent Coarse check."""
import argparse
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import reference_pairs, estimate, reference_quality
from geometry.mosaix import Geometry, encode
from research_common import write_json
from validation.mosaix_measured_quality import address, periodic, STRIDE, PAIRS


def arrays(root,mode,mask,*,calibration=None):
    offsets = calibration if calibration is not None else read(root/'timing.json')['modes']['True-3000']['offsets']
    origin = np.load(root/'l0.npz')['ticks'][:,0]
    geo = Geometry()
    result = []
    for i in range(6):
        d = np.load(root/f'l{i}.npz')
        if mode=='hit':
            if not mask or offsets is None:
                raise ValueError('No accepted calibration')
            keep,k = periodic(d['w']-offsets[str(i)],origin)
            p = d['p'][keep]
        else:
            k,p = d['periodic'],d['px']
        if mask:
            keep = ~d['mask'][p]
            k,p = k[keep],p[keep]
        # Vectorize the same logical GTA -> Tile convention as the parent audit.
        ids,inv = np.unique(p,return_inverse=True)
        hit = [dict(layer=i,cell=encode(i,*address(v)),xyz=geo.pixel_global(i,*address(v)),
                    start=[0,1],duration=[1,20000]) for v in ids]
        result.append((k,np.array(hit,dtype=object)[inv]))
    return result


def screen(data,a,b,lo,hi):
    # Count exact co-occupancies and estimate accidentals by shifting whole TFs.
    def occupied(i):
        k = data[i][0]
        return np.unique(k[(k>=lo*STRIDE)&(k<hi*STRIDE)],return_counts=True)
    x,nx = occupied(a)
    y,ny = occupied(b)
    common = np.intersect1d(x,y,assume_unique=True)
    singles = np.intersect1d(x[nx==1],y[ny==1],assume_unique=True)
    side = [np.intersect1d(x,(y+j*STRIDE-lo*STRIDE)%((hi-lo)*STRIDE)+lo*STRIDE,
                           assume_unique=True).size for j in range(-10,11) if j]
    return singles,dict(coincident=len(common),background=float(np.mean(side)),
        excess=float(len(common)-np.mean(side)),single=len(singles),distance_mm=50*(b-a))


def correlate(data,fixed,lo,hi):
    a,b = fixed
    keys,score = screen(data,a,b,lo,hi)
    # Preselect windows with one hit on both references. One event per exact
    # rational window is equivalent to grouping within TF, including 13th slots.
    events = [dict(hits=[]) for _ in keys]
    for k,hits in data:
        left,right = np.searchsorted(k,keys),np.searchsorted(k,keys,side='right')
        for j in np.flatnonzero(right>left):
            events[j]['hits'].extend(hits[left[j]:right[j]])
    refs,pairs = reference_pairs(events,dict(fixed_layers=list(fixed)))
    score.update(references=len(refs),per_tf=len(refs)/(hi-lo),targets={})
    for i,p in pairs.items():
        residual = p.measured-p.predicted
        hist = np.histogram2d(*residual.T,bins=300,range=[(-15.,15.)]*2)[0]
        j = np.unravel_index(hist.argmax(),hist.shape)
        center = (np.array(j)+.5)*.1-15.
        distance = np.linalg.norm(residual-center,axis=1)
        row = dict(exterior=not a<i<b,peak=center.tolist(),near=int((distance<.25).sum()),
                   candidates=len(distance),peak_bin=int(hist.max()))
        score['targets'][i] = row
        try:
            fit,_ = estimate(p,np.zeros(2))
            row['fit'] = fit
        except ValueError as error:
            row['rejected'] = str(error)
    fits = {i:r['fit'] for i,r in score['targets'].items() if 'fit' in r}
    score['quality'] = dict(reference_quality(refs,fixed,fits),all_layers=len(fits)==4)
    return score,refs,pairs


def survey(root):
    for mode,mask in [('hit',True),('periodic',True),('periodic',False)]:
        data = arrays(root,mode,mask)
        rows = {}
        for fixed in PAIRS:
            key = '%d-%d'%fixed
            row,_,_ = correlate(data,fixed,12000,26000)
            rows[key] = row
            print(mode,mask,key,row['references'],round(row['excess']),
                  [(i,r['near'],r.get('fit',{}).get('matched',0)) for i,r in row['targets'].items()],flush=True)
        write_json(root/f'{mode}-{mask}.json',rows)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    survey(parser.parse_args().root)

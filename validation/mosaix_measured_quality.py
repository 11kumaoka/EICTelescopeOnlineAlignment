"""Measured-only split-sample diagnostics. Does not edit MXCR, alignment or channel masks."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_approval import read
from mosaixReplayer.hit_time import CalibrationConfig, estimate as synchronize
from research_common import write_json
from validation.mosaix_stream import wire_lines

PAIRS = list(combinations(range(6),2))
# Use unused key slots for occasional 13-window intervals.
STRIDE = 16


def periodic(windows, triggers):
    tf = np.searchsorted(triggers,windows,side='right')-1
    keep = (tf>=0)&(tf<len(triggers)-1)
    local = windows[keep]-triggers[tf[keep]]
    if np.any(local>=STRIDE):
        raise ValueError('Unexpected trigger interval')
    return keep,STRIDE*tf[keep]+local


def load(root,i):
    path = root/f'p{i}.jsonl'
    raw = path.read_text().replace('[','').replace(']\n',',')
    w,t,x,y = np.fromstring(raw.rstrip(','),dtype=np.int64,sep=',').reshape(-1,4).T
    pixel = (t*156+x)*444+y
    keys = np.unique(w*1000000+pixel)
    return (*divmod(keys,1000000),read(root/f'p{i}.json'))


def address(k):
    t,y = divmod(int(k),444)
    return (*divmod(t,156),y)


def occupancy(root,out):
    report = []
    for i in range(6):
        w,p,meta = load(root,i)
        if meta['anchors'][-1]<780000 or len(meta['triggers'])<52001:
            raise ValueError('Short measured sample')
        ticks = np.array(meta['triggers'])
        keep,key = periodic(w,ticks[:,0])
        if ticks[0,0]<100000:
            raise ValueError('Mask training overlaps triggers')
        freq = np.bincount(p[w<100000],minlength=12*156*444)
        hot = freq>=10
        active = np.unique(p)
        if not set((active//(156*444)).tolist())<=set(meta['active']):
            raise ValueError('Inactive GTA')
        counts = np.bincount(p,minlength=len(freq))
        timeline = []
        for a in range(0,780000,20000):
            lo,hi = np.searchsorted(w,[a,a+20000])
            ids = p[lo:hi]
            timeline.append(dict(start=a,hits=len(ids),occupied=len(np.unique(w[lo:hi])),
                retained=int((~hot[ids]).sum()),tiles=np.bincount(ids//(156*444),minlength=12).tolist()))
        with (out/f'pixels{i}.csv').open('x') as dst:
            print('gta,column,row,training_windows,occupied_windows,mask',file=dst)
            for k in active:
                print(*address(k),freq[k],counts[k],int(hot[k]),sep=',',file=dst)
        k = counts.argmax()
        report.append(dict(layer=i,distinct=len(active),mask=int(hot.sum()),top=address(k),
            top_count=int(counts[k]),hits=len(p),retained=int((~hot[p]).sum()),timeline=timeline,
            active=meta['active'],stats=meta['stats'],triggers=len(ticks),
            intervals=dict(Counter(map(str,np.diff(ticks[:,0]))))))
        np.savez(out/f'l{i}.npz',w=w,p=p,mask=hot,periodic=key,px=p[keep],ticks=ticks)
        print(i,len(p),len(active),int(hot.sum()),report[-1]['retained'],flush=True)
    write_json(out/'occupancy.json',report)


def compare_wire(out):
    original = Path('result/sync/real/periodic')
    raw = Counter()
    for i in range(6):
        with np.load(out/f'l{i}.npz') as data:
            key = data['periodic']
            raw.update((int(k)//STRIDE,i,*address(p),int(k)%STRIDE)
                       for k,p in zip(key[key<1000*STRIDE],data['px'][key<1000*STRIDE]))
    expected = Counter((r['timeframe_id'],*h) for r in map(json.loads, wire_lines(original)) for h in r['hits'])
    return dict(expected=sum(expected.values()),extra=sum((raw-expected).values()),
                missing=sum((expected-raw).values()))


def timing(out):
    report = dict(wire=compare_wire(out),modes={})
    for masked in (False,True):
        samples = {}
        for i in range(6):
            data = np.load(out/f'l{i}.npz')
            w,p = data['w'],data['p']
            keep = (w>=130000)&(w<260000)
            if masked:
                keep &= ~data['mask'][p]
            rows = samples[i] = defaultdict(set)
            for key,cell in zip(w[keep].tolist(),p[keep].tolist()):
                rows[key].add(cell)
        for ms in (100,700,3000):
            result = synchronize(samples,CalibrationConfig(calibration_ms=ms,phase_tolerance=.25),start=130000)
            for phase in result['phases'].values():
                for score in phase['pairs'].values():
                    del score['counts']
            report['modes'][f'{masked}-{ms}'] = result
            print(masked,ms,result['status'],len(result['failed_pairs']),flush=True)
    write_json(out/'timing.json',report)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    out = args.root/'measured'
    out.mkdir()
    occupancy(args.root/'all',out)
    timing(out)

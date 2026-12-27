"""Exploratory timing and parity contrasts, never exported as a new geometry."""
import argparse
from collections import defaultdict
from pathlib import Path

import numpy as np

from geometry.mosaix import Geometry, decode
from mosaixReplayer.hit_time import CalibrationConfig, estimate
from research_common import write_json
from validation.mosaix_measured_pairs import arrays, correlate
from validation.mosaix_measured_holdout import peaks


def timing(root):
    results = []
    for start in (130000,280000,440000,600000):
        samples,steps = {},[]
        for layer in range(6):
            d = np.load(root/f'l{layer}.npz')
            ticks = d['ticks']
            steps.append(ticks[:,0]+ticks[:,1]/2000)
            w,p = d['w'],d['p']
            use = (w>=start)&(w<start+130000)&~d['mask'][p]
            rows = samples[layer] = defaultdict(set)
            for t,cell in zip(w[use].tolist(),p[use].tolist()):
                rows[t].add(cell)
        cfg = CalibrationConfig(calibration_ms=3000,phase_tolerance=.25)
        result = estimate(samples,cfg,start=start)
        for phase in result['phases'].values():
            for s in phase['pairs'].values():
                del s['counts']
            a,b = phase['interval']
            phase['trigger_deltas'] = [float(np.median((x-steps[0])[(steps[0]>=a)&(steps[0]<b)]))
                                       for x in steps]
        print(start,result['status'],len(result['failed_pairs']),result['offsets'],flush=True)
        results.append(result)
    write_json(root/'drift.json',results)


def uniform(data):
    """Historical helper name: toggle odd-tile column orientation in place."""
    geo = Geometry()
    for _,hits in data:
        unique = {h['cell']:h for h in hits}
        for cell,h in unique.items():
            layer,tile,_,_ = decode(cell)
            if tile%2:
                # The default geometry has common columns. Toggle only the
                # odd-tile column component for the historical parity contrast.
                pose = geo.tile_pose(layer, tile)
                column = np.asarray(pose.rotation)[:, 0]
                displacement = np.asarray(h['xyz']) - pose.translation
                h['xyz'] = np.asarray(h['xyz']) - 2 * (column @ displacement) * column


def parity(root):
    # Compare alternating column directions to one common orientation.
    # Neither convention is an assertion about measured wiring.
    results = []
    for alternate in (True,False):
        data = arrays(root,'periodic',True)
        if alternate:
            uniform(data)
        for a,b in [(3,5),(0,2),(0,5),(1,4)]:
            for lo,hi in ((26000,39000),(39010,52000),(52010,52922)):
                score,refs,pairs = correlate(data,(a,b),lo,hi)
                for i,p in pairs.items():
                    top = peaks(p)
                    parity = np.array([decode(int(cell))[1]%2 for cell in p.cell])
                    for peak in top:
                        near = np.linalg.norm(p.measured-p.predicted-peak['center'],axis=1)<.15
                        peak['even_odd'] = np.bincount(parity[near],minlength=2).tolist()
                    score['targets'][i]['peaks'] = top
                results.append(dict(alternate=alternate,fixed=[a,b],interval=[lo,hi],score=score))
    write_json(root/'parity.json',results)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    timing(args.root)
    parity(args.root)

"""Freeze temporal reference ranking on the screen interval. No application."""
from collections import Counter
from pathlib import Path
import argparse

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import estimate, reference_quality, rotation
from geometry.mosaix import decode
from research_common import write_json
from validation.mosaix_measured_pairs import arrays, correlate


def peaks(p):
    residual = p.measured-p.predicted
    h = np.histogram2d(*residual.T,bins=300,range=[(-15,15)]*2)[0]
    # Same integrated peak and exclusion as Coarse. Only for diagnosis.
    score = sum(h[i:i+298,j:j+298] for i in range(3) for j in range(3))
    result = []
    for _ in range(3):
        i,j = np.unravel_index(score.argmax(),score.shape)
        center = (np.array([i,j])+1.5)*.1-15
        ids = np.linalg.norm(residual-center,axis=1)<.15
        tiles = Counter(decode(int(c))[1] for c in p.cell[ids])
        result.append(dict(center=center.tolist(),score=int(score[i,j]),tiles=tiles.most_common(5)))
        score[max(0,i-4):i+5,max(0,j-4):j+5] = 0
    return result


def score_holdout(p,fit):
    delta = np.array(fit['translation_mm'][1:])
    moved = p.measured@rotation(fit['rotation_vector_rad'][0]).T+delta
    def metrics(points):
        d = np.linalg.norm(points-p.predicted,axis=1)
        use = d<.08
        return dict(references=int(np.unique(p.window[use]).size),
                    median_um=float(np.median(d[use])*1000) if use.any() else None)
    return dict(before=metrics(p.measured),after=metrics(moved))


def evaluate(root):
    screen = read(root/'hit-True.json')
    ranking = sorted((k for k,r in screen.items() if r['distance_mm']>=100 and r['references']>=1000),
                     key=lambda k:-screen[k]['excess'])
    report = dict(rank_by_excess=ranking,applied=False,modes={})
    for mode in ('hit','periodic'):
        data = arrays(root,mode,True)
        rows = report['modes'][mode] = {}
        for key in ranking:
            fixed = tuple(map(int,key.split('-')))
            train,refs,pairs = correlate(data,fixed,26000,39000)
            validation,_,held = correlate(data,fixed,39010,52000)
            row = rows[key] = dict(train=train,holdout=validation,targets={})
            fits = {}
            for i,p in pairs.items():
                if i not in held:
                    continue
                h = held[i]
                top = peaks(p)
                near = np.linalg.norm(h.measured-h.predicted-top[0]['center'],axis=1)<.15
                target = row['targets'][i] = dict(train_peaks=top,holdout_peaks=peaks(h),
                    holdout_near_train_peak=int(np.unique(h.window[near]).size))
                if len(refs)<1000:
                    continue
                try:
                    fit,_ = estimate(p.subset(p.window<1000),np.zeros(2))
                except ValueError as error:
                    target['rejected'] = str(error)
                else:
                    fits[i] = target['proposal'] = fit
                    target['trial'] = score_holdout(h,fit)
            row['checks'] = dict(reference_quality(refs[:1000],fixed,fits),all_layers=len(fits)==4)
            print(mode,key,len(refs),validation['references'],row['checks'],flush=True)
    write_json(root/'holdout.json',report)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    evaluate(parser.parse_args().root)

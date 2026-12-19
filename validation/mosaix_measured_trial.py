"""Follow-up tests of observed odd/even splitting and time-dependent L4 alignment."""
from pathlib import Path
import argparse

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import estimate,reference_quality
from research_common import write_json
from validation.mosaix_measured_pairs import arrays,correlate
from validation.mosaix_measured_diagnostics import uniform
from validation.mosaix_measured_holdout import score_holdout,peaks


def test(root):
    calibration = read(root/'drift.json')[2]
    if calibration['status']!='synchronized' or calibration['phases']['validation']['support'][1]>=589000:
        raise ValueError('Incomplete or overlapping calibration')
    results = {}
    for mode in ('periodic','hit','refreshed'):
        data = arrays(root,'periodic' if mode=='periodic' else 'hit',True,
                      calibration=calibration['offsets'] if mode=='refreshed' else None)
        rows = results[mode] = {}
        if mode!='refreshed':
            uniform_train = {}
        else:
            uniform_train = results['hit']
        _,_,nominal = correlate(data,(3,5),39010,52000)
        rows['nominal'] = peaks(nominal[4])
        uniform(data)
        for fixed,i in (((3,5),4),((0,2),1)):
            if mode!='refreshed':
                _,refs,pairs = correlate(data,fixed,26000,39000)
                row = dict(training=len(refs))
                for n in (1000,len(refs)):
                    if n<1000:
                        continue
                    p = pairs[i]
                    try:
                        fit,_ = estimate(p.subset(p.window<n),np.zeros(2))
                    except ValueError as exc:
                        row[str(n)] = dict(rejected=str(exc))
                    else:
                        row[str(n)] = dict(fit=fit,checks=reference_quality(refs[:n],fixed,{i:fit}))
            else:
                row = {k:{'fit':v['fit']} for k,v in uniform_train[str(i)].items()
                       if isinstance(v,dict) and 'fit' in v}
            for lo,hi in ((39010,52000),(52010,52922)):
                _,refs,held = correlate(data,fixed,lo,hi)
                for record in row.values():
                    if isinstance(record,dict) and 'fit' in record:
                        record[str(lo)] = dict(total=len(refs),**score_holdout(held[i],record['fit']))
            rows[str(i)] = row
        print(mode,rows['nominal'][0]['score'],flush=True)
    write_json(root/'trial.json',results)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    test(parser.parse_args().root)

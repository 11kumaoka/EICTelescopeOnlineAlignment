"""Post-fit Geant4 assessment only. Never consumed by the alignment code."""
import argparse
from itertools import combinations, islice
from pathlib import Path

import numpy as np

from geometry.mosaix import Geometry, decode
from research_common import write_json


def residuals(folder):
    geo = Geometry()
    points, pixels = [], []
    from podio import reading
    reader = reading.get_reader(str(folder/'events.edm4hep.root'))
    for event in islice(reader.get('events'),7200):
        primary, = [p for p in event.get('MCParticles') if p.getGeneratorStatus()==1]
        hits = []
        for hit in event.get('MosaixHits'):
            p = hit.getParticle()
            if p.isAvailable() and p.getObjectID().index==primary.getObjectID().index:
                x = hit.getPosition()
                hits.append(dict(cell_id=int(hit.getCellID()),position_mm=[x.x,x.y,x.z]))
        if len(hits)!=6 or len({decode(h['cell_id'])[0] for h in hits})!=6:
            continue
        hits.sort(key=lambda h:decode(h['cell_id'])[0])
        points.append([h['position_mm'][1:] for h in hits])
        pixels.append([geo.pixel_global(*decode(h['cell_id']))[1:] for h in hits])
    data = np.array(points)
    result = []
    x = np.array(geo.config['layer_x_mm'])
    for a,b in combinations(range(6),2):
        w = ((x-x[a])/(x[b]-x[a]))[:,None]
        def rms(y,robust=False):
            r = y-y[:,a,None,:]-w*(y[:,b,None,:]-y[:,a,None,:])
            if robust:
                return (1000*np.quantile(abs(r),.6827,axis=0)).tolist()
            return (1000*np.sqrt(np.mean(r**2,axis=0))).tolist()
        result.append(dict(fixed=[a,b],count=len(points),transport_um=rms(data),core_um=rms(data,True),
                           pixel_um=rms(pixels-data),combined_um=rms(np.array(pixels))))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    write_json(args.output,{2:residuals(Path('result/sync')),20:residuals(Path('result/positive/sim'))})

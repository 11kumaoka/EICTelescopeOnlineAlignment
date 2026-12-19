"""Diagnostic projection of Geant4 and pixel contributions to zero-injection residuals."""
import argparse
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_approval import read
from geometry.mosaix import Geometry, decode
from research_common import write_json
from validation.mosaix_efficiencies import denominator


def decompose(root):
    inputs = root/'inputs'
    truth = denominator(inputs)
    sim = read(inputs/'simulation_qa.json')['event_details']
    events = read(root/'standard/Y0/mille/v0-batch-0.complete.json')['events']
    result = projection(sim, truth, events)
    print(result)
    write_json(root/'warning.json', result)


def projection(sim, truth, events):
    geo = Geometry()
    scale = np.asarray(geo.config['pixel_pitch_mm'])/np.sqrt(12)
    design = np.array([[1., x] for x in geo.config['layer_x_mm']])
    projector = np.eye(6) - design @ np.linalg.pinv(design)
    contributions = []
    for event in events:
        tf = event['tf_id']
        if tf not in truth:
            continue
        hits = sim[tf]['hits']['MosaixHits']
        if len(hits) != 6 or {h['cell_id'] for h in hits} != truth[tf]:
            continue
        hits.sort(key=lambda h: decode(h['cell_id'])[0])
        points = np.array([h['position_mm'][1:] for h in hits])
        pixels = np.array([geo.pixel_global(*decode(h['cell_id']))[1:] for h in hits])
        transported = projector @ points / scale
        quantized = projector @ (pixels-points) / scale
        contributions.append([np.sum(transported**2), np.sum(quantized**2),
                              2*np.sum(transported*quantized), np.sum((transported+quantized)**2)])
    terms = np.mean(contributions, axis=0)/8
    return dict(n=len(contributions), transport=terms[0], pixel=terms[1], cross=terms[2], total=terms[3])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    decompose(parser.parse_args().root)

"""Isolated Run 93 regression for an internal outlier in the native Mille pipeline."""
import json
import os
from pathlib import Path
import shutil
from unittest.mock import patch

import numpy as np

from calibration.alignment.mille import records
from calibration.alignment.mosaix import check_measurement_layers, model, settings

# Run 93, TF 56138, event 1. Keep just the nine pixels associated with
# the unique resolved track, including both pixels of its L2 outlier.
PIXELS = [361881143476425, 295773006858441, 295777301825737, 236811687432393,
          237911199060169, 172090833639625, 92535137640649, 92539432607945, 39625435523273]
USED = [0, 1, 3, 4, 5]


def check_reference(report):
    """Independently fit the five measured positions in global coordinates."""
    equations = report['equations']
    if [eq['layer'] for eq in equations] != USED:
        raise ValueError('Expected exactly five native equations excluding L2')
    points = []
    for eq in equations:
        u, v = np.asarray(eq['measurement']).reshape(2)
        points.append((np.asarray(eq['transform']) @ [u, v, 0., 1.])[:3])
    points = np.array(points)
    offset, slope = np.linalg.lstsq(np.c_[np.ones(5), points[:, 0]], points[:, 1:], rcond=None)[0]
    origin, direction = np.r_[0., offset], np.r_[1., slope]
    direction /= np.linalg.norm(direction)
    # Intersect the fitted line with the L0 plane in its own local coordinates.
    inverse = np.linalg.inv(equations[0]['transform'])
    start, ray = inverse @ np.r_[origin, 1.], inverse @ np.r_[direction, 0.]
    local = start - ray * (start[2] / ray[2])
    expected = [*local[:2], np.arctan2(direction[1], direction[0]), np.arccos(direction[2])]
    if not np.allclose(np.asarray(report['reference']).reshape(4), expected, rtol=0., atol=1e-8):
        raise ValueError('Mille reference differs from the independent five-point fit')


def verify(dest, batch_size=50):
    row, = map(json.loads, (dest/'tracks.jsonl').read_text().splitlines())
    track, = row['resolvedTracks']
    if (row['measurements'] != 6 or row['alignmentDecisions'] != ['accepted']
            or row['alignmentTracks'] != [track] or track['measurements'] != 5
            or track['outliers'] != 1 or sorted(track['hitIndices'] + track['outlierIndices']) != list(range(6))
            or len(track['outlierIndices']) != 1):
        raise ValueError(f'Expected five measurements and one associated outlier in {dest}')
    folder = dest/'mille'
    event, = map(json.loads, (folder/'events.jsonl').read_text().splitlines())
    report, = event['tracks']
    doc = json.loads((folder/'v0-batch-0.incomplete.json').read_text())
    entry, = doc['events']
    block, = records(folder/'v0-batch-0.incomplete.mille.dat')
    if (doc['pede_eligible'] is not False or doc['batch_size'] != batch_size
            or any(doc['identity'].get(k) != v for k, v in settings(dest/'alignment.json').items())
            or any(r['used_layers'] != USED or r['excluded_layers'] != [2] for r in (entry, report))
            or sorted(eq['source'] for eq in report['equations']) != sorted(s['measurement'] for s in track['states'])):
        raise ValueError(f'Inconsistent five-point provenance in {dest}')
    check_measurement_layers(entry, block, model(doc['identity']))
    check_reference(report)
    return dict(source_tf=56138, source_event=1, used_layers=USED, excluded_layers=[2],
                outlier_chi2=track['outlierChi2'], mille_rows=len(block))


def probe(folder, original, batch_size):
    """Replay one isolated association with the original geometry and forward CKF."""
    from calibration.reconstruction.mosaix import reconstruct
    from validation.check_mosaix_closure import frame

    dest = (folder/'five-point-probe').resolve()
    dest.mkdir()
    shutil.copyfile(original/'geometry.xml', dest/'reconstruction.xml')
    # Collapse windows 9 and 10 into one nominal time, removing unrelated hits.
    payload = frame(0, [dict(cell_id=i) for i in PIXELS])
    stream = dest/'input.jsonl'
    stream.write_text(json.dumps(payload, separators=(',', ':')) + '\nEOS 1\n')
    config = json.loads(Path('calibration/alignment/config/mosaix_all_rigid.json').read_text())
    config['max_outliers'] = 1
    path = dest/'alignment.json'
    path.write_text(json.dumps(config))
    print('Checking isolated TF 56138: five good measurements with an L2 outlier...', flush=True)
    with patch.dict(os.environ, MOSAIX_RECOVERY_TRACKING='0'):
        reconstruct(Path('build/step1').resolve(), Path('result/libalgorithms_tracking.so').resolve(),
                    dest, stream, 1, 15, workers=1,
                    extra=['-PMosaixSplitting:MosaixHitReconstruction:enableClustering=1',
                           '-PMosaixTimeframeSplitter:event_identification=time',
                           '-PMosaixTimeframeSplitter:min_track_hits=3',
                           '-PMosaixTimeframeSplitter:search_time_ns=50000',
                           '-PMosaixMille:versioned=1', f'-PMosaixMille:acceptedTracksPerBatch={batch_size}',
                           '-PMosaixMille:diagnostics=1', f'-PMosaixSplitting:alignmentConfig={path}'])
    summary = verify(dest, batch_size)
    (dest/'probe-summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False))
    print('Isolated five-point refit verified:', summary, flush=True)

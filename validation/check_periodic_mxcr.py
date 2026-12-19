"""Replay complete periodic Geant4 windows through the measured MXCR decoder and TF builder."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
import json

from research_common import digest
from simulation.timeframe_response import SIGNAL_COLUMNS, WINDOW_COLUMNS, SUPPRESSED, EMITTED
from simulation.timeframe_root import read_columns

from geometry.mosaix import encode
from mosaixReplayer.mxcr_export import load_hits, response_plan
from mosaixReplayer.mxcr_measured import export, read_profile, response_pixels
from validation.check_readout_profile import build


def verify_digitization(root, src, count):
    # One primary per TF. Compare before thresholding so suppressed pixels are accounted for.
    qa = json.loads((root/'digi/digitization_qa.json').read_text())
    source = (root/'sim/events.edm4hep.root').resolve()
    if qa['input_sha256'][str(source)] != digest(source) or len(qa['events']) != count:
        raise ValueError('Digitization provenance or primary count mismatch')
    expected = Counter((i, hit['cell_id']) for i, e in enumerate(qa['events']) for hit in e['hits'])
    dispositions = Counter()
    for row in read_columns(src, SIGNAL_COLUMNS | WINDOW_COLUMNS):
        for idx, cell, disposition in zip(row['SignalWindow'], row['SignalCellID'],
                                          row['SignalDisposition'], strict=True):
            key = row['WindowIndex'][idx] // 12, cell
            if disposition not in (EMITTED, SUPPRESSED) or expected.pop(key, 0) != 1:
                raise ValueError(('Unexpected window signal', key))
            dispositions[disposition] += 1
    if expected:
        raise ValueError('Missing digitized cells')
    print('Digitization', qa['raw_tracker_hits'], 'emitted', dispositions[EMITTED],
          'suppressed', dispositions[SUPPRESSED], flush=True)


def convert(root):
    from geometry.mosaix import load_config
    config = root.parent/'geometry.json'
    planes = load_config(config).get('daq_planes', range(6)) if config.exists() else range(6)
    profile = read_profile(Path('mosaixReplayer/configs/mxcr_six_periodic.json'))
    src = root/'response/digitized_timeframes.root'
    _, _, plan = response_plan(src, root/'response/timing_config.json')
    count, remainder = divmod(plan.stop_ps, 600_000_000)
    if not count or remainder:
        raise ValueError('Expected whole 600 us timeframes')
    verify_digitization(root, src, count)
    output = root/'mxcr'
    expected = defaultdict(Counter)
    with closing(sqlite3.connect('')) as db:
        load_hits(db, src, plan)
        for layer, w, tile, x, y in db.execute('SELECT layer,window,tile,col,row FROM hits'):
            expected[w//12][w%12, encode(layer, tile, x, y)] += 1
        export(profile, output, count, response_pixels(db, plan, profile, count), daq_planes=planes)
    paths = {i: output/f'plane{planes[i]}.mxcr' for i in range(6)}
    build(paths, root/'built', profile, count=count, response_hits=expected)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    convert(parser.parse_args().root)

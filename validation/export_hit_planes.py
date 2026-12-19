"""Generate trigger-free zero-suppressed MXCR directly from six-plane Geant4 Response ROOT."""
import argparse
from contextlib import closing
from itertools import groupby
from pathlib import Path
import sqlite3

from mosaixReplayer.mxcr import HEARTBEAT_HEADER, gta_to_uta
from mosaixReplayer.mxcr_export import data_record, header, load_hits, response_plan
from mosaixReplayer.mxcr_measured import read_profile


def export(source, output):
    from geometry.mosaix import load_config
    config = source.parent.parent/'geometry.json'
    planes = load_config(config).get('daq_planes', range(6)) if config.exists() else range(6)
    profile = read_profile(Path('mosaixReplayer/configs/mxcr_six_periodic.json'))
    src = source/'digitized_timeframes.root'
    _, _, plan = response_plan(src, source/'timing_config.json')
    if plan.stop_ps != 7200 * 600_000_000:
        raise ValueError('Expected the 7200 TF simulation')
    output.mkdir()
    with closing(sqlite3.connect('')) as db:
        load_hits(db, src, plan)
        for i in range(6):
            metadata = dict(source=dict(chip_name=f'sim-plane{planes[i]}'),
                            tiles=['UTA[%d,%d,%d]' % gta_to_uta(g) for g in range(12)],
                            acquisition=dict(clock_hz=40000000, sync_interval_cycles=2000,
                                             zero_suppression=True))
            rows = db.execute('SELECT window,tile,col,row FROM hits WHERE layer=? ORDER BY window,tile,sequence', (i,))
            with (output/f'plane{planes[i]}.mxcr').open('xb') as stream:
                stream.write(header(metadata))
                anchor = 120
                for seq, ((window, tile), group) in enumerate(groupby(rows, lambda row: row[:2])):
                    while window >= anchor:
                        stream.write(HEARTBEAT_HEADER.pack(3, 0, 0, anchor+1))
                        anchor += 120
                    stream.write(data_record(tile, window, seq, [row[2:] for row in group],
                                             profile, tag_offset=0))
                while anchor <= 86400:
                    stream.write(HEARTBEAT_HEADER.pack(3, 0, 0, anchor+1))
                    anchor += 120


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    export(args.source, args.output)

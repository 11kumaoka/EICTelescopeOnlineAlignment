"""Extract two finite six-plane measured samples without inventing missing tiles."""
import argparse
from collections import Counter
from pathlib import Path

from mosaixReplayer.mxcr import decode, iter_records, read_header
from research_common import digest, write_json


def extract(source, out):
    periodic, hit = out/'full/mxcr', out/'hit-planes'
    periodic.mkdir(parents=True)
    hit.mkdir()
    rows = []
    for layer in range(6):
        path = source/f'plane{layer}_20261217_193254.mxcr'
        name = f'plane{layer}.mxcr'
        with path.open('rb') as src, (periodic/name).open('xb') as a, (hit/name).open('xb') as b:
            header = read_header(src)
            if header.clock_hz != 40000000 or header.sync_interval_cycles != 2000:
                raise ValueError('Unexpected clock')
            a.write(header.raw)
            b.write(header.raw)
            ticks, heartbeats = [], []
            counts = Counter()
            for r in iter_records(src):
                if len(heartbeats) < 2:
                    if r.kind == 3:
                        heartbeats.append(r.sync64_raw-1)
                    if r.kind == 1:
                        counts['data'] += 1
                        if not decode(r,profile='plane0-20261217',verify_checksum=True)['pixels']:
                            counts['empty'] += 1
                            continue
                    if r.kind != 2:
                        b.write(r.raw)
                if r.kind == 2:
                    if r.trigger_id != len(ticks)+1 or r.sub_window_tick >= 2000:
                        raise ValueError('Invalid trigger')
                    ticks.append(r.local_absolute_window*2000+r.sub_window_tick)
                if ticks:
                    a.write(r.raw)
                    if len(ticks) == 1001:
                        break
            if len(ticks) != 1001 or len(heartbeats) != 2:
                raise ValueError('Short input')
            rows.append(dict(layer=layer, chip=header.metadata['source']['chip_name'],
                         active_gta=header.configured_tiles, heartbeats=heartbeats, counts=dict(counts),
                         first=ticks[0], steps=dict(Counter(y-x for x,y in zip(ticks,ticks[1:]))),
                         source=path.name, stop=src.tell()))
        rows[-1].update(periodic=digest(periodic/name), hit=digest(hit/name))
        print(rows[-1], flush=True)
    write_json(out/'capture.json', rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    extract(args.source,args.out)

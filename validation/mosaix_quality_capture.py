"""Reduce measured files to local-clock pixel observations before testing synchronization."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse

from mosaixReplayer.mxcr import read_header, iter_records, decode
from mosaixReplayer.mxcr_local_time import LocalClock
from research_common import write_json


def extract(args):
    source, out, layer, stop = args
    path = source/f'plane{layer}_20261217_193254.mxcr'
    triggers, anchors = [], []
    clock = LocalClock(layer,lambda _:None)
    with path.open('rb') as src, (out/f'p{layer}.jsonl').open('x') as dst:
        header = read_header(src)
        if (header.clock_hz,header.sync_interval_cycles)!=(40000000,2000):
            raise ValueError('Unexpected clock')
        for r in iter_records(src):
            if r.kind==2:
                if r.trigger_id!=len(triggers)+1 or r.sub_window_tick>=2000:
                    raise ValueError('Broken trigger sequence')
                triggers.append([r.local_absolute_window,r.sub_window_tick])
                continue
            if r.kind==1 and len(r.words)==1:
                if r.words[0]&0xf000 != 0xe000:
                    raise ValueError('Unknown short packet')
                continue
            for obs in clock.feed(r):
                if obs.record.kind==1:
                    pixels = decode(obs.record,profile='plane0-20261217',verify_checksum=True)['pixels']
                    for _,x,y in pixels:
                        dst.write(f'[{obs.window},{obs.record.tile_raw},{x},{y}]\n')
            if r.kind==3:
                anchors.append(r.sync64_raw-1)
                if anchors[-1]>=stop:
                    break
        clock.finish()
        meta = dict(source=path.name,active=header.configured_tiles,anchors=anchors,triggers=triggers,
                    stop=src.tell(),stats=dict(clock.stats))
        write_json(out/f'p{layer}.json',meta)
        return layer,len(triggers),anchors[-1],meta['stats']


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--stop',type=int,default=320000)
    args = parser.parse_args()
    args.output.mkdir()
    with ProcessPoolExecutor(max_workers=4) as pool:
        for result in pool.map(extract,[(args.source,args.output,i,args.stop) for i in range(6)]):
            print(result,flush=True)

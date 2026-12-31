"""20 GeV timing control. Repackage frozen digitized pixels into simulated 12-window TFs."""
from collections import Counter, defaultdict
from pathlib import Path
import argparse

import numpy as np

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_holdout import frames
from geometry.mosaix import encode
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, gta_to_uta
from mosaixReplayer.mxcr_export import data_record, header
from mosaixReplayer.mxcr_measured import export, read_profile
from research_common import digest, write_json
from validation.check_readout_profile import build
from validation.mosaix_sync import stream
from validation.mosaix_stream import wire_digest, wire_lines


def generate(root):
    high = read(Path('result/positive/high.json'))
    if high['profile']['momentum_gev'] != 20:
        raise ValueError('Wrong beam')
    pixels = defaultdict(lambda:defaultdict(list))
    oracle = defaultdict(Counter)
    rng = np.random.default_rng(240)
    for sample in high['runs'][:2]:
        path = Path(sample['path'])
        if digest(path) != sample['sha256']:
            raise ValueError('Wrong input')
        for _,index,layers in frames(path):
            tf = index+sample['first']
            window = 12*tf+int(rng.integers(12))
            for layer,hits in enumerate(layers):
                for tile,x,y in hits:
                    pixels[layer,window][tile].append((x,y))
                    oracle[tf][window%12,encode(layer,tile,x,y)] += 1
    dst = root/'full'
    dst.mkdir(parents=True)
    profile = read_profile(Path('mosaixReplayer/configs/mxcr_six_periodic.json'))
    export(profile,dst/'mxcr',7200,lambda i,w:pixels.get((i,w),{}))
    directory = root/'hit-planes'
    directory.mkdir()
    for i in range(6):
        metadata = dict(source=dict(chip_name=f'sim-plane{i}'),
                        tiles=['UTA[%d,%d,%d]' % gta_to_uta(g) for g in range(12)],
                        acquisition=dict(clock_hz=40000000,sync_interval_cycles=2000,zero_suppression=True))
        with (directory/f'plane{i}.mxcr').open('xb') as out:
            out.write(header(metadata))
            seq = 0
            for w in range(86400):
                for tile,coords in sorted(pixels.get((i,w),{}).items()):
                    out.write(data_record(tile,w,seq,coords,profile,tag_offset=0))
                    seq += 1
                if (w+1)%120==0:
                    out.write(HEARTBEAT_HEADER.pack(3,0,0,w+2))
    paths = {i:dst/'mxcr'/f'plane{i}.mxcr' for i in range(6)}
    build(paths,dst/'built',profile,count=7200,response_hits=oracle)
    for mode in ('hit','periodic'):
        stream(root,mode)


def verify(root):
    import json
    from validation.mosaix_sync import read_parents
    from validation.mosaix_reference_stages import propose
    from validation.mosaix_references import CONFIGS, run, solve, settings, DATA
    cfg = CONFIGS[1]
    state = np.zeros((6,3))
    state[0] = [10,-10,.005]
    state[5] = -state[0]
    summary = {}
    for energy,source in ((2,DATA/'sync'),(20,root)):
        trials = []
        for mode in ('periodic','hit'):
            folder = source/mode
            manifest = read(folder/'manifest.json')
            if (digest(folder/'windows.jsonl') != manifest['windows_sha256'] or
                    wire_digest(folder) != manifest['stream_sha256']):
                raise ValueError('Source changed')
            events = read_parents(folder/'windows.jsonl',7200)
            trial,n,fit,checks = propose([events[i] for i in range(2400)],state,settings(cfg))
            trials.append((manifest['stream_sha256'],trial,n,fit,checks))
        np.testing.assert_allclose(trials[0][1],trial,rtol=0,atol=1.e-12)
        if trials[0][0]!=manifest['stream_sha256'] or trials[0][2]!=n or not all(checks.values()):
            raise ValueError('Synchronization mismatch or rejected references')
        out = root/str(energy)
        out.mkdir(exist_ok=True)
        result = dict(sha256=manifest['stream_sha256'],particles=n,fit=fit,checks=checks)
        for first in (2400,4800):
            path = out/f'{first}.jsonl'
            if not path.exists():
                with path.open('x') as dest:
                    for i,line in enumerate(wire_lines(folder)):
                        if first<=i<first+2400:
                            row = json.loads(line)
                            row.update(run=42,timeframe_id=i-first)
                            print(json.dumps(row,separators=(',',':')),file=dest)
                    print('EOS 2400',file=dest)
            sample = dict(path=str(path),count=2400,sha256=digest(path),run=42)
            if first==2400:
                result['before'] = run(out/'holdout',sample,state,cfg)
                result['after'] = run(out/'holdout',sample,trial,cfg)
            else:
                result['fine'] = solve(out/'training',sample,trial,cfg)
        summary[energy] = result
    write_json(root/'comparison.json',summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--verify',action='store_true')
    args = parser.parse_args()
    (verify if args.verify else generate)(args.root.resolve())

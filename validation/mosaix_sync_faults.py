"""MXCR Window offsets, trigger ticks and deliberately delayed boundary DATA."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import json
from pathlib import Path
import shutil

from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_coarse import reference_pairs, estimate
from geometry.mosaix import encode
from mosaixReplayer.hit_time import CalibrationConfig, estimate as calibrate
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, read_header, iter_records, decode
from mosaixReplayer.mxcr_export import data_record
from research_common import digest, write_json
from validation.check_direct_mxcr import benchmark_export, check_tick_invariance, run, PROFILE
from validation.check_mosaix_integrated import BUILD
from validation.mosaix_sync import read_parents, stream
from validation.check_mosaix_coarse import shifts, transformed, values
from validation.mosaix_coarse_metrics import association


def offset(root):
    out = root/'offset'
    planes = out/'hit-planes'
    planes.mkdir(parents=True)
    (out/'full/built').mkdir(parents=True)
    shutil.copyfile(root/'full/built/frames.jsonl', out/'full/built/frames.jsonl')
    for i in range(6):
        src = root/'hit-planes'/f'plane{i}.mxcr'
        if i != 2:
            shutil.copyfile(src, planes/src.name)
            continue
        with src.open('rb') as data, (planes/src.name).open('xb') as dest:
            dest.write(read_header(data).raw)
            anchor = 0
            for r in iter_records(data):
                if r.kind == 3:
                    anchor = r.sync64_raw-1
                    dest.write(r.raw)
                    continue
                w = anchor + (r.window16-anchor)%65536
                pixels = decode(r,profile='plane0-20261217',verify_checksum=True)['pixels']
                dest.write(data_record(r.tile_raw,w+1,r.seq_raw,[(x,z) for _,x,z in pixels],
                                       PROFILE,tag_offset=0))
    stream(out, 'hit', shifted=True)


def measurement(root):
    real = root/'real'
    folder = real/'periodic'
    wire = folder/'builder/wire.jsonl'
    summary = read(folder/'builder/summary.json')
    if not summary['clean_input'] or summary['frames'] != 1000 or read(folder/'eos.json')['eos_sequence'] != 1000:
        raise ValueError('Invalid measured EOS')
    data = read_parents(folder/'windows.jsonl', 1000)
    with wire.open() as src:
        for i, frame in enumerate(map(json.loads,src)):
            actual = Counter((h['cell'],Fraction(*h['start'])*20000) for h in data[i]['hits'])
            if (frame['timeframe_id'] != i or actual != Counter((encode(*h[:4]),h[4]) for h in frame['hits'])
                    or any(Fraction(*h['duration']) != Fraction(1,20000) for h in data[i]['hits'])):
                raise ValueError('Changed measured pixel')
        if i != 999 or len(data) != 1000:
            raise ValueError('Missing TF')
    refs, pairs = reference_pairs(data)
    report = dict(references=len(refs), pixels=sum(len(e['hits']) for e in data.values()),
                  wire=digest(wire), timed=read(folder/'timing.json'), diagnostic={})
    # Never fit an incomplete 1000-reference batch.
    if len(refs)>=1000:
        for layer,p in pairs.items():
            try:
                report['diagnostic'][layer] = estimate(p.subset(p.window < 1000), [0.,0.])[0]
            except ValueError as exc:
                report['diagnostic'][layer] = str(exc)
    samples = {i:defaultdict(set) for i in range(6)}
    for i in samples:
        with (real/'hit-planes'/f'plane{i}.mxcr').open('rb') as src:
            read_header(src)
            for r in iter_records(src):
                if r.kind == 1:
                    samples[i][r.window16].update((r.tile_raw,x,z) for _,x,z in
                        decode(r,profile='plane0-20261217',verify_checksum=True)['pixels'])
    for ms in (100,700):
        result = calibrate(samples, CalibrationConfig(calibration_ms=ms, phase_tolerance=.25))
        report[str(ms)] = result
    write_json(real/'analysis.json',report)


def slips(root):
    """Residual timing errors after calibration. Move full L2 clusters across TFs."""
    with (root/'hit/windows.jsonl').open() as src:
        data = sorted(map(json.loads,src),key=lambda e:e['tf'])[:4800]
    truth = read(root/'primary.json')
    if truth['sha256'] != digest(root/'events.edm4hep.root'):
        raise ValueError('Changed simulation')
    events = list(map(set,truth['events']))
    offset = shifts(10000,-10000,5,True)[2]
    results = []
    for delta, stride in ((0,1),(1,10),(1,2),(1,1),(-1,1)):
        moved = [dict(hits=[]) for _ in data]
        crossed = lost = 0
        for event in data:
            tf = event['tf']
            for hit in event['hits']:
                w = Fraction(*hit['start'])*20000
                if w.denominator != 1 or not 0 <= w < 12:
                    raise ValueError('Unexpected MXTF coordinate')
                shift = delta if hit['layer']==2 and tf%stride==0 else 0
                step, local = divmod(int(w)+shift,12)
                crossed += int(step!=0)
                if 0 <= tf+step < len(data):
                    moved[tf+step]['hits'].append(dict(hit,start=[local,20000]))
                else:
                    lost += 1
        refs, pairs = reference_pairs(moved)
        p = pairs[2]
        part = transformed(p.subset(p.window<1000),offset)
        record = dict(shift=delta, every=stride, crossed=crossed, lost=lost, candidates=len(part.window))
        try:
            fit, selected = estimate(part,offset[:2])
        except ValueError as exc:
            record['rejected'] = str(exc)
        else:
            record.update(closure=(1000*(values(fit)+offset)).tolist(),
                          association=association(events[:int(refs[999,0])+1],refs,part,2,selected))
        results.append(record)
    write_json(root/'slips.json',results)


def stress(root):
    raw = root/'delayed'
    benchmark_export(raw,100)
    ticks = check_tick_invariance(raw,root/'altered')
    delayed = run(raw,root/'late',BUILD)
    write_json(root/'ticks.json',dict(ticks=ticks, delayed=delayed))
    measurement(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('mode',choices=['offset','stress','slips'])
    args = parser.parse_args()
    dict(offset=offset, stress=stress, slips=slips)[args.mode](args.root.resolve())

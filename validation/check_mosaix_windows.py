"""Replay controlled MXTF offsets and check both axes and signed time trends."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import time

from geometry.mosaix import Geometry
from validation.check_mosaix_monitoring_tracking import run_mxtf


def cross_boundary(frames, ref, layer):
    # Count omitted pairs in both directions, independent of the monitor.
    result = Counter()
    for left, right in zip(frames, frames[1:]):
        for a in left['hits']:
            for b in right['hits']:
                if (a[0], b[0]) not in ((ref, layer), (layer, ref)):
                    continue
                gap = 12 + b[4] - a[4]
                if gap <= 2:
                    result[gap if a[0] == ref else -gap] += 1
    return result


def verify(path, frames, reference):
    import ROOT
    with ROOT.TFile.Open(str(path)) as source:
        for i in range(5):
            gaps = [abs(a[4]-b[4]) for f in frames for a in f['hits'] if a[0] == i
                    for b in f['hits'] if b[0] == i+1]
            for tag, limit in (('', 0), ('_w0', 0), ('_w1', 1), ('_w2', 2)):
                for axis in 'xy':
                    name = f'corr_{axis}{tag}_adj{i}_l{i+1}'
                    assert source.Get(name).GetEntries() == sum(g <= limit for g in gaps), name
        for layer in range(6):
            if layer == reference:
                continue
            counts = Counter(b[4] - a[4] for frame in frames
                             for a in frame['hits'] if a[0] == reference
                             for b in frame['hits'] if b[0] == layer)
            suffix = f'_ref{reference}_l{layer}'
            pairs = [sum(n for d, n in counts.items() if abs(d) <= r) for r in range(3)]
            coefficients = []
            for r, n in enumerate(pairs):
                for axis in 'xy':
                    hist = source.Get(f'corr_{axis}_w{r}{suffix}')
                    assert hist.GetEntries() == n, (hist.GetName(), n)
                    coefficients.append(round(hist.GetCorrelationFactor(), 3))
            delta = source.Get('delta_window' + suffix)
            trend = source.Get('delta_time' + suffix)
            assert delta.GetEntries() == trend.GetEntries() == sum(counts.values())
            expected = Counter(trend.FindBin((12*f['timeframe_id'] + a[4])*0.00005, b[4]-a[4])
                               for f in frames for a in f['hits'] if a[0] == reference
                               for b in f['hits'] if b[0] == layer)
            for index, n in expected.items():
                assert trend.GetBinContent(index) == n, (layer, index, trend.GetBinContent(index), n)
            if path.parent.name in ('receiver', 'boundary'):
                lost = cross_boundary(frames, reference, layer)
                print('cross-TF', layer, dict(lost))
                if path.parent.name == 'boundary' and layer == 1:
                    assert lost == Counter({-1: 1, 1: 1, -2: 2, 2: 2})
                    assert pairs == [4, 8, 8]
            means = []
            for d, n in sorted(counts.items()):
                index = delta.FindBin(d)
                assert delta.GetBinContent(index) == n
                projection = trend.ProjectionX('time_slice', index, index)
                assert projection.Integral() == n
                means.append(projection.GetMean())
            if counts:
                print(path.parent.name, layer, pairs, sorted(counts.items()), means, 'X/Y', coefficients)
                if path.parent.name == 'receiver':
                    for start in range(0, len(frames), 250):
                        block = Counter(b[4] - a[4] for f in frames[start:start+250]
                                        for a in f['hits'] if a[0] == reference
                                        for b in f['hits'] if b[0] == layer)
                        print('TF', start, 'mode', block.most_common(1))
                if path.parent.name == 'drift':
                    assert all(a < b for a, b in zip(means, means[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--measured', type=Path)
    args = parser.parse_args()
    build, output = args.build.resolve(), args.output.resolve()
    output.mkdir()
    Geometry().write_xml(output / 'geometry.xml', acts_metadata=False)
    env = {k: f'{build}:{os.getenv(k, "")}' for k in ('JANA_PLUGIN_PATH', 'LD_LIBRARY_PATH')}
    for name, layers, ref, offsets in [('zero', 6, 0, [0]*12), ('fixed', 5, 2, [-2]*12),
                                      ('drift', 6, 0, [i//4 for i in range(16)]), ('boundary', 6, 0, [0, 0])]:
        out = output / name
        frames = [dict(timeframe_id=i, active_layer_mask=(1 << layers)-1,
                       hits=[[l, 9, 100+i, 200+i, 5 if l == ref else 5+d] for l in range(layers)])
                  for i, d in enumerate(offsets)]

        if name == 'boundary':
            for f, ids in zip(frames, ((10, 11), (0, 1))):
                f['hits'] = [[l, 9, 100+w, 200+w, w] for l in (0, 1) for w in ids]

        def send(command, receiver):
            with subprocess.Popen([build / 'streaming_zeromq/MosaixMxtfSender', command[1], '42'],
                                  stdin=subprocess.PIPE, text=True) as sender:
                for frame in frames:
                    print(json.dumps(frame), file=sender.stdin, flush=True)
                    if name == 'drift':
                        time.sleep(.25)
                print('EOS', len(frames), file=sender.stdin, flush=True)
                sender.stdin.close()
                assert sender.wait(timeout=30) == 0

        run_mxtf(build, out, 1, ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam',
                                  'MosaixSplitting', 'MosaixMonitoring'],
                 [f'-Pdd4hep:xml_files={output}/geometry.xml', '-PMosaixSplitting:reconstructOnly=1',
                  '-PMosaixMonitoring:windowsPerTF=12',
                  f'-PMosaixMonitoring:referenceLayer={ref}', f'-PMosaixMonitoring:output={out}/monitoring.root'],
                 env, send=send)
        verify(out / 'monitoring.root', frames, ref)
    if args.measured:
        frames = [json.loads(line) for line in (args.measured / 'frames.jsonl').read_text().splitlines()]
        verify(args.measured / 'receiver/monitoring.root', frames, 0)


if __name__ == '__main__':
    main()

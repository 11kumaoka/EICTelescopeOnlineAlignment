"""Write synthetic 35-histogram snapshots for the Alignment browser test."""
import argparse
import json
from pathlib import Path

import ROOT


def moments(values):
    return dict(count=len(values), sum=sum(values), sum_squares=sum(v*v for v in values))


def publish(directory, source, base, index):
    # Two runs with overlapping version numbers, an isolated v4 and no v3.
    runs = {'42': {'0': [1, 3], '1': [2], 'unassigned': [8]},
            '73': {'0': [4, 6], '1': []}}
    if index >= 2:
        runs['73']['2'] = [1, 2, 3]
    if index >= 3:
        runs['73']['4'] = [2, 4]
    hist = {}
    for name in base['entries']:
        h = source.Get(name).Clone()
        h.SetDirectory(0)
        h.Reset()
        hist[name] = h
    summary = {}
    versions = {}
    for run, groups in runs.items():
        summary[run] = {}
        for version, values in groups.items():
            versions[version] = versions.get(version, 0) + 1
            hist['tracks_per_event'].Fill(len(values))
            hist['timeframes'].Fill(0)
            block = dict(events=1, tracks=len(values), invalid_ndf=0, chi2_ndf=moments(values))
            summary[run][version] = block
            for value in values:
                hist['track_chi2'].Fill(value * 4)
                hist['track_ndf'].Fill(4)
                hist['track_chi2_ndf'].Fill(value)
                hist['track_measurements'].Fill(5)
            for axis, sign in [('x', 1), ('y', -1)]:
                block[f'residual_{axis}_um'] = []
                for layer in range(6):
                    samples = [sign * (value + layer) for value in values] if layer < 5 else []
                    block[f'residual_{axis}_um'].append(moments(samples))
                    for sample in samples:
                        hist[f'residual_{axis}_l{layer}'].Fill(sample)
                        if axis == 'x':
                            hist[f'hit_xy_l{layer}'].Fill(1, 1)
    directory.mkdir()
    name = f'snapshot_{index:06d}.root'
    meta = dict(base, snapshot_id=index, file=name, captured_unix_ms=base['captured_unix_ms'] + index,
                run_id='synthetic', run_numbers={run: len(g) for run, g in runs.items()},
                alignment_versions=versions, timeframes=sum(versions.values()), track_summary=summary,
                entries={key: h.GetEntries() for key, h in hist.items()})
    payload = json.dumps(meta)
    with ROOT.TFile.Open(str(directory / name), 'RECREATE') as target:
        target.cd()
        for h in hist.values():
            h.Write()
        ROOT.TObjString(payload).Write('snapshot_metadata')
    (directory / 'latest.json').write_text(payload)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('six', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    base = json.loads((args.six / 'latest.json').read_text())
    with ROOT.TFile.Open(str(args.six / base['file'])) as source:
        for index in range(1, 4):
            publish(args.output / str(index), source, base, index)

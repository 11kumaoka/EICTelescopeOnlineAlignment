"""Compare resolved ACTS states with combined MOSAIX hit and track snapshots."""
import argparse
from collections import Counter, defaultdict
import json
import os
from math import isclose
from pathlib import Path
import random
import subprocess
import time

import ROOT

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import decode
from validation.check_mosaix_children import write_fixture, verify_tracking
from validation.check_mosaix_monitoring_tracking import records, replay, run_mxtf
from validation.monitor_measured_mxtf import inspect, require


def simulation():
    """Alternate the tile orientation, with pixel offsets on both transverse axes."""
    rng = random.Random(123)
    for tf in range(96):
        hits = []
        for tile in (0, 1):
            x, y = rng.randrange(30, 126), rng.randrange(60, 380)
            for layer in range(6):
                col = x + rng.choice([0, 0, 0, 0, 1, -1])
                row = y + rng.choice([0, 0, 0, 0, 1, -1])
                hits.append([layer, tile, col, row, 1 + 5 * tile])
        yield dict(timeframe_id=tf, hits=hits)


def read(path):
    return json.loads(path.read_text())


def send_frames(command, receiver, frames, snapshots, checkpoint=None):
    program = command[0].parent / 'streaming_zeromq/MosaixMxtfSender'
    with subprocess.Popen([program, command[1], '73'], stdin=subprocess.PIPE, text=True) as sender:
        try:
            for count, frame in enumerate(frames, 1):
                print(json.dumps(frame), file=sender.stdin)
                if snapshots and count in (2, len(frames)):
                    sender.stdin.flush()
                    index = snapshots / 'latest.json'
                    deadline = time.monotonic() + 40
                    while not index.exists() or read(index)['timeframes'] < count:
                        require(time.monotonic() < deadline and receiver.poll() is None and sender.poll() is None,
                                f'No live snapshot at {count} TF in {snapshots}')
                        time.sleep(.05)
                    meta = read(index)
                    with ROOT.TFile.Open(str(snapshots / meta['file'])) as source:
                        require(not source.TestBit(ROOT.TFile.kRecovered), 'Recovered snapshot')
                        events = source.Get('tracks_per_event').GetEntries()
                        tracks = source.Get('track_chi2').GetEntries()
                        require(events == meta['entries']['tracks_per_event'] and
                                tracks == meta['entries']['track_chi2'], meta['file'])
                        print(f"Before EOS: {meta['file']} TF={count} events={events:g} tracks={tracks:g}")
                    if checkpoint:
                        checkpoint(count)
            print(f'EOS {len(frames)}', file=sender.stdin, flush=True)
            sender.stdin.close()
            require(sender.wait(timeout=60) == 0, 'MXTF sender failed')
        finally:
            if sender.poll() is None:
                sender.kill()


def sample(root, build, provider, kind, workers, monitor, frames=None, aligned=True, checkpoint=None):
    snapshots = root / f'snapshots-{workers}'
    params = ['-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
              '-PMosaixMonitoring:snapshotIntervalSeconds=0.15',
              f'-PMosaixMonitoring:snapshotDirectory={snapshots}',
              '-PMosaixMonitoring:trackChi2Max=40', '-PMosaixMonitoring:trackChi2NdfMax=5']
    if kind == 'etfb':
        params.append('-PMosaixMonitoring:meanTracksWindow=2')
    for axis in 'XY':
        params += [f'-PMosaixMonitoring:residual{axis}{key}={value}'
                   for key, value in [('Bins', 161), ('Min', -20.125), ('Max', 20.125)]]

    def send(command, receiver):
        send_frames(command, receiver, frames, snapshots if monitor else None, checkpoint)

    if not monitor:
        params = []
    if frames:
        params.append(f'-Ptelescope_zmq_source:high_water_mark={len(frames) + 1}')
    return replay(build, provider, root, kind, workers, monitor, extra=params,
                  aligned=aligned, send=send if frames is not None else None)


def audit(out, kind, frames, aligned):
    parents, children, rows = [records(out, name) for name in ('parents', 'children', 'tracks')]
    n = len(frames) if frames else 5
    eos = read(out / 'eos.json')
    require(eos['data_messages_emitted'] == eos['eos_sequence'] == n, eos)
    require([p['tfID'] for p in parents] == list(range(n)), 'Missing parent')
    keys = [(p['tfID'], i) for p in parents for i in range(p['children'])]
    for events in (children, rows):
        require([(e['tfID'], e['eventID']) for e in events] == keys, 'Invalid child identity')
    if kind == 'etfb':
        verify_tracking(out, children)
    require(sorted(c.pop('physicsEventNumber') for c in children) == list(range(len(children))),
            'Invalid JANA numbering')
    for c in children:
        expected = int(c['tfID'] >= 2) if aligned else None
        require(c.get('alignmentVersion') == expected and c['run'] == 42, 'Wrong version or run')
    return parents, children, rows


def expected_values(children, rows):
    # The nominal fixture has module axes (-Y,-Z) in global coordinates.
    # Odd tiles rotate through pi. The only live correction is a translation.
    groups = defaultdict(lambda: defaultdict(list))
    for c, row in zip(children, rows, strict=True):
        key = str(c['run']), str(c.get('alignmentVersion', 'unassigned'))
        values = groups[key]
        values['tracks_per_event'].append(len(row['resolvedTracks']))
        for track in row['resolvedTracks']:
            values['track_chi2'].append(track['chi2'])
            values['track_ndf'].append(track['ndf'])
            values['track_measurements'].append(track['measurements'])
            if track['ndf'] > 0:
                values['track_chi2_ndf'].append(track['chi2'] / track['ndf'])
            require(len(track['states']) == len(set(track['hitIndices'])) == track['measurements'], track)
            for index, state in zip(track['hitIndices'], track['states'], strict=True):
                layer, tile, _, _ = decode(c['recHits'][index]['cellID'])
                require(layer == c['hits'][index]['layer'] and state['measurement'] == index, state)
                for axis, local in zip('xy', state['residualMM'], strict=True):
                    values[f'residual_{axis}_l{layer}'].append((1000 if tile % 2 else -1000) * local)
    return groups


def check_moments(actual, samples, tolerance):
    # ACTS calibrated coordinates and EDM RecHits have different float roundoff.
    require(actual['count'] == len(samples), actual)
    for field, power in [('sum', 1), ('sum_squares', 2)]:
        expected = sum(x ** power for x in samples)
        error = sum(tolerance if power == 1 else tolerance * (2 * abs(x) + tolerance) for x in samples)
        require(isclose(actual[field], expected, rel_tol=1e-10, abs_tol=error + 1e-10),
                (field, actual[field], expected, error))


def check_summary(summary, groups):
    require({(r, v) for r in summary for v in summary[r]} == set(groups), 'Wrong run/version keys')
    for (run, version), values in groups.items():
        block = summary[run][version]
        require(block['events'] == len(values['tracks_per_event'])
                and block['tracks'] == len(values['track_ndf'])
                and block['invalid_ndf'] == sum(v <= 0 for v in values['track_ndf']), block)
        check_moments(block['chi2_ndf'], values['track_chi2_ndf'], 0)
        for axis in 'xy':
            for i in range(6):
                check_moments(block[f'residual_{axis}_um'][i], values[f'residual_{axis}_l{i}'], 0.00005)


def validate(root, out, workers, result):
    directory = root / f'snapshots-{workers}'
    meta = read(directory / 'latest.json')
    groups = expected_values(*result[1:])
    check_summary(meta['track_summary'], groups)
    require(meta['timeframes'] == len(result[0]), meta['file'])
    histograms = {}
    with ROOT.TFile.Open(str(out / 'monitoring.root')) as final, ROOT.TFile.Open(str(directory / meta['file'])) as snap:
        require(json.loads(str(final.Get('track_summary').GetString())) == meta['track_summary'], 'EOS summary')
        require(json.loads(str(snap.Get('snapshot_metadata').GetString())) == meta, 'Snapshot metadata')
        counts = {p['tfID']: 0 for p in result[0]}
        for row in result[2]:
            counts[row['tfID']] += len(row['resolvedTracks'])
        window = 2 if root.name == 'etfb' else 100
        require(meta['mean_tracks_window'] == window, 'Wrong rolling window')
        values = list(counts.values())
        for source in (final, snap):
            hist = source.Get('track_multiplicity')
            require(hist.GetEntries() == len(counts), 'Missing parents')
            for n, freq in Counter(values).items():
                require(hist.GetBinContent(hist.FindBin(n)) == freq, (n, freq))
            tracks = source.Get('tracks_per_timeframe')
            mean = source.Get('mean_tracks_per_timeframe')
            require(tracks.GetN() == mean.GetN() == len(counts), 'Parent series length')
            for i, (tf, n) in enumerate(counts.items()):
                trailing = values[max(0, i + 1 - window):i + 1]
                require(tracks.GetPointX(i) == mean.GetPointX(i) == tf and tracks.GetPointY(i) == n
                        and isclose(mean.GetPointY(i), sum(trailing) / len(trailing)), (tf, n))
        require(len(meta['entries']) == 36, 'Missing hit or track histograms')
        for name, entries in meta['entries'].items():
            a, b = final.Get(name), snap.Get(name)
            require(a.GetEntries() == b.GetEntries() == entries, name)
            bins = tuple(memoryview(a.GetArray())[:a.GetNcells()])
            require(bins == tuple(memoryview(b.GetArray())[:b.GetNcells()]), name)
            histograms[name] = bins
        for key in ('track_chi2', 'track_chi2_ndf', 'track_ndf', 'track_measurements', 'tracks_per_event',
                    *(f'residual_{a}_l{i}' for a in 'xy' for i in range(6))):
            hist = final.Get(key)
            samples = [x for values in groups.values() for x in values[key]]
            require(hist.ClassName() == 'TH1D' and hist.GetEntries() == len(samples), key)
            if key.startswith('residual'):
                require(hist.GetNbinsX() == 161 and hist.GetXaxis().GetXmin() == -20.125
                        and hist.GetXaxis().GetXmax() == 20.125, key)
            expected = Counter(hist.FindBin(x) for x in samples)
            for i, value in enumerate(histograms[key]):
                require(value == expected[i], (key, i, value, expected[i]))
    print(f'{root.name} {workers} workers: {len(result[0])} TF, {len(result[1])} events, '
          f'{int(meta["entries"]["track_chi2"])} resolved tracks, 36 histograms and both TF graphs matched')
    return histograms


def standalone(build, root):
    """Demand resolved products without a child or tracking audit processor."""
    out = root / 'standalone'
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting',
               'MosaixTracking', 'MosaixMonitoring']
    params = [f'-Pdd4hep:xml_files={root}/six/geometry.xml', '-Pacts:MaterialMap=',
              '-Pmosaix_seed_tracks=1', '-PMosaixMonitoring:trackEnabled=1',
              f'-PMosaixMonitoring:output={out}/monitoring.root']
    env = {key: f"{build}:{os.getenv(key, '')}" for key in ('LD_LIBRARY_PATH', 'JANA_PLUGIN_PATH')}
    run_mxtf(build, out, 1, plugins, params, env)
    with ROOT.TFile.Open(str(out / 'monitoring.root')) as source:
        summary = json.loads(str(source.Get('track_summary').GetString()))
        require(summary['42']['unassigned']['tracks'] == 1 and source.Get('track_chi2').GetEntries() == 1,
                'Standalone tracking failed')
    print('Standalone track monitoring without audits or periodic snapshots passed')


def plot(out):
    ROOT.gStyle.SetOptStat(0)
    ROOT.gStyle.SetTitleFontSize(.06)
    with ROOT.TFile.Open(str(out / 'mxtf-4-on/monitoring.root')) as source:
        for name, keys, columns in [
                ('residuals', [f'residual_{a}_l{i}' for a in 'xy' for i in range(6)], 3),
                ('tracks', ['track_chi2', 'track_chi2_ndf', 'track_ndf', 'track_measurements', 'tracks_per_event'], 3)]:
            rows = (len(keys) + columns - 1) // columns
            canvas = ROOT.TCanvas(name, name, 1480, 355 * rows)
            canvas.Divide(columns, rows, .003, .003)
            for i, key in enumerate(keys, 1):
                pad = canvas.cd(i)
                pad.SetBottomMargin(.16)
                pad.SetLeftMargin(.14)
                pad.SetGridy()
                h = source.Get(key)
                titles = {'track_chi2': 'Track #chi^{2}', 'track_chi2_ndf': 'Track #chi^{2}/NDF',
                          'track_ndf': 'Degrees of freedom', 'track_measurements': 'Measurements per track',
                          'tracks_per_event': 'Tracks per event'}
                h.SetTitle(titles.get(key, h.GetTitle()) + f'   ({int(h.GetEntries())} entries)')
                if key in ('track_chi2', 'track_chi2_ndf'):
                    h.Rebin(4)
                if key in ('track_ndf', 'track_measurements', 'tracks_per_event'):
                    h.GetXaxis().SetRangeUser(-.5, {'track_ndf': 15, 'track_measurements': 8,
                                                    'tracks_per_event': 3}[key])
                color = ROOT.TColor.GetColor('#087F80' if '_y_' not in key else '#5446A8')
                h.SetLineColor(color)
                h.SetFillColorAlpha(color, .42)
                h.SetLineWidth(2)
                h.GetXaxis().SetTitleSize(.05)
                h.GetYaxis().SetTitleSize(.048)
                h.GetYaxis().SetTitleOffset(1.25)
                h.Draw('HIST')
            if name == 'tracks':
                canvas.cd(6)
                text = ROOT.TLatex()
                text.SetNDC()
                text.SetTextFont(42)
                text.SetTextSize(.055)
                summary = json.loads(str(source.Get('track_summary').GetString()))['42']
                lines = ['MOSAIX   /   MXTF simulation', 'Run 42   /   4 workers',
                         f"{int(source.Get('timeframes').GetBinContent(1))} timeframes",
                         f"{int(source.Get('tracks_per_event').GetEntries())} physics events"]
                for version, stats in summary.items():
                    lines.append(f"Alignment v{version}   /   {stats['tracks']} resolved tracks")
                for i, line in enumerate(lines):
                    text.DrawLatex(.08, .85 - .13 * i, line)
            canvas.Print(str(out / f'{name}.png'))
            canvas.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', required=True, type=Path)
    parser.add_argument('--aligned-provider', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--measured', type=Path, help='Optional four-plane frames.jsonl')
    args = parser.parse_args()
    ROOT.gROOT.SetBatch(True)
    output = args.output.resolve()
    output.mkdir()
    five = [dict(frame, active_layer_mask=55, hits=[h for h in frame['hits'] if h[0] != 3])
            for frame in list(simulation())[:8]]
    five[2]['hits'] = []
    cases = [('five', five, False), ('six', list(simulation()), True), ('etfb', None, True),
             ('nominal', list(simulation())[:8], False)]
    if args.measured:
        cases.append(('measured', inspect(args.measured.read_bytes())[0], False))
    for name, frames, aligned in cases:
        root = output / name
        root.mkdir()
        Geometry().write_xml(root / 'geometry.xml', acts_metadata=True)
        kind = 'mxtf' if frames else 'etfb'
        if kind == 'etfb':
            write_fixture(root / 'export')
        baseline = histograms = None
        for workers in (1, 4):
            for monitor in (False, True):
                out = sample(root, args.build.resolve(), args.aligned_provider.resolve(strict=True),
                             kind, workers, monitor, frames, aligned)
                result = audit(out, kind, frames, aligned)
                if baseline is None:
                    baseline = result
                require(baseline == result, f'Reconstruction changed in {out}')
                if monitor:
                    bins = validate(root, out, workers, result)
                    if histograms is not None:
                        require(bins == histograms, 'Worker-dependent histogram bins')
                    histograms = bins
        if name == 'six':
            require(len(baseline[1]) == 192 and sum(len(t['resolvedTracks']) for t in baseline[2]) == 168,
                    'Unexpected simulation reconstruction')
            plot(root)
        print(f'{name}: identical monitoring OFF/ON reconstruction, 1/4-worker bins and EOS')
    standalone(args.build.resolve(), output)


if __name__ == '__main__':
    main()

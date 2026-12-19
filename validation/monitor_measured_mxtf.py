"""Replay and verify the saved four-plane Step 3 measurement in a fresh directory."""

import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import time

SHA256 = 'b8833c7e9ea847051cca1283f7d76e36b4e92657e6d6e9c5d62bfe19b2fcde6b'
HITS = [6340, 745, 7480, 0, 2065, 0]
PAIRS = {1: 665, 2: 4164, 3: 0, 4: 1352, 5: 0}
MASK = 23
WIDTH = 50_000_000


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inspect(data):
    require(hashlib.sha256(data).hexdigest() == SHA256, 'Different measured frames.jsonl')
    frames = [json.loads(line) for line in data.splitlines()]
    require(len(frames) == 1000, 'Wrong TF count')
    counts, pairs, missing = Counter(), Counter(), Counter()
    for tf, frame in enumerate(frames):
        require((frame['timeframe_id'], frame['active_layer_mask']) == (tf, MASK), tf)
        windows = Counter((layer, w) for layer, _, _, _, w in frame['hits'])
        fired = set()
        for (layer, w), n in windows.items():
            fired.add(layer)
            counts[layer] += n
            if layer:
                pairs[layer] += n * windows[0, w]
        missing.update({0, 1, 2, 4} - fired)
    require([counts[i] for i in range(6)] == HITS and sum(counts.values()) == 16630, counts)
    require(all(pairs[i] == n for i, n in PAIRS.items()), pairs)
    return frames, [missing[i] for i in range(6)]


def receive(root, build):
    from geometry.mosaix import Geometry
    out = root / 'receiver'
    out.mkdir()
    Geometry().write_xml(out / 'mosaix.xml', acts_metadata=False)
    source = '-Ptelescope_zmq_source:'
    monitor = '-PMosaixMonitoring:'
    command = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=1',
               '-Pplugins=log,TelescopeStreaming,MosaixParentAudit,dd4hep,evaluator,acts,algorithms_init,beam,'
               'MosaixSplitting,MosaixMonitoring', '-PMosaixSplitting:reconstructOnly=1',
               f'-Pdd4hep:xml_files={out}/mosaix.xml', '-Pmosaix_audit:check_rec_hits=1',
               f'-Pmosaix_audit:output={out}/events.jsonl', source + 'run_id=MXCR-replay',
               source + 'run_number=42', source + f'integration_window_ps={WIDTH}',
               source + f'ready_file={out}/ready.json', source + f'eos_file={out}/eos.json',
               monitor + 'referenceLayer=0', monitor + 'windowsPerTF=12', monitor + f'output={out}/monitoring.root',
               monitor + 'snapshotEnabled=1', monitor + 'snapshotIntervalSeconds=1',
               monitor + f'snapshotDirectory={root}/snapshots', monitor + 'snapshotRetentionSeconds=3600',
               'mosaix-mxtf-ack:tcp://127.0.0.1:*']
    os.environ['JANA_PLUGIN_PATH'] = f'{build}:{os.getenv("JANA_PLUGIN_PATH", "")}'
    os.execvp(command[0], command)


def send(root, build, rate):
    from mosaixReplayer.mxtf import receiver_width
    data = (root / 'frames.jsonl').read_bytes()
    inspect(data)
    ready = json.loads((root / 'receiver/ready.json').read_text())
    endpoint = ready['bound_endpoint']
    require(receiver_width(ready, endpoint, 42) == WIDTH, ready)
    require(math.isfinite(rate) and rate > 0, 'Expected a positive replay rate')
    with subprocess.Popen([build / 'streaming_zeromq/MosaixMxtfSender', endpoint, '42'],
                          stdin=subprocess.PIPE) as sender:
        start = time.monotonic()
        for i, line in enumerate(data.splitlines()):
            time.sleep(max(0, start + i / rate - time.monotonic()))
            sender.stdin.write(line + b'\n')
            sender.stdin.flush()
        sender.stdin.write(b'EOS 1000\n')
        sender.stdin.close()
        require(sender.wait(timeout=60) == 0, 'Sender failed')
    print(f'1000 TF + EOS acknowledged, replay target {rate} TF/s, elapsed {time.monotonic()-start:.2f} s')


def verify(root):
    import ROOT
    from geometry.mosaix.cellid import encode
    ROOT.gROOT.SetBatch(True)
    frames, missing = inspect((root / 'frames.jsonl').read_bytes())
    out = root / 'receiver'
    eos = json.loads((out / 'eos.json').read_text())
    require((eos['data_messages_emitted'], eos['eos_sequence'], eos['payload_encoding']) ==
            (1000, 1000, 'mxtf-flatbuffers'), eos)
    with (out / 'events.jsonl').open() as events:
        for tf, (frame, line) in enumerate(zip(frames, events, strict=True)):
            event = json.loads(line)
            hits = frame['hits']
            expected = [[encode(l, tile, x, y), 1, w * WIDTH] for l, tile, x, y, w in hits]
            require(event[:5] == [tf, 42, 0, 1, expected] and event[-1]['rec_hits'] == len(hits)
                    and json.loads(event[5])['active_layer_mask'] == MASK, f'Parent mismatch at {tf}')
    directory = root / 'snapshots'
    latest = json.loads((directory / 'latest.json').read_text())
    require((latest['reference_layer'], latest['timeframes'], latest['active_layer_mask']) ==
            (0, 1000, MASK) and latest['snapshot_id'] >= 3, latest)
    final = ROOT.TFile.Open(str(out / 'monitoring.root'))
    snap = ROOT.TFile.Open(str(directory / latest['file']))
    require(json.loads(snap.Get('snapshot_metadata').GetString().Data()) == latest, 'Stale index')
    require(str(final.Get('active_layer_mask').GetString()) == str(MASK), 'Wrong ROOT mask')
    names = {f'hit_xy_l{i}': n for i, n in enumerate(HITS)}
    names.update({f'corr_{axis}_ref0_l{i}': n for axis in 'xy' for i, n in PAIRS.items()})
    for name, n in names.items():
        for file in (final, snap):
            h = file.Get(name)
            require(h.GetEntries() == n and h.Integral() == n, f'{name}: wrong entries or overflow')
    for file in (final, snap):
        h = file.Get('layer_quality')
        require([h.GetBinContent(i+1, 1) for i in range(6)] == missing and h.Integral() == sum(missing),
                'Wrong active/inactive quality counts')
        bins = [file.Get('timeframes').GetBinContent(i) for i in range(1, 5)]
        require(bins == [1000, sum(not f['hits'] for f in frames), 0, 1000], bins)
    report = dict(sha256=SHA256, active_layer_mask=MASK, processed=1000, raw_hits=sum(HITS),
                  rec_hits=sum(HITS), no_raw_hits=missing, timeframe_bins=bins,
                  histograms=names, latest_snapshot=latest['snapshot_id'])
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'receive', 'send', 'verify'])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--input', type=Path)
    parser.add_argument('--build', type=Path, default=Path('build/mosaix_step62'))
    parser.add_argument('--rate', type=float, default=25)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action == 'prepare':
        if not args.input:
            parser.error('prepare requires --input')
        data = args.input.read_bytes()
        frames, missing = inspect(data)
        root.mkdir()
        with (root / 'frames.jsonl').open('xb') as stream:
            stream.write(data)
        print(len(frames), HITS, PAIRS, 'active layer no-hit counts', missing, SHA256)
    elif args.action == 'receive':
        receive(root, args.build.resolve())
    elif args.action == 'send':
        send(root, args.build.resolve(), args.rate)
    else:
        verify(root)


if __name__ == '__main__':
    main()

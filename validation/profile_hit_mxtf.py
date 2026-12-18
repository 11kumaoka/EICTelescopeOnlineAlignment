"""Profile identical unpaced MXTF payloads, one downstream configuration at a time."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
from time import monotonic_ns

from geometry.mosaix import Geometry
from mosaixReplayer.hit_pipeline import HitPipeline
from research_common import write_json
from validation.check_direct_mxcr import wait_ready
from validation.check_hit_mxtf import WIDTH, fixture, rows

STAGES = ('transport', 'rechit', 'identify', 'track', 'monitor', 'root', 'both')


def ms(values):
    """Median and 95th percentile of monotonic-clock differences in ns."""
    v = sorted(values)
    return [round(v[int(len(v)*q)]/1e6, 4) for q in (.5, .95)]


def build_input(out, seconds):
    layers = tuple(range(6))
    times = fixture(out, layers, seconds*20000, 2500)
    chunks = []
    for i in layers:
        raw = (out / f'layer{i}.mxcr').read_bytes()
        for r in rows(out / f'layer{i}.jsonl'):
            start = r['offset']
            chunks.append((r['scheduled_ps'], i, raw[start:start+r['length']]))
    chunks.sort()
    config = json.loads((out / 'input.json').read_text())
    pipeline = HitPipeline(config['layers'], WIDTH, lambda r: None,
                           dict(width=600, buffer=dict(max_hold_s=60.), calibration=dict(timeout_s=60.)))
    payloads = []
    audit_ns = 0

    def publish(parent, wire, now):
        nonlocal audit_ns
        t = monotonic_ns()
        json.dumps(parent, separators=(',', ':'))
        payloads.append((json.dumps(wire, separators=(',', ':'))+'\n').encode())
        audit_ns += monotonic_ns()-t

    start = monotonic_ns()
    for _, i, raw in chunks:
        pipeline.feed(monotonic_ns(), i, raw, publish)
    for i in layers:
        pipeline.feed(monotonic_ns(), i, b'', publish)
    pipeline.finish(monotonic_ns(), publish)
    elapsed = monotonic_ns()-start
    n = len(payloads)
    if pipeline.pixels != len(times)*6 or n != pipeline.count:
        raise ValueError('Builder counts')
    return payloads, dict(frames=n, hits=pipeline.pixels, particles=len(times),
                          builder_s=elapsed/1e9, builder_hz=n*1e9/elapsed,
                          without_json_hz=n*1e9/(elapsed-audit_ns), json_s=audit_ns/1e9)


def receiver(build, out, stage, hwm, *, paced=False, audit=False):
    if stage == 'transport':
        return [build / 'MosaixStageSink']
    fit = stage not in ('rechit', 'identify')
    plugins = ['log', 'TelescopeStreaming', 'dd4hep', 'evaluator', 'acts',
               'algorithms_init', 'beam', 'MosaixSplitting']
    geometry = (out if paced else out.parent) / 'geometry.xml'
    args = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=1',
            f'-Pdd4hep:xml_files={geometry}', '-Pacts:MaterialMap=',
            f'-Ptelescope_zmq_source:high_water_mark={hwm}',
            '-Ptelescope_zmq_source:run_id=profile', '-Ptelescope_zmq_source:run_number=42',
            f'-Ptelescope_zmq_source:integration_window_ps={WIDTH}',
            f'-Ptelescope_zmq_source:ready_file={out}/ready.json',
            f'-Ptelescope_zmq_source:eos_file={out}/eos.json', f'-Pstage:output={out}/done.txt']
    if stage == 'rechit':
        args.extend(['-PMosaixSplitting:reconstructOnly=1', '-Pstage:parent=1'])
    if fit:
        plugins.append('MosaixTracking')
        args.extend(['-Pmosaix_seed_tracks=1', '-Pstage:fit=1'])
    plugins.append('MosaixStageTimer')
    if stage in ('monitor', 'both'):
        plugins.append('MosaixMonitoring')
        args.append(f'-PMosaixMonitoring:output={out}/monitor.root')
    if stage in ('root', 'both'):
        plugins.append('podio')
        args.extend([f'-Ppodio:output_file={out}/reco.root',
                     '-Ppodio:output_collections=EventHeader,MosaixRawHits,MosaixRecHits,MosaixMeasurements,'
                     'MosaixSeeds,MosaixSeedParameters,MosaixTrajectories,MosaixTrackParameters,MosaixTracks'])
    if audit:
        plugins.extend(['MosaixParentAudit', 'MosaixChildAudit'])
        args.extend(['-Pmosaix_audit:check_rec_hits=1', '-Pmosaix_child_audit:check_seeds=1',
                     f'-Pmosaix_audit:output={out}/events.jsonl',
                     f'-Pmosaix_child_audit:output={out}/children.jsonl',
                     f'-Pmosaix_tracking_audit:output={out}/tracks.jsonl'])
    return args + ['-Pplugins='+','.join(plugins), 'mosaix-mxtf-ack:tcp://127.0.0.1:*']


def measure(build, out, stage, payloads, expected, hwm):
    out.mkdir()
    env = os.environ | {k: f'{build}:{os.getenv(k, "")}' for k in ('LD_LIBRARY_PATH', 'JANA_PLUGIN_PATH')}
    sink = stage == 'transport'
    starts = []
    with (out / 'receiver.log').open('x') as log, subprocess.Popen(
            receiver(build, out, stage, hwm), env=env, stderr=log,
            stdout=subprocess.PIPE if sink else log, text=True) as proc:
        try:
            if sink:
                endpoint = proc.stdout.readline().strip()
            else:
                ready = out / 'ready.json'
                wait_ready(ready, proc)
                endpoint = json.loads(ready.read_text())['bound_endpoint']
            command = [build / 'streaming_zeromq/MosaixMxtfSender', endpoint, '42', out / 'ack.txt']
            with subprocess.Popen(command, stdin=subprocess.PIPE, bufsize=0, stderr=log) as sender:
                for line in payloads:
                    starts.append(monotonic_ns())
                    if sender.stdin.write(line) != len(line):
                        raise RuntimeError('Short sender write')
                sender.stdin.write(f'EOS {len(starts)}\n'.encode())
                sender.stdin.close()
                if sender.wait(timeout=120):
                    raise RuntimeError('Sender failed')
            if proc.wait(timeout=120):
                raise RuntimeError('Receiver failed')
            end = monotonic_ns()
            if sink and proc.stdout.readline().split() != [str(len(starts)), str(expected['hits'])]:
                raise ValueError('Transport counts')
        finally:
            if proc.poll() is None:
                proc.kill()
    (out / 'starts.txt').write_text(''.join(f'{s}\n' for s in starts))
    acks = [list(map(int, line.split())) for line in (out / 'ack.txt').read_text().splitlines()]
    if [k for k, t in acks] != list(range(len(starts))):
        raise ValueError('ACK sequence')
    ack = [t for k, t in acks]


    n = len(starts)
    result = dict(stage=stage, hwm=None if sink else hwm, frames=n, elapsed_s=(end-starts[0])/1e9,
                  hz=n*1e9/(end-starts[0]), ack_hz=(n-1)*1e9/(ack[-1]-ack[0]),
                  ack_ms=ms(t-s for t, s in zip(ack, starts)))
    if not sink:
        eos = json.loads((out / 'eos.json').read_text())
        done = [list(map(int, line.split())) for line in (out / 'done.txt').read_text().splitlines()]
        parent = stage == 'rechit'
        events = n if parent else expected['particles']
        objects = expected['hits'] if stage in ('rechit', 'identify') else events
        if (eos['data_messages_emitted'] != n or sum(row[4] for row in done) != objects
                or sorted(row[1] for row in done) != list(range(events))):
            raise ValueError((stage, 'event count', len(done), events))
        last = {}
        for tf, event, begin, finish, size in done:
            last[tf] = max(last.get(tf, 0), finish)
        if not parent:
            wanted = Counter(doc['timeframe_id'] for doc in map(json.loads, payloads)
                             for hit in doc['hits'] if hit[0] == 0)
            if Counter(row[0] for row in done) != wanted:
                raise ValueError('TF assignment')
        result.update(completed=len(last), objects=objects,
                      done_ms=ms(t-starts[k] for k, t in last.items()),
                      ack_to_done_ms=ms(t-ack[k] for k, t in last.items()),
                      done_hz=n*1e9/(max(last.values())-starts[0]),
                      collection_s=sum(row[3]-row[2] for row in done)/1e9,
                      drain_s=(end-max(last.values()))/1e9)
    return result


def live(out, build, seconds, hwm, audit):
    """Include the paced replayer, actual Builder, disk journals, EOS and ROOT close."""
    from validation.check_hit_mxtf import run
    out.mkdir()
    times = fixture(out, tuple(range(6)), seconds * 20000, 2500)
    command = receiver(build, out, 'both', hwm, paced=True, audit=audit)
    peak = run(out, build, 1., receiver_command=command)
    end = monotonic_ns()
    b = out / 'builder'
    summary = json.loads((b / 'summary.json').read_text())
    ack = [int(line.split()[1]) for line in (b / 'acks.txt').read_text().splitlines()]
    starts = [row['boundary_received_ns'] for row in rows(b / 'latencies.jsonl')]
    last = {}
    events = Counter()
    n = 0
    for line in (out / 'done.txt').read_text().splitlines():
        tf, event, start, finish, tracks = map(int, line.split())
        last[tf] = max(last.get(tf, 0), finish)
        events[tf] += 1
        n += tracks
    frames = summary['frames']
    origin = min(-s for s in summary['offsets'].values())//12
    if (n != len(times) or len(ack) != frames or len(starts) != frames
            or events != Counter(t//12-origin for t in times)
            or json.loads((out / 'eos.json').read_text())['data_messages_emitted'] != frames):
        raise ValueError('Live counters')
    first = summary['first_receive_ns']
    return dict(frames=frames, tracks=n, eic_peak_kib=peak, hwm=hwm, audit=audit,
                elapsed_s=(end-first)/1e9, hz=frames*1e9/(end-first),
                to_last_fit_s=(max(last.values())-first)/1e9,
                ack_ms=ms(ack[k]-starts[k] for k in last),
                done_ms=ms(t-starts[k] for k, t in last.items()),
                ack_to_done_ms=ms(t-ack[k] for k, t in last.items()),
                done_by_second=[ms(t-first-(k+origin+1)*12*WIDTH//1000
                                   for k, t in last.items() if (k+origin)*12//20000 == sec)
                                for sec in range(seconds)])


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--build', type=Path, default=Path('build/hit'))
    p.add_argument('--seconds', type=int, default=3)
    p.add_argument('--stages', nargs='+', choices=STAGES, default=STAGES)
    p.add_argument('--hwm', type=int, default=10)
    p.add_argument('--live', choices=('standard', 'audit'))
    args = p.parse_args()
    if args.seconds < 1 or args.hwm < 1:
        p.error('Expected positive duration and high water mark')
    root = args.output.resolve()
    if args.live:
        result = live(root, args.build.resolve(), args.seconds, args.hwm, args.live == 'audit')
        write_json(root / 'result.json', result)
        print(result)
        raise SystemExit
    root.mkdir()
    Geometry().write_xml(root / 'geometry.xml', acts_metadata=True)
    payloads, expected = build_input(root, args.seconds)
    write_json(root / 'builder.json', expected)
    print(expected, flush=True)
    for stage in args.stages:
        result = measure(args.build.resolve(), root / stage, stage, payloads, expected, args.hwm)
        write_json(root / stage / 'result.json', result)
        print(result, flush=True)

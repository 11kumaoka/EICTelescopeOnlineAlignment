"""Trigger-free TCP replay through the direct MXTF builder, ACTS and PODIO."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

from geometry.mosaix import Geometry, encode
from mosaixReplayer.mxcr_export import data_record, header
from research_common import digest, write_json
from validation.check_direct_mxcr import endpoints, peak_kib, wait_ready
from validation.check_hit_buffer import heartbeat
from validation.check_hit_time import PROFILE, TRUTH

WIDTH = 50_000_000


def fixture(out, layers, duration, beam_hz):
    rng = random.Random(1729)
    # Two high-statistics calibration samples, then sparse straight tracks.
    times = sorted(set(rng.sample(range(1024, 3024), 150)
                       + rng.sample(range(6096, 8096), 150)
                       + list(range(10010, duration-300, 200))))
    if beam_hz:
        times = sorted(rng.sample(range(300, duration-300), beam_hz * (duration//20000)))
    sources, rows = [], []
    for i, endpoint in zip(layers, endpoints()):
        chip = f'layer{i}'
        raw, index = out / f'{chip}.mxcr', out / f'{chip}.jsonl'
        meta = dict(source=dict(chip_name=chip), tiles=['UTA[0,1,0]'],
                    acquisition=dict(clock_hz=40000000, sync_interval_cycles=2000,
                                     zero_suppression=True))
        with raw.open('xb') as f, index.open('x') as schedule:
            def emit(payload, when):
                print(json.dumps(dict(offset=f.tell(), length=len(payload),
                                      scheduled_ps=when*WIDTH)), file=schedule)
                f.write(payload)
            emit(header(meta), 0)
            for end in range(2000, duration+1, 2000):
                data = bytearray()
                for j, t in enumerate(times):
                    w = t + TRUTH[i]
                    if end-2000 <= w < end:
                        data.extend(data_record(1, w, j, [(100+j%30, 30)], PROFILE, tag_offset=0))
                emit(data + heartbeat(end), end)
        sources.append(dict(chip=chip, layer=i, endpoint=endpoint, method='connect',
                            file=raw.name, index=index.name, sha256=digest(raw),
                            index_sha256=digest(index)))
        rows.append(dict(layer=i, endpoint=endpoint, active_gta=[1], zero_suppression=True,
                         gta_to_logical_tile=[1, 0, *range(2, 12)]))
    write_json(out / 'send.json', dict(sources=sources))
    write_json(out / 'input.json', dict(active_layers=layers, layers=rows))
    return times


@contextmanager
def launch(out, name, args, env=None):
    with (out / (name+'.log')).open('x') as log, subprocess.Popen(
            args, stdout=log, stderr=subprocess.STDOUT, env=env) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()


def run(out, build, speed, *, receiver_command=None):
    Geometry().write_xml(out / 'geometry.xml', acts_metadata=True)
    env = os.environ | {k: f'{build}:{os.getenv(k, "")}' for k in ('LD_LIBRARY_PATH', 'JANA_PLUGIN_PATH')}
    ready = out / 'ready.json'
    command = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=1',
               '-Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,'
               'MosaixSplitting,MosaixParentAudit,MosaixChildAudit,MosaixTracking,podio,MosaixMonitoring',
               f'-PMosaixMonitoring:output={out}/monitor.root',
               f'-Pdd4hep:xml_files={out}/geometry.xml', '-Pacts:MaterialMap=',
               '-Pmosaix_seed_tracks=1', '-Pmosaix_child_audit:check_seeds=1',
               '-Pmosaix_audit:check_rec_hits=1', f'-Pmosaix_audit:output={out}/events.jsonl',
               f'-Pmosaix_child_audit:output={out}/children.jsonl',
               f'-Pmosaix_tracking_audit:output={out}/tracks.jsonl',
               f'-Ppodio:output_file={out}/reco.root',
               '-Ppodio:output_collections=EventHeader,MosaixRawHits,MosaixRecHits,MosaixMeasurements,MosaixSeeds,MosaixSeedParameters,'
               'MosaixTrajectories,MosaixTrackParameters,MosaixTracks,MosaixTrackLinks',
               '-Ptelescope_zmq_source:run_id=hit', '-Ptelescope_zmq_source:run_number=42',
               f'-Ptelescope_zmq_source:integration_window_ps={WIDTH}',
               f'-Ptelescope_zmq_source:ready_file={ready}', f'-Ptelescope_zmq_source:eos_file={out}/eos.json',
               'mosaix-mxtf-ack:tcp://127.0.0.1:*']
    if json.loads((out / 'input.json').read_text())['active_layers'] == list(range(5)):
        command.insert(-1, '-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask=31')
    py = [sys.executable, '-B', '-m']
    with ExitStack() as stack:
        eic = stack.enter_context(launch(out, 'eic', receiver_command or command, env))
        wait_ready(ready, eic)
        endpoint = json.loads(ready.read_text())['bound_endpoint']
        builder = stack.enter_context(launch(out, 'builder', py + [
            'mosaixReplayer.direct_mxcr_zmq', '--sync-mode', 'hit-correlation',
            '--input-config', out / 'input.json', '--output-dir', out / 'builder',
            '--mxtf-sender', build / 'streaming_zeromq/MosaixMxtfSender',
            '--mxtf-ready', ready, '--output-endpoint', endpoint, '--run-number', '42',
            '--idle-ms', '60000']))
        wait_ready(out / 'builder/ready.json', builder)
        replay = stack.enter_context(launch(out, 'replay', py + [
            'mosaixReplayer.mxcr_filesink', 'send', out / 'send.json', '--end-marker',
            '--speed', str(speed)]))
        peak = 0
        deadline = time.monotonic()+240
        while True:
            peak = max(peak, peak_kib(eic.pid))
            codes = [p.poll() for p in (replay, builder, eic)]
            if any(codes) or time.monotonic() > deadline:
                raise RuntimeError((out, codes))
            if None not in codes:
                return peak
            time.sleep(.05)



def rows(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream]


def verify_tracks(out, children, tracks):
    """Compare the re-opened PODIO file to the resolved ACTS container per PhysicsEvent."""
    from math import isclose
    from podio import reading

    keys = {c['physicsEventNumber']: (c['tfID'], c['eventID']) for c in children}
    expected = {(t['tfID'], t['eventID']): t['resolvedTracks'] for t in tracks}
    reader = reading.get_reader(str(out / 'reco.root'))
    errors = {}
    count = 0

    def check(field, value, reference):
        if not isclose(value, reference, rel_tol=2e-6, abs_tol=1e-7):
            raise ValueError((key, field, value, reference))
        errors[field] = max(errors.get(field, 0.), abs(value-reference))

    for frame in reader.get('events'):
        key = keys.pop(frame.get('EventHeader')[0].getEventNumber())
        resolved = expected.pop(key)
        fitted = frame.get('MosaixTracks')
        trajectories = frame.get('MosaixTrajectories')
        params = frame.get('MosaixTrackParameters')
        seeds = frame.get('MosaixSeeds')
        if len(trajectories) != len(resolved) or len(params) != len(resolved):
            raise ValueError((key, 'unexpected number of trajectories or parameters'))
        for i, (fit, ref) in enumerate(zip(fitted, resolved, strict=True)):
            count += 1
            trajectory = fit.getTrajectory()
            if (trajectory != trajectories[i] or trajectory.getSeed() != seeds[ref['seed']]
                    or trajectory.getNMeasurements() != ref['measurements']
                    or trajectory.getNOutliers() != ref['outliers']
                    or fit.getNdf() != ref['ndf'] or len(trajectory.getTrackParameters()) != 1
                    or trajectory.getTrackParameters()[0] != params[i]):
                raise ValueError((key, 'invalid trajectory or relations'))
            indices = sorted(m.getHits()[0].getObjectID().index for m in fit.getMeasurements())
            if indices != sorted(ref['hitIndices']):
                raise ValueError((key, 'measurement links'))
            check('chi2', fit.getChi2(), ref['chi2'])
            for name, vec in [('positionMM', fit.getPosition()), ('momentumGeV', fit.getMomentum())]:
                for v, truth in zip((vec.x, vec.y, vec.z), ref[name], strict=True):
                    check(name, v, truth)
            p = params[i]
            values = (p.getLoc().a, p.getLoc().b, p.getPhi(), p.getTheta(), p.getQOverP(), p.getTime())
            for name, v, target in zip(('loc0', 'loc1', 'phi', 'theta', 'qOverP', 'time'),
                                       values, ref['boundParameters'], strict=True):
                check(name, v, target/299.792458 if name == 'time' else target)
    if keys or expected:
        raise ValueError('Missing ROOT events')
    return dict(count=count, max_abs_error=errors)


def verify(out, layers, times, duration, peak, speed):
    from collections import Counter
    from statistics import median
    import ROOT

    b = out / 'builder'
    stats = json.loads((b / 'summary.json').read_text())
    eos = json.loads((out / 'eos.json').read_text())
    origin = min(-TRUTH[i] for i in layers) // 12
    count = (duration-min(TRUTH[i] for i in layers)+11)//12 - origin
    if (stats['offsets'] != {str(i): TRUTH[i] for i in layers}
            or stats['frames'] != count or eos['data_messages_emitted'] != count
            or eos['eos_sequence'] != count or stats['pixels'] != len(times)*len(layers)):
        raise ValueError((stats, eos))
    expected = Counter((t//12-origin, i, t+TRUTH[i], t, encode(i, 0, 100+j%30, 30))
                       for j, t in enumerate(times) for i in layers)
    events = sorted(rows(out / 'events.jsonl'), key=lambda r: r[0])
    parents = rows(b / 'parents.jsonl')
    actual = Counter()
    for k, (event, doc) in enumerate(zip(events, parents, strict=True)):
        frame = doc['frame']
        meta = json.loads(event[5])
        if (event[:4] != [k, 42, 0, 1] or frame['index'] != k or frame['calibration_id'] != 1
                or frame['begin'] != (origin+k)*12 or frame['end'] != frame['begin']+12
                or meta['timeframe_id'] != k or 'trigger_ids' in meta
                or meta.get('active_layer_mask', 63) != sum(1 << i for i in layers)
                or event[7]['rec_hits'] != len(event[4])):
            raise ValueError(('TF identity or RecHit count', k))
        for rec, raw, stamp in zip(frame['records'], event[4], event[6], strict=True):
            i, local, w = rec['layer'], rec['local'], rec['corrected']
            rel = w-frame['begin']
            if (rec['gta'] != 1 or rec['hits'] != 1 or not 0 <= rel < 12
                    or raw[1:] != [1, rel*WIDTH] or stamp[:3] != [i, rel, rel*WIDTH]):
                raise ValueError(('relative timing', k))
            actual[k, i, local, w, raw[0]] += 1
    if len(events) != count or expected != actual or stats['empty_frames'] != sum(not e[4] for e in events):
        raise ValueError('Missing, altered or duplicated input')
    children = rows(out / 'children.jsonl')
    tracks = rows(out / 'tracks.jsonl')
    def ids(records):
        return Counter((x['tfID'], x['eventID']) for x in records)
    fits = sum(len(t['tracks']) for t in tracks)
    resolved = sum(len(t['resolvedTracks']) for t in tracks)
    if (not fits or ids(children) != ids(tracks) or any(n != 1 for n in ids(children).values())
            or any('triggerIds' in c for c in children)):
        raise ValueError(('Tracking or identification', len(children), fits))
    if (Counter(c['tfID'] for c in children) != Counter(t//12-origin for t in times)
            or fits != len(times) or resolved != len(times)):
        raise ValueError('Straight track count or TF assignment mismatch')
    if tuple(layers) == tuple(range(5)):
        if any(t['alignmentDecisions'] != ['accepted'] or len(t['alignmentTracks']) != 1
               or t['alignmentTracks'][0]['measurements'] != 5 for t in tracks):
            raise ValueError('Five-layer track selection mismatch')
    root = ROOT.TFile.Open(str(out / 'reco.root'))
    tree = root.Get('events')
    if (not tree or tree.GetEntries() != len(children)
            or any(not tree.GetBranch(name) for name in
                   ('EventHeader', 'MosaixRawHits', 'MosaixRecHits', 'MosaixMeasurements', 'MosaixSeeds'))):
        raise ValueError('PODIO output mismatch')
    root.Close()

    ack = [list(map(int, line.split())) for line in (b / 'acks.txt').read_text().splitlines()]
    latencies = rows(b / 'latencies.jsonl')
    if [a[0] for a in ack] != list(range(count)) or len(latencies) != count:
        raise ValueError('Missing ACK timing')
    # Exclude calibration release and EOS drain. Measure from arrival of the
    # chunk advancing the slowest clock, including waiting in the input queue.
    def latency(row):
        return (ack[row['index']][1]-row['boundary_received_ns'])/1e6
    live = [r for r in latencies if 10000 <= parents[r['index']]['frame']['begin'] < duration-300]
    delays = sorted(map(latency, live))
    steady = [r for r in live if parents[r['index']]['frame']['begin'] >= 40000]
    steady_stats = {}
    if steady:
        values = sorted(map(latency, steady))
        first, last = steady[0]['index'], steady[-1]['index']
        if speed == 1.:
            elapsed = sorted((ack[k][1]-stats['first_receive_ns'])/1e6
                             - parents[k]['frame']['end']*WIDTH/1e9 for k in range(first, last+1))
            steady_stats.update(grid_p50_ms=median(elapsed), grid_p95_ms=elapsed[int(.95*len(elapsed))])
        steady_stats.update(p50_ms=median(values), p95_ms=values[int(.95*len(values))],
                            rate=(last-first)*1e9/(ack[last][1]-ack[first][1]))
    result = dict(root_tracks=verify_tracks(out, children, tracks), steady=steady_stats,
                  frames=count, empty=stats['empty_frames'], pixels=sum(actual.values()),
                  initial_pixels=sum(n for (_, _, local, _, _), n in actual.items() if local < 10000),
                  events=len(children), fits=fits, resolved=resolved,
                  sync_s=stats['synchronization_s'], elapsed_s=stats['elapsed_s'],
                  rate=count/stats['elapsed_s'], ack_rate=(count-1)*1e9/(ack[-1][1]-ack[0][1]),
                  live_frames=len(live), p50_ms=median(delays), p95_ms=delays[int(.95*len(delays))],
                  last_ms=latency(live[-1]), max_ms=max(delays), eic_peak_kib=peak,
                  builder_peak_kib=stats['builder_peak_rss_kib'],
                  sender_peak_kib=stats['mxtf_sender_peak_rss_kib'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--build', type=Path, default=Path('build/hit'))
    parser.add_argument('--output', type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--four', action='store_true')
    group.add_argument('--five', action='store_true')
    parser.add_argument('--speed', type=float, default=1.)
    parser.add_argument('--seconds', type=int, default=2)
    parser.add_argument('--beam-hz', type=int, default=0,
                        help='Uniform distinct particle Windows per second of run, 0 for sparse test')
    args = parser.parse_args()
    if args.seconds < 1 or not 0 <= args.beam_hz <= 19000:
        parser.error('Invalid duration or beam rate')
    out = args.output.resolve()
    out.mkdir()
    layers = (0, 1, 2, 4) if args.four else tuple(range(5 if args.five else 6))
    times = fixture(out, layers, 20000 * args.seconds, args.beam_hz)
    peak = run(out, args.build.resolve(), args.speed)
    result = verify(out, layers, times, 20000 * args.seconds, peak, args.speed)
    write_json(out / 'verified.json', result)
    print(result)

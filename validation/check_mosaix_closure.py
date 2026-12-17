"""Offline Pede closure with fixed MOSAIX digitization and independent reconstruction poses."""
import argparse
import csv
from collections import Counter
import json
from math import exp
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from calibration.alignment.mille import profile, records
from calibration.alignment.mosaix import LABELS
from calibration.alignment.versioned_pede import run_pede
from calibration.reconstruction.operations import environment
from geometry.mosaix import Geometry, decode, encode, load_config
from research_common import digest, stage, write_json
from validation.check_direct_mxcr import wait_ready

# Reconstruction minus simulation, in micrometres. Never update a pose from a fit.
CASES = {
    'nominal': {},
    'y': {2: (3, 0)},
    'z': {2: (0, -3)},
    'combined': {1: (2, -3), 2: (-3, 2), 3: (4, -2), 4: (-2, 3)},
}


def frame(index, hits):
    """One Geant4 primary per direct nominal-window TF, including empty events."""
    layers = {}
    for layer in range(6):
        source = f'layer{layer}'
        rows = []
        for hit in hits:
            plane, tile, col, row = decode(hit['cell_id'])
            if plane == layer:
                rows.append(dict(source_id=source, sequence=index, tile=tile, pixel_x=col,
                                 pixel_z=row, signal=1))
        window = dict(absolute_window=index, relative_window=index, hits=rows, late_hits=[],
                      nominal_start_seconds=[2000*index, 40000000])
        layers[source] = dict(issues=[], window_begin=index, window_end=index+1, first_trigger_window=0,
                              sync_interval_cycles=2000, clock_hz=40000000, windows=[window] if rows else [])
    return dict(schema='mosaix-parent-mxcr-v1', time_basis='nominal_window', run=42,
                frame=dict(index=index, trigger_ids=[index+1, index+2], layers=layers,
                           has_late_data=False, occupancy='nonempty' if hits else 'empty',
                           publication=dict(reason='grace', pending_layers=[])))


def reconstruction_config(offsets):
    config = load_config()
    config['updates'] = [{str(layer): dict(translation_mm=[0, y/1000, z/1000],
                                          rotation_vector_rad=[0, 0, 0])
                          for layer, (y, z) in offsets.items()}]
    return config


def reconstruction_geometry(offsets, output):
    reco = Geometry(reconstruction_config(offsets), pose='corrected')
    truth = Geometry()
    for layer in range(6):
        for tile in range(12):
            delta = np.subtract(reco.tile_pose(layer, tile).translation, truth.tile_pose(layer, tile).translation)
            np.testing.assert_allclose(delta*1000, [0, *offsets.get(layer, (0, 0))], atol=1e-9)
    reco.write_xml(output, acts_metadata=True)


def reconstruct(build, provider, directory, stream, count, cut, *, workers=4, extra=(), live=None):
    ready = directory/'ready.json'
    env = environment(build)
    env['LD_PRELOAD'] = str(provider)
    with TemporaryDirectory() as tmp, (directory/'eicrecon.log').open('x') as log:
        endpoint = f'ipc://{tmp}/closure'
        # Schedule the boundary after EOS so all events have the immutable v0 geometry.
        command = ['eicrecon', '-Pplugins_to_ignore=default', f'-Pnthreads={workers}',
                   '-Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,'
                   'MosaixSplitting,MosaixTracking,MosaixMille',
                   f'-Pdd4hep:xml_files={directory}/reconstruction.xml', '-Pacts:MaterialMap=',
                   '-Pmosaix_seed_tracks=1', '-PMosaixSplitting:eventAlignment=1',
                   f'-Ptelescope_zmq_source:alignment_first_sequence={count}',
                   f'-Ptelescope_zmq_source:alignment_volume={encode(4, 0, 0, 0)}',
                   '-Ptelescope_zmq_source:run_id=closure', f'-Ptelescope_zmq_source:ready_file={ready}',
                   f'-Ptelescope_zmq_source:eos_file={directory}/eos.json',
                   f'-Pmosaix_tracking_audit:output={directory}/tracks.jsonl',
                   f'-PMosaixMille:output={directory}/mille',
                   f'-PMosaixTracking:MosaixCKF:Chi2CutOff={cut}', *extra, 'mosaix-tf-ack:'+endpoint]
        if live:
            command = [arg for arg in command if not arg.startswith((
                '-Ptelescope_zmq_source:alignment_volume=', '-Ptelescope_zmq_source:alignment_first_sequence=',
                '-Ptelescope_zmq_source:run_id=closure'))]
        sender = [str(build/'streaming_zeromq/MosaixTimeframeSender'), endpoint, '42']
        write_json(directory/'replay.json', dict(receiver=command, sender=sender, sha256=digest(stream)))
        with subprocess.Popen(command, env=env, cwd=directory, stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
                wait_ready(ready, proc)
                if live:
                    live(proc, sender)
                else:
                    with stream.open('rb') as data:
                        subprocess.run(sender, stdin=data, check=True, timeout=600)
                if proc.wait(timeout=120):
                    raise RuntimeError(f'EICrecon failed in {directory}')
            finally:
                if proc.poll() is None:
                    proc.kill()
    eos = json.loads((directory/'eos.json').read_text())
    if eos['data_messages_emitted'] != count or eos['eos_sequence'] != count:
        raise ValueError('Incomplete replay')


def audit(directory, count):
    tracks = {}
    decisions = Counter()
    ckf = resolved = 0
    for line in (directory/'tracks.jsonl').read_text().splitlines():
        event = json.loads(line)
        key = event['tfID'], event['eventID']
        if key in tracks or not 0 <= key[0] < count:
            raise ValueError('Duplicate or invalid PhysicsEvent')
        tracks[key] = len(event['alignmentTracks'])
        decisions.update(event['alignmentDecisions'])
        ckf += len(event['tracks'])
        resolved += len(event['resolvedTracks'])
    by_record = {}
    for line in (directory/'mille/events.jsonl').read_text().splitlines():
        e = json.loads(line)
        if e['version'] != 0 or e['sequence'] != e['tf'] or len(e['tracks']) != tracks.pop((e['tf'], e['event'])):
            raise ValueError('Mille/selection mismatch')
        for t in e['tracks']:
            if t['record'] in by_record:
                raise ValueError('Duplicate record')
            by_record[t['record']] = e['tf']
    if tracks or resolved != decisions.total() or set(by_record) != set(range(decisions['accepted'])):
        raise ValueError('Missing selection or record')
    return by_record, dict(particles=count, ckf=ckf, resolved=resolved, decisions=dict(decisions),
                           acceptance=decisions['accepted']/resolved, yield_per_primary=len(by_record)/count)


def probability(x):
    """Upper tail for a joint eight-parameter chi-squared test."""
    u = x/2
    return exp(-u)*(1+u+u**2/2+u**3/6)


def solve(directory, build, offsets, by_record, clean):
    binary = directory/'mille/v0.bin'
    labels = list(LABELS)
    surfaces = json.loads((directory/'mille/surfaces.json').read_text())
    if len(surfaces) != 72:
        raise ValueError('Missing MOSAIX sensor mapping')
    for sensor in surfaces:
        expected = {'global_'+axis.lower(): label for label, (layer, axis) in LABELS.items()
                    if layer == sensor['layer']}
        if sensor['labels'] != expected:
            raise ValueError('Mille labels do not match reconstruction geometry')
    before = digest(binary)
    points = []
    for block in records(binary):
        if len(block) != 12 or {key for row in block for key in row[3]} != set(labels):
            raise ValueError('Unexpected MOSAIX record')
        points.append(profile(block, labels))
    if not points or len(points) != len(by_record):
        raise ValueError('Mille count mismatch')
    info, rhs, chi = map(np.array, zip(*points))
    normal = info.sum(axis=0)
    rank = int(np.linalg.matrix_rank(normal))
    if rank != 8 or not np.all(np.isfinite(rhs)):
        raise ValueError('Invalid data-only normal equations')
    covariance = np.linalg.inv(normal)
    fit = np.linalg.solve(normal, rhs.sum(axis=0))
    # Cluster the score by original primary (several tracks can share a TF).
    scores = {}
    for i, score in enumerate(rhs - info @ fit):
        scores[by_record[i]] = scores.get(by_record[i], 0.) + score
    influence = np.array(list(scores.values())) @ covariance
    robust = influence.T @ influence
    job = stage(directory, 'pede')
    fitted, status, _ = run_pede(binary, before, job, labels, build, 120,
                                 {'reconstruction_sha256': digest(directory/'reconstruction.xml')})
    errors = {int(t[0]): float(t[4]) for line in (job/'millepede.res').read_text().splitlines()
              if (t := line.split()) and t[0].isdigit()}
    if set(fitted) != set(labels) or 'No rank defect of the symmetric matrix' not in (job/'millepede.log').read_text():
        raise ValueError('Pede failed to resolve the full label set')
    estimates = np.array([fitted[k] for k in labels])
    if not np.allclose(estimates, fit, rtol=1e-4, atol=1e-9):
        raise ValueError('Pede differs from the independent data-only solution')
    if not np.allclose([errors[k] for k in labels], np.sqrt(covariance.diagonal()), rtol=1e-4, atol=0):
        raise ValueError('Unexpected Pede errors')
    # Compare like-for-like trajectories without conditioning on their residuals.
    multiplicity = Counter(by_record.values())
    shared = {tf: (info[i], rhs[i]) for i, tf in by_record.items() if tf in clean and multiplicity[tf] == 1}
    truth = np.array([-offsets.get(layer, (0, 0))['YZ'.index(axis)]/1000 for layer, axis in LABELS.values()])
    result = []
    for i, (label, (layer, axis)) in enumerate(LABELS.items()):
        result.append(dict(label=label, layer=layer, axis=axis, injected_mm=-truth[i],
                           expected_mm=truth[i], pede_mm=fitted[label], error_mm=errors[label],
                           delta_mm=fitted[label]-truth[i], independent_mm=fit[i],
                           formal_mm=np.sqrt(covariance[i, i]), robust_mm=np.sqrt(robust[i, i])))
    formal_chi = (fit-truth) @ normal @ (fit-truth)
    robust_chi = (fit-truth) @ np.linalg.solve(robust, fit-truth)
    summary = dict(rank=rank, eigenvalues_per_mm2=np.linalg.eigvalsh(normal).tolist(),
                condition=np.linalg.cond(normal), records=len(points), binary_sha256=before,
                chi2=chi.sum()-fit @ normal @ fit, ndf=8*len(points)-8,
                formal_wald=formal_chi, formal_p=probability(formal_chi),
                robust_wald=robust_chi, robust_p=probability(robust_chi),
                pede_status=status[0], max_solution_difference_mm=max(abs(estimates-fit)), parameters=result)
    return summary, shared, {tf: influence[i] for i, tf in enumerate(scores)}


def paired(nominal, current, result, baseline):
    """Estimate paired response and its uncertainty accounting for reused input."""
    ref, score0 = nominal
    trial, score1 = current
    common = sorted(ref.keys() & trial.keys())
    def refit(sample):
        matrices, vectors = zip(*(sample[i] for i in common))
        return np.linalg.solve(np.sum(matrices, axis=0), np.sum(vectors, axis=0))
    matched = refit(trial) - refit(ref)
    diffs = np.array([score1.get(i, 0.) - score0.get(i, 0.) for i in score0.keys() | score1.keys()])
    sigma = np.sqrt((diffs**2).sum(axis=0))
    result['matched_tracks'] = len(common)
    for i, (p, initial) in enumerate(zip(result['parameters'], baseline['parameters'], strict=True)):
        response = p['pede_mm'] - initial['pede_mm']
        p.update(response_mm=response, response_error_mm=sigma[i],
                 response_delta_mm=response-p['expected_mm'], matched_response_mm=matched[i])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('output', 'build', 'provider', 'digitization'):
        parser.add_argument('--'+arg, type=Path, required=True)
    parser.add_argument('--cut', type=float, default=15.)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    data = json.loads(args.digitization.read_text())
    count = data['event_count']
    if any(e['event_index'] != i for i, e in enumerate(data['events'])):
        raise ValueError('Unexpected ordering of saved primaries')
    Geometry().write_xml(root/'simulation.xml')
    if digest(root/'simulation.xml') not in data['input_sha256'].values() or len(data['events']) != count:
        raise ValueError('Expected digitization with the nominal MOSAIX geometry')
    stream = root/'input.jsonl'
    with stream.open('x') as output:
        for index, event in enumerate(data['events']):
            print(json.dumps(frame(index, event['hits']), separators=(',', ':')), file=output)
        print('EOS', count, file=output)
    frozen = digest(stream)
    clean = {i for i, event in enumerate(data['events'])
             if sorted(decode(h['cell_id'])[0] for h in event['hits']) == list(range(6))}
    reports = {}
    for name, offsets in CASES.items():
        directory = stage(root, name)
        reconstruction_geometry(offsets, directory/'reconstruction.xml')
        reconstruct(args.build.resolve(), args.provider.resolve(), directory, stream, count, args.cut)
        if digest(stream) != frozen:
            raise ValueError('Replay input changed')
        by_record, stats = audit(directory, count)
        print(name, stats, flush=True)
        result, shared, influence = solve(directory, args.build.resolve(), offsets, by_record, clean)
        if name == 'nominal':
            nominal = shared, influence
        else:
            paired(nominal, (shared, influence), result, reports['nominal'])
        reports[name] = dict(stats=stats, **result)
        write_json(directory/'result.json', reports[name])
        print(name, result['max_solution_difference_mm'], result['robust_wald'], flush=True)
    with (root/'parameters.csv').open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['case', *reports['combined']['parameters'][0]])
        writer.writeheader()
        for name, report in reports.items():
            for parameter in report['parameters']:
                writer.writerow({'case': name, **parameter})
    write_json(root/'closure.json', dict(input_sha256=frozen, digitization_sha256=digest(args.digitization),
                                         ckf_chi2_cut=args.cut, cases=reports))


if __name__ == '__main__':
    main()

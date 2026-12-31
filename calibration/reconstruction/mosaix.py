"""Replay a frozen MOSAIX hit stream and verify the tracking and Mille audit journals."""
from collections import Counter
import json
import subprocess
import time
from tempfile import TemporaryDirectory

from calibration.reconstruction.operations import environment
from geometry.mosaix import encode
from research_common import digest, write_json
from validation.check_direct_mxcr import wait_ready


# Fixed EIC image (EDM4eic >= 8.7). All relation targets belong to the child frame.
PODIO_COLLECTIONS = ('EventHeader', 'MosaixRawHits', 'MosaixRecHits', 'MosaixMeasurements',
                     'MosaixSeeds', 'MosaixSeedParameters', 'MosaixTrajectories',
                     'MosaixTrackParameters', 'MosaixTracks', 'MosaixTrackLinks')


def tracking_parameters(cut):
    """Native tracking options shared by acquisition and all reconstruction passes."""
    return {'mosaix_seed_tracks': 1, 'MosaixSplitting:eventAlignment': 1,
            'MosaixTracking:MosaixCKF:Chi2CutOff': cut}


def split_parameters(config, *, pixel_mask=None, alignment_file=None, layer_mask=None, layer_count=6):
    """Translate resolved reconstruction settings to JANA without changing the manifest."""
    params = {
        'mosaix_split_timeframes': 1,
        'MosaixSplitting:MosaixHitReconstruction:enableClustering': int(config['clustering']),
        **{'MosaixTimeframeSplitter:' + key: value for key, value in config['unfolder'].items()},
    }
    if layer_count != 6:
        params['MosaixSplitting:layerCount'] = layer_count
    if 'min_track_layers' in config['tracking']:
        params['MosaixTracking:MosaixCKF:NumMeasurementsMin'] = config['tracking']['min_track_layers']
    if layer_mask is not None:
        params['MosaixTimeframeSplitter:tracking_layer_mask'] = layer_mask
        params['MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask'] = layer_mask
    if alignment_file is not None:
        params['MosaixSplitting:alignmentConfig'] = str(alignment_file)
    if pixel_mask is not None:
        params['MosaixSplitting:MosaixHitReconstruction:pixel_mask_file'] = str(pixel_mask)
    if 'integration_window_ps' in config:
        width_ns = config['integration_window_ps'] / 1000
        params['MosaixTimeframeSplitter:timeResolution_MOSAIX'] = width_ns
        params['MosaixSplitting:MosaixHitReconstruction:timeResolution'] = width_ns
    if 'beam_q_over_p' in config['tracking']:
        params['MosaixSplitting:MosaixSeeds:beamQOverP'] = config['tracking']['beam_q_over_p']
    if 'max_raw_hits_per_tf' in config:
        params['MosaixTimeframeSelection:max_raw_hits_per_tf'] = config['max_raw_hits_per_tf']
    return params


def alignment_selection(selection, layer_count=6):
    """Omit the native default of measuring every selected tracking layer."""
    if selection.get('min_layers', layer_count) == layer_count:
        return {}
    return {key: selection[key] for key in ('min_layers', 'require_endpoints', 'max_outliers')
            if selection.get(key)}


def podio_options(directory):
    return [f'-Ppodio:output_file={directory}/reconstructed.root',
            '-Ppodio:output_collections=' + ','.join(PODIO_COLLECTIONS)]


def reconstruct(build, provider, directory, stream, count, cut, *, workers=4, extra=(), live=None,
                source_plugin='TelescopeStreaming', frames_per_second=0, monitor=False, mxtf=False,
                stage_timer=False, child_audit=False, run_number=42, run_id='closure',
                write_podio=True, recovery=None, enhanced_tracking=None,
                integration_window_ps=50_000_000, layer_count=6):
    ready = directory/'ready.json'
    env = environment(build)
    env['LD_PRELOAD'] = str(provider)
    if recovery is not None:
        env['MOSAIX_RECOVERY_TRACKING'] = recovery
    if enhanced_tracking is not None:
        mode = '1' if enhanced_tracking else '0'
        env.update(MOSAIX_SHORT_SEEDS=mode, MOSAIX_TILE_RETRY=mode)
    with TemporaryDirectory() as tmp, (directory/'eicrecon.log').open('x') as log:
        endpoint = f'ipc://{tmp}/closure'
        # Schedule the boundary after EOS so all events have the immutable v0 geometry.
        command = ['eicrecon', '-Pplugins_to_ignore=default', f'-Pnthreads={workers}',
                   f'-Pplugins=log,{source_plugin},dd4hep,evaluator,acts,algorithms_init,beam,'
                   'MosaixSplitting,MosaixTracking,MosaixMille',
                   f'-Pdd4hep:xml_files={directory}/reconstruction.xml', '-Pacts:MaterialMap=',
                   *(f'-P{k}={v}' for k, v in tracking_parameters(cut).items()),
                   f'-Ptelescope_zmq_source:alignment_first_sequence={count}',
                   f'-Ptelescope_zmq_source:alignment_volume={encode(min(4, layer_count-1), 0, 0, 0)}',
                   f'-Ptelescope_zmq_source:run_id={run_id}', f'-Ptelescope_zmq_source:ready_file={ready}',
                   f'-Ptelescope_zmq_source:eos_file={directory}/eos.json',
                   f'-Pmosaix_tracking_audit:output={directory}/tracks.jsonl',
                   f'-PMosaixMille:output={directory}/mille',
                   *extra, 'mosaix-tf-ack:'+endpoint]
        if mxtf:
            command.insert(-1, f'-Ptelescope_zmq_source:run_number={run_number}')
            command.insert(-1, f'-Ptelescope_zmq_source:integration_window_ps={integration_window_ps}')
            command[-1] = 'mosaix-mxtf-ack:' + endpoint
        if write_podio:
            command[3] += ',podio'
            command[-1:-1] = podio_options(directory)
        if stage_timer:
            command[3] += ',MosaixStageTimer'
        if child_audit and not monitor:
            command[3] += ',MosaixChildAudit'
            command[-1:-1] = [f'-Pmosaix_child_audit:output={directory}/children.jsonl',
                              '-Pmosaix_child_audit:check_seeds=1']
        if monitor:
            command[3] += ',MosaixChildAudit,MosaixMonitoring'
            command[-1:-1] = [f'-Pmosaix_child_audit:output={directory}/children.jsonl',
                              '-PMosaixMonitoring:trackEnabled=1', '-PMosaixMonitoring:snapshotEnabled=1',
                              f'-PMosaixMonitoring:snapshotDirectory={directory}/snapshots',
                              f'-PMosaixMonitoring:output={directory}/monitoring.root']
        if live:
            command = [arg for arg in command if not arg.startswith((
                '-Ptelescope_zmq_source:alignment_volume=', '-Ptelescope_zmq_source:alignment_first_sequence=',
                f'-Ptelescope_zmq_source:run_id={run_id}'))]
        binary = 'MosaixMxtfSender' if mxtf else 'MosaixTimeframeSender'
        sender = [str(build/'streaming_zeromq'/binary), endpoint, str(run_number)]
        write_json(directory/'replay.json', dict(receiver=command, sender=sender, sha256=digest(stream)))
        with subprocess.Popen(command, env=env, cwd=directory, stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
                wait_ready(ready, proc)
                if mxtf:
                    from mosaixReplayer.mxtf import receiver_width
                    if receiver_width(json.loads(ready.read_text()), endpoint, run_number) != integration_window_ps:
                        raise ValueError(f'Expected {integration_window_ps} ps MXTF windows')
                if live:
                    live(proc, sender)
                elif frames_per_second:
                    with stream.open('rb') as data, subprocess.Popen(sender, stdin=subprocess.PIPE) as tx:
                        for i, row in enumerate(data, 1):
                            tx.stdin.write(row)
                            if i % 10 == 0:
                                tx.stdin.flush()
                                time.sleep(10/frames_per_second)
                        tx.stdin.close()
                        if tx.wait(timeout=120):
                            raise RuntimeError('Paced replay failed')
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

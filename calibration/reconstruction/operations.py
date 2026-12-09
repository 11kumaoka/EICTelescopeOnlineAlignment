"""EICrecon execution and immutable readout payload checks."""
import os
import json
import hashlib
import struct
import subprocess
import time
from pathlib import Path
from research_common import REPO, execute, stage, done, digest, prefix, write_json

MILLE_COLLECTOR_TIMEOUT_MS = 30000
MILLE_COLLECTOR_READY_SCHEMA = 'telescope-mille-batch-collector-ready-v1'
# Retained for readers of pre-Batch diagnostic artifacts; new runs use the
# per-Batch and session schemas below.
MILLE_COLLECTOR_REPORT_SCHEMA = 'telescope-mille-collector-report-v1'
MILLE_BATCH_REPORT_SCHEMA = 'telescope-mille-batch-report-v1'
MILLE_BATCH_COMPLETE_SCHEMA = 'telescope-mille-batch-complete-v1'
MILLE_COLLECTOR_SESSION_SCHEMA = 'telescope-mille-batch-session-v1'
SELECTED_BATCH_SCHEMA = 'telescope-selected-alignment-batch-v1'
DATA_REUSE_POLICY = 'replay_frozen_events_across_geometry'
PEDE_EXECUTION_CONDITION = 'durable_complete_batch'
GEOMETRY_TRANSITION_POLICY = 'restart_eicrecon_for_new_geometry'

def environment(build):
    env=os.environ.copy()
    env['LD_LIBRARY_PATH']=f'{prefix()}/lib:{build}:'+env.get('LD_LIBRARY_PATH','')
    env['JANA_PLUGIN_PATH']=str(build)+':'+env.get('JANA_PLUGIN_PATH','')
    env['PYTHONDONTWRITEBYTECODE']='1'
    return env


def channel_values(path):
    import ROOT
    from podio import reading
    reader=reading.get_reader(str(path));values=[]
    for frame in reader.get('events'):
        header=frame.get('EventHeader')[0]
        channels=frame.get('TelescopeChannels')
        values.append((int(header.getEventNumber()),[(int(h.getCellID()),int(h.getCharge()),int(h.getTimeStamp())) for h in channels]))
    return values


def channel_digest(values):
    data=b''
    for event,hits in values:
        data+=struct.pack('<qI',event,len(hits))
        for cell,charge,time in hits:data+=struct.pack('<Qiq',cell,charge,time)
    return hashlib.sha256(data).hexdigest()


def _json_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _sha256(value):
    return (isinstance(value, str) and len(value) == 64 and value == value.lower()
            and all(character in '0123456789abcdef' for character in value))


def _batch_events(audit, expected):
    events = audit.get('events')
    if (not isinstance(events, list) or len(events) != expected or
            any(item.get('accepted') is not True for item in events)):
        raise RuntimeError('Alignment Batch does not contain the exact accepted track count')
    result = []
    identities = set()
    for sequence, item in enumerate(events):
        run = item.get('run_number'); event = item.get('event_number')
        if (type(run) is not int or type(event) is not int or run < 0 or event < 0 or
                (run, event) in identities):
            raise RuntimeError('Alignment Batch has an invalid or duplicate run/event identity')
        identities.add((run, event))
        result.append({'sequence': sequence, 'run_number': run,
                       'event_number': event, 'scalar_measurements': 10})
    return result


def _selected_batch(*, transport, binary, batch_sequence, geometry_id,
                    configuration_id, model_id, data_id, data_reuse_policy,
                    correction_index, maximum_corrections, events,
                    collector_report=None, collector_complete=None,
                    collector_session=None):
    binary = Path(binary).resolve()
    event_identity_sha256 = _json_digest([
        [item['run_number'], item['event_number']] for item in events])
    identity = {'batch_sequence': batch_sequence, 'geometry_id': geometry_id,
        'configuration_id': configuration_id, 'model_id': model_id,
        'data_id': data_id, 'data_reuse_policy': data_reuse_policy,
        'correction_index': correction_index,
        'accepted_tracks_per_batch': len(events),
        'event_identity_sha256': event_identity_sha256}
    batch_id = _json_digest(identity)
    binary_record = {'path': str(binary), 'sha256': digest(binary),
                     'bytes': binary.stat().st_size}
    value = {'schema': SELECTED_BATCH_SCHEMA, 'passed': True,
        'transport': transport, 'batch_id': batch_id, **identity,
        'maximum_corrections': maximum_corrections,
        'accepted_tracks': len(events), 'events': events,
        'mille_binary': binary_record,
        'collector_report': collector_report,
        'collector_complete': collector_complete,
        'collector_session': collector_session,
        'pede_gate': {'passed': True,
            'condition': PEDE_EXECUTION_CONDITION,
            'exact_accepted_tracks': True,
            'geometry_identity': True,
            'scientific_identities': True,
            'official_mille_decode': True},
        'geometry_transition_policy': GEOMETRY_TRANSITION_POLICY}
    return value


def _collector_exit(path, process, *, terminated=False):
    if path.exists():
        return
    write = {'exit_code': process.returncode, 'terminated_by_controller': terminated}
    write_json(path, write)


def _stop_collector(process):
    """Stop the child while retaining the worker's outer supervised process group."""
    if process.poll() is not None:
        return False
    try:
        process.terminate()
    except ProcessLookupError:
        process.wait()
        return False
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    return True


def _wait_collector_ready(path, process, expected, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000.
    last_error = None
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                ready = json.loads(path.read_text())
                for key, value in expected.items():
                    if ready.get(key) != value:
                        raise RuntimeError('Mille Collector ready identity mismatch: ' + key)
                endpoint = ready.get('endpoint')
                loopback = 'tcp://127.0.0.1:'
                port = endpoint[len(loopback):] if isinstance(endpoint, str) and endpoint.startswith(loopback) else ''
                if not port.isdigit() or not 1 <= int(port) <= 65535:
                    raise RuntimeError('Mille Collector did not publish a resolved loopback endpoint')
                return endpoint
            except (OSError, json.JSONDecodeError) as error:
                # Atomic publication is required, but tolerate a partially visible
                # file long enough to produce a useful failure for older prototypes.
                last_error = error
        code = process.poll()
        if code is not None:
            raise RuntimeError('Mille Collector exited before ready with code ' + str(code))
        time.sleep(.02)
    message = 'Timed out waiting for Mille Collector ready receipt'
    if last_error is not None:
        message += ': ' + str(last_error)
    raise TimeoutError(message)


def _validate_collector_batch(directory, session_path, *, tracks, stream_id,
                              model_id, configuration_id, geometry_id, data_id,
                              data_reuse_policy):
    binary = directory / 'batch-000000.mille.dat'
    report_path = directory / 'batch-000000.report.json'
    complete_path = directory / 'batch-000000.complete.json'
    required = (binary, report_path, complete_path, session_path)
    if not all(path.is_file() for path in required):
        raise RuntimeError('Mille Collector did not publish the complete Batch artifact set')
    expected_batch_artifacts = {binary, report_path, complete_path}
    observed_batch_artifacts = {
        path for path in directory.glob('batch-*') if path.is_file()}
    if observed_batch_artifacts != expected_batch_artifacts:
        raise RuntimeError('Mille Collector published an unexpected Batch artifact set')
    if any(directory.glob('*.partial-*')):
        raise RuntimeError('Completed Mille Batch retains a partial publication')

    report = json.loads(report_path.read_text())
    expected_report = {'schema': MILLE_BATCH_REPORT_SCHEMA, 'passed': True,
        'protocol_version': 3, 'stream_id': stream_id, 'batch_sequence': 0,
        'first_sequence': 0, 'last_sequence': tracks - 1,
        'accepted_tracks_per_batch': tracks, 'accepted_tracks': tracks,
        'scalar_measurements': 10 * tracks, 'double_precision': True,
        'model_id': model_id, 'configuration_id': configuration_id,
        'geometry_id': geometry_id, 'data_id': data_id,
        'data_reuse_policy': data_reuse_policy,
        'final_path': str(binary), 'published': True}
    for key, value in expected_report.items():
        if report.get(key) != value:
            raise RuntimeError('Mille Collector Batch report mismatch: ' + key)
    for key in ('payload_bytes', 'output_bytes'):
        value = report.get(key)
        if type(value) is not int or value <= 0:
            raise RuntimeError('Mille Collector Batch report has invalid ' + key)
    if binary.stat().st_size != report['output_bytes']:
        raise RuntimeError('Mille Collector Batch binary size differs from its report')
    event_records = report.get('events')
    if (not isinstance(event_records, list) or len(event_records) != tracks or
            any(item.get('sequence') != sequence or
                item.get('scalar_measurements') != 10
                for sequence, item in enumerate(event_records))):
        raise RuntimeError('Mille Collector Batch event/sequence audit is incomplete')

    complete = json.loads(complete_path.read_text())
    expected_complete = {'schema': MILLE_BATCH_COMPLETE_SCHEMA, 'passed': True,
        'stream_id': stream_id, 'batch_sequence': 0,
        'geometry_id': geometry_id, 'data_id': data_id,
        'report': str(report_path), 'mille': str(binary)}
    for key, value in expected_complete.items():
        if complete.get(key) != value:
            raise RuntimeError('Mille Collector Batch completion mismatch: ' + key)

    session = json.loads(session_path.read_text())
    expected_session = {'schema': MILLE_COLLECTOR_SESSION_SCHEMA, 'passed': True,
        'protocol_version': 3, 'stream_id': stream_id,
        'accepted_tracks_per_batch': tracks, 'expected_batches': 1,
        'batches': 1, 'records': tracks, 'scalar_measurements': 10 * tracks,
        'double_precision': True, 'eos_sequence': tracks, 'model_id': model_id,
        'configuration_id': configuration_id, 'geometry_id': geometry_id,
        'data_id': data_id, 'data_reuse_policy': data_reuse_policy}
    for key, value in expected_session.items():
        if session.get(key) != value:
            raise RuntimeError('Mille Collector Batch session mismatch: ' + key)
    if type(session.get('payload_bytes')) is not int or session['payload_bytes'] <= 0:
        raise RuntimeError('Mille Collector Batch session payload size is invalid')
    expected_batches = [{'batch_sequence': 0, 'first_sequence': 0,
        'last_sequence': tracks - 1, 'geometry_id': geometry_id,
        'data_id': data_id, 'report': str(report_path),
        'complete': str(complete_path), 'mille': str(binary)}]
    if session.get('batch_reports') != expected_batches:
        raise RuntimeError('Mille Collector Batch session publication list is invalid')

    from calibration.alignment.mille import records
    blocks = list(records(binary))
    if len(blocks) != tracks or any(len(block) != 10 for block in blocks):
        raise RuntimeError('Mille Collector Batch has an incomplete official record set')
    return binary, report, report_path, complete_path, session_path


def reconstruct(build,output,geometry,source,config,events,cut=None,input_origin='synthetic',
                geometry_aware_holes=False,mille_transport='file',
                accepted_tracks_per_batch=None, correction_index=0,
                maximum_corrections=3, data_id=None,
                data_reuse_policy=DATA_REUSE_POLICY,
                pede_execution_condition=PEDE_EXECUTION_CONDITION,
                geometry_transition_policy=GEOMETRY_TRANSITION_POLICY):
    """Run the maintained native chain on one immutable channel file."""
    if input_origin not in ('synthetic','geant4'):
        raise ValueError('Unsupported native input origin')
    if mille_transport not in ('file', 'zeromq'):
        raise ValueError('Unsupported Mille transport: ' + str(mille_transport))
    if accepted_tracks_per_batch is None:
        accepted_tracks_per_batch = events
    if (type(events) is not int or type(accepted_tracks_per_batch) is not int or
            events < 1 or accepted_tracks_per_batch != events):
        raise ValueError('Current automatic correction requires one accepted track per selected event')
    if (type(correction_index) is not int or type(maximum_corrections) is not int or
            not 0 <= correction_index <= maximum_corrections <= 3):
        raise ValueError('Invalid Alignment Batch correction index/maximum')
    if data_id is None:
        data_id = digest(source)
    if not _sha256(data_id):
        raise ValueError('Alignment Batch data identity must be lowercase SHA-256')
    if data_reuse_policy != DATA_REUSE_POLICY:
        raise ValueError('Unsupported Alignment Batch data reuse policy')
    if pede_execution_condition != PEDE_EXECUTION_CONDITION:
        raise ValueError('Unsupported Pede execution condition')
    if geometry_transition_policy != GEOMETRY_TRANSITION_POLICY:
        raise ValueError('Unsupported Geometry transition policy')
    collector_executable = build/'TelescopeMilleCollector'
    if mille_transport == 'zeromq' and not collector_executable.is_file():
        raise FileNotFoundError(collector_executable)
    p=stage(output.parent,output.name);env=environment(build)
    gate=stage(p,'gate')
    execute([build/'TelescopeMilleDerivatives',geometry,'geometry-center',gate/'derivatives.json'],gate,env=env)
    geometry_id=digest(geometry)
    configuration_id=digest(config)
    gate_report = json.loads((gate/'derivatives.json').read_text())
    model_id = gate_report.get('model_sha256')
    if (gate_report.get('passed') is not True or not _sha256(model_id)):
        raise RuntimeError('Derivative gate did not publish a valid Mille model identity')
    binary = p/'mille.dat'
    before=digest(source)
    # This invocation has no Truth trajectories, placements or MC collections.
    command=['eicrecon','-Pplugins_to_ignore=default',
      '-Pplugins=log,dd4hep,evaluator,acts,algorithms_init,beam,podio,TelescopeTracking,TelescopeMille',
      '-Pnthreads=1',f'-Pjana:nevents={events}',f'-Pdd4hep:xml_files={geometry}',
      '-Pacts:MaterialMap=','-PTelescopeTracking:channelInput=true','-PTelescopeAudit:multipleEvents=true',
      '-PTelescopeMille:multipleEvents=true',f'-PTelescopeAudit:output={p}/audit.json',
      f'-PTelescopeMille:report={p}/mille.json',
      f'-PTelescopeMille:config={config}',
      f'-PTelescopeMille:derivativeGate={gate}/derivatives.json',f'-Ppodio:output_file={p}/reco.root',
      '-Ppodio:output_collections=EventHeader,TelescopeChannels,TelescopeHits,TelescopeHitAssociations,TelescopeMeasurements,TelescopeSeeds,TelescopeSeedParameters,TelescopeTrajectories,TelescopeTrackParameters,TelescopeTracks,TelescopeTrackLinks,TelescopeTrackAssociations']
    if mille_transport == 'file':
        # Keep the established invocation unchanged unless ZeroMQ is explicit.
        command.insert(command.index(f'-PTelescopeMille:report={p}/mille.json'),
                       f'-PTelescopeMille:output={p}/mille.dat')
    if input_origin=='geant4':command.append('-PTelescopeAudit:inputOrigin=geant4')
    if geometry_aware_holes:command.append('-PTelescopeAudit:geometryAwareHoles=true')
    if cut is not None:command.append(f'-PTelescopeTracking:TelescopeCKF:Chi2CutOff={cut}')
    command.append(source)
    collector = None
    collector_log = None
    collector_terminated = False
    if mille_transport == 'zeromq':
        stream_id=int(geometry_id[:16],16)
        ready = p/'mille-collector-ready.json'
        batch_directory = p/'mille-batches'
        session_report = batch_directory/'session.json'
        collector_command = [collector_executable,
            '--bind','tcp://127.0.0.1:*','--ready',ready,
            '--output-directory',batch_directory,
            '--session-report',session_report,
            '--accepted-tracks-per-batch',accepted_tracks_per_batch,
            '--expected-batches',1,
            '--model-id',model_id,
            '--configuration-id',configuration_id,'--geometry-id',geometry_id,
            '--data-id',data_id,'--data-reuse-policy',data_reuse_policy,
            '--timeout-ms',MILLE_COLLECTOR_TIMEOUT_MS]
        write_json(p/'mille-collector-command.json',
                   {'argv':list(map(str,collector_command)),'cwd':str(p)})
        collector_log = (p/'mille-collector.stdout.log').open('x')
        try:
            collector = subprocess.Popen(list(map(str,collector_command)),cwd=p,env=env,
                stdout=collector_log,stderr=subprocess.STDOUT)
        except BaseException:
            collector_log.close()
            raise
        try:
            write_json(p/'mille-collector-process.json',
                       {'pid':collector.pid,'process_group':os.getpgrp()})
            endpoint = _wait_collector_ready(ready, collector, {
                'schema': MILLE_COLLECTOR_READY_SCHEMA,
                'pid': collector.pid,
                'accepted_tracks_per_batch': accepted_tracks_per_batch,
                'expected_batches': 1,
                'model_id': model_id,
                'configuration_id': configuration_id,
                'geometry_id': geometry_id,
                'data_id': data_id,
                'data_reuse_policy': data_reuse_policy,
                'output_directory': str(batch_directory),
                'session_report': str(session_report),
            }, MILLE_COLLECTOR_TIMEOUT_MS)
            command[-1:-1] = [
                '-PTelescopeMille:outputMode=zeromq',
                f'-PTelescopeMille:endpoint={endpoint}',
                f'-PTelescopeMille:streamId={stream_id}',
                f'-PTelescopeMille:configurationId={configuration_id}',
                f'-PTelescopeMille:geometryId={geometry_id}',
                f'-PTelescopeMille:timeoutMs={MILLE_COLLECTOR_TIMEOUT_MS}',
            ]
            execute(command,p,env=env)
            try:
                collector_code = collector.wait(timeout=MILLE_COLLECTOR_TIMEOUT_MS/1000.+5.)
            except subprocess.TimeoutExpired as error:
                collector_terminated = _stop_collector(collector)
                raise RuntimeError('Mille Collector did not terminate after producer EOS') from error
            if collector_code != 0:
                raise RuntimeError('Mille Collector exited with code ' + str(collector_code))
            (collected_binary, collector_receipt, collector_report_path,
             collector_complete_path, collector_session_path) = _validate_collector_batch(
                batch_directory, session_report, tracks=accepted_tracks_per_batch,
                stream_id=stream_id, model_id=model_id,
                configuration_id=configuration_id, geometry_id=geometry_id,
                data_id=data_id, data_reuse_policy=data_reuse_policy)
            os.link(collected_binary, binary)
        finally:
            collector_terminated = _stop_collector(collector) or collector_terminated
            _collector_exit(p/'mille-collector-exit.json',collector,
                            terminated=collector_terminated)
            collector_log.close()
    else:
        execute(command,p,env=env)
    assert digest(source)==before
    audit=json.loads((p/'audit.json').read_text())
    native=json.loads((p/'mille.json').read_text())
    batch_events=_batch_events(audit,accepted_tracks_per_batch)
    if (audit.get('passed') is not True or native.get('passed') is not True or
            audit.get('processed') != accepted_tracks_per_batch or
            audit.get('accepted') != accepted_tracks_per_batch or
            audit.get('rejected') != 0 or
            native.get('records') != accepted_tracks_per_batch):
        raise RuntimeError('Reconstruction did not produce one exact accepted-track Batch')
    native_events=native.get('events')
    if (not isinstance(native_events,list) or len(native_events)!=accepted_tracks_per_batch or
            [(item.get('run_number'),item.get('event_number')) for item in native_events] !=
            [(item['run_number'],item['event_number']) for item in batch_events] or
            any(item.get('accepted') is not True or item.get('scalar_measurements')!=10
                for item in native_events)):
        raise RuntimeError('Native Mille audit differs from the selected Alignment Batch')
    from calibration.alignment.mille import records
    blocks=list(records(binary))
    if len(blocks)!=accepted_tracks_per_batch or any(len(block)!=10 for block in blocks):
        raise RuntimeError('Selected Alignment Batch has an incomplete official Mille binary')
    if mille_transport == 'zeromq':
        received=[(item['run_number'],item['event_number'])
                  for item in collector_receipt['events']]
        reconstructed=[(item['run_number'],item['event_number']) for item in batch_events]
        if received != reconstructed:
            raise RuntimeError('Mille Collector run/event order differs from reconstruction audit')
        report_identity={'path':str(collector_report_path),'sha256':digest(collector_report_path)}
        complete_identity={'path':str(collector_complete_path),'sha256':digest(collector_complete_path)}
        session_identity={'path':str(collector_session_path),'sha256':digest(collector_session_path)}
    else:
        report_identity=complete_identity=session_identity=None
    selected_batch=_selected_batch(transport=mille_transport,binary=binary,
        batch_sequence=0,geometry_id=geometry_id,configuration_id=configuration_id,
        model_id=model_id,data_id=data_id,data_reuse_policy=data_reuse_policy,
        correction_index=correction_index,maximum_corrections=maximum_corrections,
        events=batch_events,collector_report=report_identity,
        collector_complete=complete_identity,collector_session=session_identity)
    if selected_batch['pede_gate']['condition'] != pede_execution_condition:
        raise RuntimeError('Selected Alignment Batch Pede condition changed')
    if selected_batch['geometry_transition_policy'] != geometry_transition_policy:
        raise RuntimeError('Selected Alignment Batch Geometry transition policy changed')
    write_json(p/'selected-batch.json',selected_batch)
    payload=channel_values(p/'reco.root');original=channel_values(source)[:events]
    assert payload==original
    done(p,input_sha256=before,channel_payload_sha256=channel_digest(payload),processed=audit['processed'],
         accepted=audit['accepted'],rejected=audit['rejected'],measurement_selector_chi2_cut=cut or 15.,
         mille_transport=mille_transport,batch_id=selected_batch['batch_id'],
         accepted_tracks_per_batch=accepted_tracks_per_batch,
         data_reuse_policy=data_reuse_policy,geometry_id=geometry_id,
         correction_index=correction_index)


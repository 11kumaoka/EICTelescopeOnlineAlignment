"""Offline MXCR synchronization and static MOSAIX alignment replay."""
import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from calibration.reconstruction.operations import environment
from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from geometry.mosaix import encode
from research_common import digest, write_json
from validation.check_direct_mxcr import wait_ready
from validation.check_mosaix_coarse import injected, shifts
from validation.check_mosaix_integrated import BUILD
from validation.mosaix_stream import receiver_capture, transport, wire_digest, wire_lines


def stream(root, mode, *, shifted=False):
    capture = read(root/'capture.json') if (root/'capture.json').exists() else None
    folder = root/mode
    folder.mkdir()
    args = SimpleNamespace(output=folder, root=root, stream_podio=True,
                           hit_planes=root/'hit-planes' if mode.startswith('hit') else None)
    xml = folder/'parent.xml'
    offsets = shifts(10000, -10000, 5, True) if mode == 'hit-displaced' else shifts(0, 0, 0, False)
    model = geometry(injected(offsets))
    model.write_xml(xml, acts_metadata=True)
    start = perf_counter()
    with TemporaryDirectory() as tmp, (folder/'parent.log').open('x') as log:
        endpoint = f'ipc://{tmp}/sync'
        ready = folder/'ready.json'
        command = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=2',
                   '-Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixParentAudit',
                   '-PMosaixSplitting:reconstructOnly=1', '-Pmosaix_audit:export_windows=1',
                   f'-Pmosaix_audit:output={folder}/windows.jsonl', f'-Pdd4hep:xml_files={xml}',
                   '-Pacts:MaterialMap=', '-Ptelescope_zmq_source:run_id=sync-check',
                   '-Ptelescope_zmq_source:run_number=42', f'-Ptelescope_zmq_source:ready_file={ready}',
                   f'-Ptelescope_zmq_source:eos_file={folder}/eos.json',
                   *receiver_capture(folder, 'sync-check'), 'mosaix-mxtf-ack:'+endpoint]
        sender = [str(BUILD/'streaming_zeromq/MosaixMxtfSender'), endpoint, '42']
        with subprocess.Popen(command, cwd=folder, env=environment(BUILD), stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
                wait_ready(ready, proc)
                with transport(args, sender, capture=capture, calibration_ms=700 if mode == 'hit-long' else 100) as cmd:
                    subprocess.run(cmd, input=None if capture else '7200\nEOS\n', text=True, check=True, timeout=1200)
                if proc.wait(timeout=120):
                    raise RuntimeError('Parent reconstruction failed')
            finally:
                if proc.poll() is None:
                    proc.kill()
    elapsed = perf_counter()-start
    write_json(folder/'timing.json', dict(seconds=elapsed))
    if not capture:
        write_json(folder/'manifest.json', audit(root, mode, shifted=shifted))


def read_parents(path, count):
    events = {}
    with path.open() as data:
        for e in map(json.loads, data):
            if e['run'] != 42 or e['version'] != 0 or e['tf'] in events:
                raise ValueError('Mixed run, geometry version or duplicate TF')
            events[e['tf']] = e
    if events.keys() != set(range(count)):
        raise ValueError('Incomplete parent coverage')
    return events


def audit(root, mode, *, shifted=False):
    folder = root/mode
    builder = folder/'builder'
    info = read(builder/'summary.json')
    ref = root/'full/built/frames.jsonl'
    parents = folder/'windows.jsonl'
    count = 7200 + int(shifted)
    if not info['clean_input'] or info['frames'] != count or read(folder/'eos.json')['eos_sequence'] != count:
        raise ValueError('Incomplete stream')
    if mode.startswith('hit'):
        if info['offsets'] != {str(i): int(shifted and i == 2) for i in range(6)}:
            raise ValueError('Incorrect calibration')
    events = read_parents(parents, count)
    hist = Counter()
    with (builder/'parents.jsonl').open() as journal, ref.open() as expected:
        for i, (line, record) in enumerate(zip(wire_lines(folder), journal, strict=True)):
            a, frame = json.loads(line), json.loads(record)['frame']
            event = events.pop(i)
            index = i-int(shifted)
            if mode.startswith('hit'):
                if ((frame['begin'], frame['end']) != (12*index, 12*(index+1))
                        or frame['partial'] != (shifted and index in (-1,7199))):
                    raise ValueError('Invalid TF edge coverage')
                for row in frame['records']:
                    if row['local']-info['offsets'][str(row['layer'])] != row['corrected']:
                        raise ValueError('Window correction mismatch')
            else:
                if frame['trigger_ids'] != [i+1,i+2] or any(
                        (layer['window_begin'], layer['window_end']) != (12*i,12*(i+1))
                        for layer in frame['layers'].values()):
                    raise ValueError('Trigger boundary mismatch')
            if frame['index'] != i or a['timeframe_id'] != i:
                raise ValueError('TF identity')
            if index < 0:
                if a['hits']:
                    raise ValueError('Unexpected leading hits')
            else:
                b = json.loads(next(expected))
                if b['timeframe_id'] != index or a['hits'] != b['hits']:
                    raise ValueError(f'MXTF differs at TF {i}')
            actual = Counter((h['cell'], Fraction(*h['start'])*20000) for h in event['hits'])
            if (actual != Counter((encode(*h[:4]), h[4]) for h in a['hits'])
                    or any(Fraction(*h['duration']) != Fraction(1,20000) for h in event['hits'])):
                raise ValueError(f'Parent window mismatch {i}')
            hist.update(h[4] for h in a['hits'])
        if events or expected.read().strip() != 'EOS 7200':
            raise ValueError('TF coverage')
    return dict(frames=count, geometry_sha256=digest(folder/'parent.xml'),
               windows_sha256=digest(parents), stream_sha256=wire_digest(folder),
               histogram={str(i): n for i,n in hist.items()}, seconds=read(folder/'timing.json')['seconds'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('mode', choices=['periodic','hit','hit-long','hit-displaced'])
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        stream(root, args.mode)
    except RuntimeError as exc:
        # A real acquisition can legitimately fail calibration. Preserve the
        # failed session, and never pass it to the geometry fit.
        audit_log = root/args.mode/'builder/audit.jsonl'
        if (str(exc) != 'TempTF failed' or not (root/'capture.json').is_file()
                or not args.mode.startswith('hit') or not audit_log.is_file()):
            raise
        with audit_log.open() as src:
            failures = [r for r in map(json.loads, src) if r.get('state') == 'FAILED']
        if not failures or failures[-1]['reason'] != 'ambiguous':
            raise
        write_json(root/args.mode/'rejected.json', failures[-1])
        print('Measured synchronization rejected', failures[-1])

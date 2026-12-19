"""Freeze parent RecHits before unfolding, for static offline coarse diagnostics."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

from calibration.alignment.mosaix import geometry
from calibration.reconstruction.operations import environment
from geometry.mosaix import load_config
from research_common import digest, write_json
from validation.check_direct_mxcr import wait_ready


def export(folder, stream, config, build):
    start = time.perf_counter()
    folder.mkdir(parents=True)
    xml = folder/'parent.xml'
    geometry(config).write_xml(xml, acts_metadata=True)
    env = environment(build)
    with TemporaryDirectory() as tmp, (folder/'parent.log').open('x') as log:
        endpoint = f'ipc://{tmp}/coarse'
        command = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=2',
                   '-Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixParentAudit',
                   '-PMosaixSplitting:reconstructOnly=1', '-Pmosaix_audit:export_windows=1',
                   f'-Pmosaix_audit:output={folder}/windows.jsonl', f'-Pdd4hep:xml_files={xml}',
                   '-Pacts:MaterialMap=', '-Ptelescope_zmq_source:run_id=offline-coarse',
                   f'-Ptelescope_zmq_source:ready_file={folder}/ready.json',
                   f'-Ptelescope_zmq_source:eos_file={folder}/eos.json', 'mosaix-tf-ack:'+endpoint]
        with subprocess.Popen(command, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
                wait_ready(folder/'ready.json', proc)
                with stream.open('rb') as source:
                    subprocess.run([build/'streaming_zeromq/MosaixTimeframeSender', endpoint, '42'],
                                   stdin=source, check=True, timeout=300)
                if proc.wait(timeout=120):
                    raise RuntimeError('Parent reconstruction failed')
            finally:
                if proc.poll() is None:
                    proc.kill()
    eos = json.loads((folder/'eos.json').read_text())
    count = eos['data_messages_emitted']
    assert eos['eos_sequence'] == count
    write_json(folder/'manifest.json', dict(geometry_sha256=digest(xml), stream_sha256=digest(stream),
               windows_sha256=digest(folder/'windows.jsonl'), frames=count, seconds=time.perf_counter()-start,
               pivots=[list(geometry(config).layer_pose(i).translation) for i in range(6)]))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--stream', type=Path, default=Path('result/inputs/training.jsonl'))
    parser.add_argument('--config', type=Path)
    args = parser.parse_args()
    export(args.folder.resolve(), args.stream.resolve(), load_config(args.config) if args.config else load_config(),
           Path('build/step1').resolve())

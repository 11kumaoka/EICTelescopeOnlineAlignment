"""Audit reference identity, ROOT and physical layer mapping against a monitored replay."""
import argparse
from pathlib import Path

from calibration.alignment.mosaix import layer_sets, model, settings
from calibration.alignment.mosaix_approval import read
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest, write_json
from validation.check_mosaix_integrated import BUILD, DATA, verify_output
from validation.check_mosaix_integration import verify_monitor
from validation.mosaix_references import CONFIGS, samples
from geometry.mosaix import Geometry


def monitor(folder):
    sample = samples()[42]
    cfg = CONFIGS[1]
    if not folder.exists():
        folder.mkdir()
        Geometry().write_xml(folder/'reconstruction.xml',acts_metadata=True)
        reconstruct(BUILD,DATA/'libalgorithms_tracking.so',folder,Path(sample['path']),sample['count'],15,
                    mxtf=True, monitor=True,extra=['-PMosaixMille:versioned=1',
                    '-PMosaixMille:acceptedTracksPerBatch=1000',f'-PMosaixSplitting:alignmentConfig={cfg}'])
    verify_monitor(folder)
    receipt = read(folder/'mille/v0-batch-0.complete.json')
    identity = receipt['identity']
    fixed,targets = layer_sets(identity)
    if (identity['alignment_config_sha256']!=digest(cfg) or model(identity)!=model(settings(cfg))
            or receipt['version']!=0):
        raise ValueError('Wrong monitored configuration')
    write_json(folder/'alignment-monitor.json',dict(identity=identity,labels=model(identity),
               fixed_layers=fixed,target_layers=targets,snapshot_sha256=receipt['snapshot_sha256'],
               by_run_version=read(folder/'verified.json')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root/'monitor/alignment-monitor.json').exists():
        monitor(root/'monitor')
    counts = verify_output(root, 'reconstructed.root')
    print(len(counts),sum(counts.values()))
    write_json(root/'podio.json',counts)

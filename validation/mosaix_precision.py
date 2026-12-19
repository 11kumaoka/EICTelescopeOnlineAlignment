"""Offline-only size studies. No publication, lifecycle changes or mixed Mille inputs."""
import argparse
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import numpy as np

from calibration.alignment.mosaix import geometry, settings
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_quality import fit_checks, policy
from calibration.alignment.versioned_pede import fit_mosaix
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest, write_json
from validation.check_mosaix_integrated import BUILD, CONFIG, DATA, injected, check_surfaces, samples, verify_output
from validation.mosaix_references import CONFIGS


def fine(root):
    low = samples()[44]
    high = read(DATA/'positive/high.json')['runs'][3]
    cfg = CONFIGS[1]
    base = injected({0:[.003,-.003,.00015],5:[-.003,.003,-.00015]})
    limits = read(CONFIG/'mosaix_lifecycle.json')
    rows = []
    for sample in (low,high):
        src = Path(sample['path'])
        if digest(src)!=sample['sha256']:
            raise ValueError('Changed source')
        for n in (1000,1500,2000):
            folder = root/f"run{sample['run']}-{n}"
            start = perf_counter()
            if not folder.exists():
                folder.mkdir(parents=True)
                geometry(base).write_xml(folder/'reconstruction.xml',acts_metadata=True)
                reconstruct(BUILD,DATA/'libalgorithms_tracking.so',folder,src,sample['count'],15,
                            extra=['-PMosaixMille:versioned=1',f'-PMosaixMille:acceptedTracksPerBatch={n}',
                                   f'-PMosaixSplitting:alignmentConfig={cfg}'])
            batches = folder/'mille'
            check_surfaces(batches,0,base)
            receipt = batches/'v0-batch-0.complete.json'
            m = read(receipt)
            if (m['identity']!=dict(**settings(cfg),alignment_config_sha256=digest(cfg),
                    base_geometry_sha256=digest(folder/'reconstruction.xml')) or
                    read(folder/'replay.json')['sha256']!=sample['sha256'] or m['run_number']!=sample['run']):
                raise ValueError('Mismatched replay')
            job = folder/'fit'
            if not job.exists():
                job.mkdir()
                fit_mosaix(SimpleNamespace(tracks=n,build=BUILD,timeout=120),receipt,job)
            fit = read(job/'result.json')
            if fit['status']=='failed' or fit['receipt_sha256']!=digest(receipt):
                raise ValueError(fit)
            errors = {e['label']:1000*e['error'] for e in fit['estimates']}
            passed = all(e['error']<=limits['max_error_'+e['unit']] for e in fit['estimates'])
            rows.append(dict(run=sample['run'],tracks=n,particles=1+max(e['tf_id'] for e in m['events']),
                seconds=perf_counter()-start,errors_um_mrad=errors,passes_error_limits=passed,
                fit_checks=fit_checks(fit,policy(CONFIG/'mosaix_quality.json')),status=fit['pede_status'],
                estimates=fit['estimates'],applied=False))
            print(sample['run'],n,errors[800002],errors[800502],passed,fit['pede_status'],flush=True)
    write_json(root/'precision.json',dict(rows=rows,podio=verify_output(root,'reconstructed.root')))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    fine(parser.parse_args().root.resolve())

"""Run the Step 3a simulation with Chrome checkpoints before sending EOS."""
import argparse
import json
import math
from pathlib import Path
import time

import ROOT

from geometry.mosaix import Geometry
from validation.check_mosaix_track_monitoring import audit, read, require, sample, simulation, validate


def reference(directory):
    meta = read(directory / 'latest.json')
    groups = [g for run in meta['track_summary'].values() for g in run.values()]
    result = {}
    with ROOT.TFile.Open(str(directory / meta['file'])) as source:
        require(json.loads(str(source.Get('snapshot_metadata').GetString())) == meta, 'Index mismatch')
        for name, count in meta['entries'].items():
            hist = source.Get(name)
            require(hist.GetEntries() == count, name)
            if not count:
                continue
            if name == 'track_chi2_ndf':
                rows = [g['chi2_ndf'] for g in groups]
            elif name.startswith('residual_'):
                _, axis, layer = name.split('_')
                rows = [g[f'residual_{axis}_um'][int(layer[1:])] for g in groups]
            else:
                continue
            require(sum(r['count'] for r in rows) == count, name)
            mean = math.fsum(r['sum'] for r in rows) / count
            std = math.sqrt(max(0, math.fsum(r['sum_squares'] for r in rows) / count - mean**2))
            # ROOT excludes flow bins from its default statistics. Recompute from
            # the raw fills in the ACTS audit (validate below) for those cases.
            flows = count - hist.Integral()
            if not flows:
                require(abs(mean - hist.GetMean()) < 1e-9 and abs(std - hist.GetStdDev()) < 1e-8, name)
            result[name] = [f'{mean:.4f}', f'{std:.4f}']
            print(name, count, mean, std, 'flow', flows)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('build', 'aligned-provider', 'output', 'existing'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root / 'geometry.xml', acts_metadata=True)
    frames = list(simulation())

    def checkpoint(count):
        deadline = time.monotonic() + 90
        while not (root / f'seen-{count}').exists():
            require(time.monotonic() < deadline, f'Missing browser acknowledgement at {count} TF')
            time.sleep(.1)

    out = sample(root, args.build.resolve(), args.aligned_provider.resolve(), 'mxtf', 4, True,
                 frames, checkpoint=checkpoint)
    validate(root, out, 4, audit(out, 'mxtf', frames, True))
    for key, directory in [('live', root), ('six', args.existing / 'six'), ('measured', args.existing / 'measured')]:
        (root / f'{key}.json').write_text(json.dumps(reference(directory / 'snapshots-4')))


if __name__ == '__main__':
    main()

"""Offline diagnostic replay. Never publish the relaxed fit to the live mailbox."""
import argparse
from pathlib import Path

from calibration.alignment.mosaix import geometry, layer_moves
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_holdout import disjoint
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest, write_json
from validation.check_mosaix_rotations import check_surfaces


def main(root):
    holdout = root/'inputs/holdout.jsonl'
    _, inputs = disjoint(root/'inputs/training.jsonl', holdout)
    count = inputs['particles']
    results = {}
    for name in ('Y0', 'Y100', 'Z100'):
        folder = root/'relaxed'/name
        config = read(folder/'geometry.json')['config']
        assert digest(folder/'reconstruction.xml') == read(folder/'v0-batch-0/result.json')['identity']['base_geometry_sha256']
        if name != 'Y0':
            fit = read(folder/'v0-batch-0/result.json')
            assert fit['status'] in ('fitted', 'fitted_with_warnings') and fit['parent_version'] == 0
            assert fit['accepted_tracks'] == 1000 and read(folder/'replay.json')['sha256'] == inputs['training_sha256']
            config['updates'].append(layer_moves(fit['estimates']))
        out = root/'recovery'/name
        out.mkdir(parents=True)
        geometry(config).write_xml(out/'reconstruction.xml', acts_metadata=True)
        reconstruct(Path('build/step1').resolve(), root/'libalgorithms_tracking.so', out, holdout, count, 15,
                    extra=['-PMosaixMille:versioned=1',
                           f'-PMosaixSplitting:alignmentConfig={Path("calibration/alignment/config/mosaix_yzrx.json").resolve()}'])
        check_surfaces(out/'mille', 0, config)
        results[name] = read(out/'mille/v0.stats.json')['accepted_tracks']
        print(name, results[name], flush=True)
    write_json(root/'recovery/summary.json', dict(inputs=inputs, accepted=results))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    main(parser.parse_args().root.resolve())

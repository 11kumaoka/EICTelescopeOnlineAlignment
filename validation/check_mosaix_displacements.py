"""Replay identical frozen primaries with L2 Y or Z displaced only in reconstruction."""
import argparse
from pathlib import Path
from types import SimpleNamespace

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from calibration.alignment.versioned_pede import fit_mosaix
from calibration.reconstruction.mosaix import reconstruct
from research_common import digest, write_json
from validation.check_mosaix_closure import reconstruction_config
from validation.check_mosaix_rotations import check_surfaces


def layout(axis, um):
    config = reconstruction_config({2: (um, 0) if axis == 'Y' else (0, um)})
    try:
        geometry(config).compact(acts_metadata=True)
    except ValueError as error:
        if 'Air module containment' not in str(error) or um < 5000:
            raise
        # Validation fixture only. Keep every silicon pose, beam radius and ID.
        config.update(module_size_mm=[52, 46, 2], tube_length_mm=52)
        geometry(config).compact(acts_metadata=True)
        return config, str(error)
    return config, None


def run(args, axis, um):
    root = args.output/f'{axis}{um}'
    root.mkdir(parents=True)
    config, rejection = layout(axis, um)
    write_json(root/'geometry.json', dict(config=config, default_rejection=rejection))
    geometry(config).write_xml(root/'reconstruction.xml', acts_metadata=True)
    params = ['-PMosaixMille:versioned=1', '-PMosaixMille:acceptedTracksPerBatch=1000',
              f'-PMosaixSplitting:alignmentConfig={Path("calibration/alignment/config/mosaix_yzrx.json").resolve()}']
    if args.loose:
        params.extend(['-PMosaixMille:auditDerivativeFailures=1',
                       '-PMosaixTimeframeSplitter:max_initial_slope=0.5',
                       '-PMosaixTimeframeSplitter:max_residual=30'])
    reconstruct(args.build, args.provider, root, args.stream, 7200, 500 if args.loose else 15,
                extra=params, child_audit=True)
    folder = root/'mille'
    check_surfaces(folder, 0, config)
    stats = read(folder/'v0.stats.json')
    jobs = []
    for receipt in sorted(folder.glob('*.complete.json')):
        job = root/receipt.name.split('.')[0]
        job.mkdir()
        fit_mosaix(SimpleNamespace(tracks=1000, build=args.build, timeout=120), receipt, job)
        fit = read(job/'result.json')
        jobs.append(fit.get('error', fit['status']))
    assert len(jobs) == stats['accepted_tracks']//1000
    print(root.name, stats['accepted_tracks'], jobs, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--loose', action='store_true')
    parser.add_argument('--axis', choices=['Y', 'Z'], required=True)
    parser.add_argument('--um', type=int, nargs='+', default=[0, 3, 100, 1000, 5000, 10000])
    parser.add_argument('--stream', type=Path, default=Path('result/inputs/training.jsonl'))
    args = parser.parse_args()
    args.build = Path('build/step1').resolve()
    args.provider = Path('result/libalgorithms_tracking.so').resolve()
    args.output = args.output.resolve()
    assert digest(args.stream) == '411aa5aba337d15a73ea91d6aa3c8753e0fb139481b00a02d42a45ab854d6d3a'
    for um in args.um:
        run(args, args.axis, um)

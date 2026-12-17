"""Check identical SVT batch receipts with the baseline worker and this checkout."""
import argparse
import importlib.util
from pathlib import Path

from calibration.alignment import versioned_pede
from research_common import write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--batches', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build', type=Path, default=Path('build/step1'))
    parser.add_argument('--tracks', type=int, default=1000)
    parser.add_argument('--stems', nargs='+')
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location('baseline', args.baseline)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    args.output.mkdir()
    pairs = {}
    stems = args.stems or sorted(p.name.removesuffix('.complete.json')
                                 for p in args.batches.glob('*.complete.json'))
    assert stems
    for stem in stems:
        receipt = (args.batches/(stem+'.complete.json')).resolve()
        pair = []
        for impl in (old, versioned_pede):
            job = args.output.resolve()/(impl.__name__+'-'+stem)
            job.mkdir()
            try:
                fit = impl.solve_batch(receipt, job, [700102], args.tracks, args.build.resolve(), 120)
                pair.append([fit['status'], fit['parameters']])
            except ValueError as exc:
                pair.append(['failed', str(exc)])
        print(stem, pair, flush=True)
        assert pair[0] == pair[1]
        pairs[stem] = pair
    write_json(args.output/'compare.json', pairs)


if __name__ == '__main__':
    main()

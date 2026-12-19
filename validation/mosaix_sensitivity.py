"""Unit-independent spectrum and independent endpoint residuals for the L2 Rx scan."""
import argparse
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import geometry, layer_moves, model
from calibration.alignment.mosaix_approval import read
from calibration.alignment.mosaix_holdout import disjoint, frames
from calibration.alignment.versioned_pede import independent_solution, normalized_spectrum
from research_common import digest, write_json
from validation.check_mosaix_rotations import startup


def residuals(config, sample):
    # Use only fixed planes for the reference. No selection on the L2 residual.
    geo = geometry(config)
    data = []
    for tf, layers in sample:
        a, b, c = [np.asarray(geo.pixel_global(i, *layers[i][0])) for i in (0, 2, 5)]
        ref = a + (c-a)*((b[0]-a[0])/(c[0]-a[0]))
        data.append([tf, layers[2][0][0], *ref[1:], *((b-ref)[1:]*1000)])
    rows = np.asarray(data)
    # Two intercepts and one common small-angle slope, with a sandwich
    # standard error clustered by primary (Y and Z errors may correlate).
    x = rows[:, 2:4][:, ::-1]*[-1., 1.]
    y = rows[:, 4:]
    x -= x.mean(axis=0)
    centered = y-y.mean(axis=0)
    slope = (x*centered).sum()/(x*x).sum()
    score = (x*(centered-slope*x)).sum(axis=1)
    tiles = {}
    for tile in range(12):
        group = rows[rows[:, 1] == tile, 4:]
        tiles[tile] = dict(n=len(group), mean_um=group.mean(axis=0).tolist() if len(group) else None,
                           se_um=(group.std(axis=0, ddof=1)/np.sqrt(len(group))).tolist() if len(group)>1 else None)
    return dict(n=len(rows), slope_mrad=slope, se_mrad=np.linalg.norm(score)/(x*x).sum(),
                rms_um=np.sqrt(np.mean(y*y, axis=0)).tolist(), tiles=tiles,
                columns=['tf', 'tile', 'ref_y_mm', 'ref_z_mm', 'dy_um', 'dz_um'], hits=rows.tolist())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    root = args.root
    stream = root/'inputs/holdout.jsonl'
    clean, inputs = disjoint(root/'inputs/training.jsonl', stream)
    sample = [(tf, hits) for _, tf, hits in frames(stream) if tf in clean]
    report = dict(inputs=inputs, spectra={}, residuals={})
    for scan in ('scan', 'wide', 'single', 'single15', 'single500'):
        for job in sorted((root/scan).glob('*/fit')):
            fit = read(job/'result.json')
            labels = list(model(fit['identity']))
            assert digest(job/'mille.dat') == fit['binary_sha256']
            _, normal = independent_solution(job/'mille.dat', labels, 1000, True)
            key = str(job.parent.relative_to(root))
            spectrum = normalized_spectrum(normal)
            scale = np.array([1000 if k % 100 >= 4 else 1 for k in labels])
            changed = normalized_spectrum(normal / np.outer(scale, scale))
            np.testing.assert_allclose(spectrum['eigenvalues'], changed['eigenvalues'], atol=1e-12)
            report['spectra'][key] = spectrum
            if scan.startswith('single'):
                angle = float(job.parent.name.split('-')[1])
                config = startup('yzrx', angle/1000, 2)
                before = residuals(config, sample)
                config['updates'].append(layer_moves(fit['estimates']))
                after = residuals(config, sample)
                report['residuals'][key] = dict(before=before, after=after)
                print(key, before['n'], before['slope_mrad'], after['slope_mrad'], after['se_mrad'])
    write_json(root/'sensitivity.json', report)


if __name__ == '__main__':
    main()
